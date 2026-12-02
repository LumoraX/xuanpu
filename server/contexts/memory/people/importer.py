"""通讯录文件导入引擎：查重、增量合并与预览 / 提交用例。

vCard（.vcf）与 Google / Outlook / 通用 CSV 的纯解析已搬到
`server.contexts.memory.domain.contacts_parse`；这里以原名再导出那些名字，旧调用方不用改。
"""

from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field, ValidationError, model_validator

from server.contexts.memory.domain.contacts_parse import _TYPE_LABEL_MAP as _TYPE_LABEL_MAP
from server.contexts.memory.domain.contacts_parse import MAX_IMPORT_BYTES as MAX_IMPORT_BYTES
from server.contexts.memory.domain.contacts_parse import MAX_IMPORT_ITEMS as MAX_IMPORT_ITEMS
from server.contexts.memory.domain.contacts_parse import ImportFormat as ImportFormat
from server.contexts.memory.domain.contacts_parse import ParsedContact as ParsedContact
from server.contexts.memory.domain.contacts_parse import ParsedFileResult as ParsedFileResult
from server.contexts.memory.domain.contacts_parse import ResolvedFormat as ResolvedFormat
from server.contexts.memory.domain.contacts_parse import _assemble_name as _assemble_name
from server.contexts.memory.domain.contacts_parse import (
    _finalize_profile as _finalize_profile,
)
from server.contexts.memory.domain.contacts_parse import _infer_im_kind as _infer_im_kind
from server.contexts.memory.domain.contacts_parse import _parse_gender as _parse_gender
from server.contexts.memory.domain.contacts_parse import (
    contact_match_keys as contact_match_keys,
)
from server.contexts.memory.domain.contacts_parse import (
    decode_import_bytes as decode_import_bytes,
)
from server.contexts.memory.domain.contacts_parse import (
    detect_import_format as detect_import_format,
)
from server.contexts.memory.domain.contacts_parse import (
    parse_contacts_file as parse_contacts_file,
)
from server.contexts.memory.domain.contacts_parse import parse_csv as parse_csv
from server.contexts.memory.domain.contacts_parse import parse_vcard as parse_vcard
from server.contexts.memory.people.models import (
    MAX_PEOPLE,
    Identifier,
    PeopleState,
    PersonProfile,
    StrictModel,
    public_person,
    validate_profile,
)
from server.contexts.memory.people.rules import (
    _merge_contacts,
    _merge_unique_strings,
    append_audit,
    check_version,
    get_person,
    new_person_record,
    remember,
    replay,
    request_key,
    sync_person_profile,
)
from server.kernel.errors import ConflictError, InvalidRequestError

if TYPE_CHECKING:
    from server.contexts.memory.people.service import PeopleService
    from server.kernel.owner.tenancy import Principal


# ---------- 查重与安全合并 ----------


def find_import_candidates(
    state: PeopleState, profile: dict[str, Any], *, limit: int = 5
) -> list[dict[str, Any]]:
    """按姓名、别名与归一化联系方式（含手机号去横杠/去+86）查找已存在候选。"""
    names = {profile["name"].casefold(), *(a.casefold() for a in profile.get("aliases", []))}
    keys = contact_match_keys(profile.get("contacts", []))
    hits: list[dict[str, Any]] = []
    for rec in state.persons.values():
        if rec["trashed_at"] is not None or rec["merged_into_id"] is not None:
            continue
        rp = rec["profile"]
        rec_names = {rp["name"].casefold(), *(a.casefold() for a in rp.get("aliases", []))}
        rec_keys = contact_match_keys(rp.get("contacts", []))
        if (names & rec_names) or (keys and (keys & rec_keys)):
            hits.append({
                "person_id": rec["id"],
                "name": rp["name"],
                "organization": rp.get("organization", ""),
                "title": rp.get("title", ""),
                "version": rec["version"],
            })
            if len(hits) >= limit:
                break
    return hits


def merge_imported_profile(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """将导入联系人安全增量合并到已有档案：保留本地姓名与已填字段，补齐空缺并求并联系方式/别名/标签。"""
    merged: dict[str, Any] = deepcopy(existing)
    # 若导入名与本地主姓名不同，收纳进别名而不覆盖用户原有称呼
    incoming_aliases = list(incoming.get("aliases", []))
    in_name = str(incoming.get("name") or "").strip()
    ex_name = str(existing.get("name") or "").strip()
    if in_name and in_name.casefold() != ex_name.casefold():
        incoming_aliases.insert(0, in_name)
    merged["aliases"] = _merge_unique_strings(
        existing.get("aliases", []),
        [a for a in incoming_aliases if a.casefold() != ex_name.casefold()],
        20,
    )
    for field_name in ("organization", "department", "title", "city"):
        if not str(merged.get(field_name) or "").strip():
            val = str(incoming.get(field_name) or "").strip()
            if val:
                merged[field_name] = val
    if (
        merged.get("gender", "unknown") == "unknown"
        and incoming.get("gender", "unknown") != "unknown"
    ):
        merged["gender"] = incoming["gender"]
    if merged.get("birth") is None and incoming.get("birth") is not None:
        merged["birth"] = deepcopy(incoming["birth"])
    merged["contacts"] = _merge_contacts(existing.get("contacts", []), incoming.get("contacts", []))
    merged["tags"] = _merge_unique_strings(existing.get("tags", []), incoming.get("tags", []), 30)
    in_summary = str(incoming.get("summary") or "").strip()
    ex_summary = str(existing.get("summary") or "").strip()
    if in_summary:
        if not ex_summary:
            merged["summary"] = in_summary[:2000]
        elif in_summary not in ex_summary:
            merged["summary"] = f"{ex_summary}\n{in_summary}"[:2000]
    extra = dict(existing.get("extra", {}))
    for k, v in (incoming.get("extra") or {}).items():
        if k not in extra:
            extra[k] = deepcopy(v)
    merged["extra"] = dict(list(extra.items())[:30])
    return validate_profile(merged)


# ---------- 预览与提交用例 ----------


class ImportCommitItem(StrictModel):
    """单条待提交的导入联系人指令。"""

    action: Literal["create", "merge", "skip"] = "create"
    profile: PersonProfile
    target_person_id: Identifier | None = None
    target_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _validate_target(self) -> ImportCommitItem:
        """合并动作必须显式提供目标人物与版本；其他动作不得附带目标。"""
        if self.action == "merge":
            if self.target_person_id is None or self.target_version is None:
                raise ValueError("合并已有联系人必须提供 target_person_id 与 target_version")
        elif self.target_person_id is not None or self.target_version is not None:
            raise ValueError("仅合并动作允许提供 target_person_id 与 target_version")
        return self


class ImportCommitInput(StrictModel):
    """批量导入提交请求模型。"""

    items: list[ImportCommitItem] = Field(min_length=1, max_length=MAX_IMPORT_ITEMS)


def _active_people_count(state: PeopleState) -> int:
    """统计本人当前活动人物数（不含回收站与已合并源档案）。"""
    return sum(
        1
        for rec in state.persons.values()
        if rec["trashed_at"] is None and rec.get("merged_into_id") is None
    )


async def preview_import_op(
    service: PeopleService,
    who: Principal,
    data: bytes,
    *,
    filename: str = "",
    fmt: ImportFormat = "auto",
) -> dict[str, Any]:
    """只读解析上传的 .vcf / .csv 文件并与本人现有通讯录查重，返回可确认预览清单。"""
    tenant, user = await service._workspace.require_employee(who)
    parsed = parse_contacts_file(data, filename=filename, fmt=fmt)
    state = await service._store.snapshot(tenant, user)
    remaining_quota = max(0, MAX_PEOPLE - _active_people_count(state))

    seen_names: dict[str, int] = {}
    seen_contacts: dict[str, int] = {}
    preview_items: list[dict[str, Any]] = []
    new_count = 0
    duplicate_count = 0

    for idx, entry in enumerate(parsed.items):
        profile = entry.profile
        candidates = find_import_candidates(state, profile, limit=5)
        item_warnings = list(entry.warnings)

        # 检测文件内部重复条目
        dup_in_file_idx: int | None = None
        name_key = profile["name"].casefold()
        if name_key in seen_names:
            dup_in_file_idx = seen_names[name_key]
        c_keys = contact_match_keys(profile.get("contacts", []))
        if dup_in_file_idx is None:
            for ck in c_keys:
                if ck in seen_contacts:
                    dup_in_file_idx = seen_contacts[ck]
                    break
        seen_names.setdefault(name_key, idx)
        for ck in c_keys:
            seen_contacts.setdefault(ck, idx)

        duplicate_in_file = dup_in_file_idx is not None
        if dup_in_file_idx is not None:
            item_warnings.append(f"与文件内第 {dup_in_file_idx + 1} 条联系人疑似重复")

        if candidates:
            status = "duplicate"
            suggested_action = "merge"
            duplicate_count += 1
        elif duplicate_in_file:
            status = "duplicate_in_file"
            suggested_action = "skip"
            duplicate_count += 1
        else:
            status = "new"
            suggested_action = "create"
            new_count += 1

        preview_items.append({
            "index": idx,
            "profile": profile,
            "status": status,
            "duplicate_in_file": duplicate_in_file,
            "candidates": candidates,
            "suggested_action": suggested_action,
            "warnings": item_warnings,
        })

    return {
        "format": parsed.fmt,
        "total_rows": parsed.total_rows,
        "valid_count": len(preview_items),
        "skipped_count": parsed.skipped_count,
        "new_count": new_count,
        "duplicate_count": duplicate_count,
        "remaining_quota": remaining_quota,
        "warnings": parsed.warnings,
        "items": preview_items,
    }


async def commit_import_op(
    service: PeopleService,
    who: Principal,
    raw_items: list[dict[str, Any]],
    request_id: str,
) -> dict[str, Any]:
    """幂等、原子地批量新建或增量合并已确认的导入联系人。"""
    key = request_key(request_id)
    try:
        batch = ImportCommitInput.model_validate({"items": raw_items})
    except ValidationError as exc:
        raise InvalidRequestError(f"导入提交数据无效：{exc.errors()[0]['msg']}") from exc

    tenant, user = await service._workspace.require_employee(who)
    attachment_ids: list[str] = []
    for item in batch.items:
        if item.action != "skip":
            attachment_ids.extend(item.profile.attachment_file_ids)
    if attachment_ids:
        await service._require_files(who, attachment_ids)

    payload = {"op": "import_people", "items": [i.model_dump() for i in batch.items]}

    async def guard() -> None:
        """事务里再核一次：调用者仍是这家租户的员工。"""
        await service._workspace.require_employee(who)

    async with service._store.transaction(tenant, user, guard) as state:
        if (cached := replay(state, key, payload)) is not None:
            return cached

        create_needed = sum(1 for item in batch.items if item.action == "create")
        active_now = _active_people_count(state)
        if active_now + create_needed > MAX_PEOPLE:
            raise ConflictError(
                f"本次新建 {create_needed} 位联系人后总数将达 {active_now + create_needed}，"
                f"超过上限（{MAX_PEOPLE}）"
            )

        now = service._now()
        created: list[dict[str, Any]] = []
        merged_by_id: dict[str, dict[str, Any]] = {}
        initial_versions: dict[str, int] = {}
        skipped_count = 0

        for item in batch.items:
            if item.action == "skip":
                skipped_count += 1
                continue
            profile_dict = item.profile.model_dump()
            if item.action == "create":
                rec = new_person_record(profile_dict, now)
                state.persons[rec["id"]] = rec
                append_audit(
                    state, "people.person.created", "person", rec["id"], rec["version"], now
                )
                created.append(public_person(rec))
            else:
                assert item.target_person_id is not None and item.target_version is not None
                rec = get_person(state, item.target_person_id, active=True)
                if item.target_person_id in initial_versions:
                    if initial_versions[item.target_person_id] != item.target_version:
                        raise ConflictError("同一批次对同一目标联系人提供了不一致的版本号")
                else:
                    check_version(rec, item.target_version)
                    initial_versions[item.target_person_id] = item.target_version
                next_profile = merge_imported_profile(rec["profile"], profile_dict)
                sync_person_profile(rec, next_profile, now)
                append_audit(
                    state, "people.person.updated", "person", rec["id"], rec["version"], now
                )
                merged_by_id[rec["id"]] = public_person(rec)

        merged_list = list(merged_by_id.values())
        append_audit(
            state, "people.import.committed", "import", key, len(created) + len(merged_list), now
        )
        result = {
            "created_count": len(created),
            "merged_count": len(merged_list),
            "skipped_count": skipped_count,
            "created": created,
            "merged": merged_list,
        }
        remember(state, key, payload, result)
        return result
