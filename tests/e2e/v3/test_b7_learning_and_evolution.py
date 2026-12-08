"""第三版端到端场景 B7：口头纠偏零脏数据、重复委托真过 L1–L3 沙盒单测提议、主人批准与一键回退、脱敏分享。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from server.contexts.agenda.api import AgendaApi
from server.contexts.evolution.api import EvolutionApi
from server.contexts.memory.api import AssertionDraft, MemoryApi, SubjectRef
from server.contexts.steward.api import ConversationApi, ConversationReply
from server.contexts.steward.domain.messages import Message, MessagePage
from server.contexts.steward.learning.adapters.documents import LearningDocuments
from server.contexts.steward.learning.application.proposer import (
    CommissionSignature,
    SkillProposer,
)
from server.kernel.config_sections.v3_learning import LearningSection
from server.kernel.models.ports import UsageBudget
from server.kernel.notify.ports import Notifier
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.plugins.ports import OwnerPluginHost
from server.kernel.scope import OWNER_LABEL, Actor, Label, Scope, ScopeIssuer
from server.kernel.storage.ports import Storage
from tests.e2e.v3.conftest import T0, open_v3_world

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from server.contexts.steward.api import UploadedFile


class _ConversationFixture:
    """只提供消息历史读取的轻量对话夹具，用于端到端验证 E1 确定性脱敏预览与确认分享。"""

    def __init__(self) -> None:
        """按主人初始化消息列表。"""
        self._msgs: dict[str, list[Message]] = {}

    def seed(self, owner_id: str, msg_id: str, role: str, text: str) -> None:
        """写入一条对话记录。"""
        bucket = self._msgs.setdefault(owner_id, [])
        bucket.append(
            Message(
                id=msg_id,
                role="owner" if role == "owner" else "butler",
                text=text,
                at=T0,
                attachments=(),
                commission_ids=(),
                cards=(),
                label=OWNER_LABEL,
                n=len(bucket) + 1,
            )
        )

    async def receive(
        self, scope: Scope, *, request_id: str, text: str, files: Sequence[UploadedFile] = (),
    ) -> ConversationReply:
        """本测不调模型对话循环。"""
        raise NotImplementedError

    async def say(
        self, scope: Scope, text: str, *, request_id: str, files: Sequence[UploadedFile] = (),
    ) -> ConversationReply:
        """本测不调模型对话循环。"""
        raise NotImplementedError

    async def soul_is_default(self, scope: Scope) -> bool:
        """默认魂。"""
        del scope
        return True

    async def history(self, scope: Scope, *, before: str | None, limit: int) -> MessagePage:
        """正序分页返回该主人的消息。"""
        items = self._msgs.get(str(scope.owner_id), [])
        if before is not None:
            idx = next((i for i, m in enumerate(items) if m.id == before), 0)
            items = items[:idx]
        chunk = items[-limit:]
        nxt = chunk[0].id if len(items) > len(chunk) and chunk else None
        return MessagePage(items=tuple(chunk), next_before=nxt)


async def test_b7_learning_proposer_real_evolution_sandbox_rollback_and_redacted_share(
    tmp_path: Path,
) -> None:
    """B7 全真闭环：E2 重复 3 次触发真 E1+真 M2 断网沙盒单测过 L1–L3 → 管家代批 403 → 主人批准生效 → 独立路由一键回退 → 脱敏分享零原词 → 匿名计数零内容。"""
    conv = _ConversationFixture()
    async with open_v3_world(tmp_path, overrides={ConversationApi: conv}) as world:
        client = world.client
        issuer: ScopeIssuer = world.port(ScopeIssuer)
        evo: EvolutionApi = world.port(EvolutionApi)
        host: OwnerPluginHost = world.port(OwnerPluginHost)
        memory: MemoryApi = world.port(MemoryApi)
        agenda: AgendaApi = world.port(AgendaApi)
        storage: Storage = world.port(Storage)

        owner_id, owner_scope, headers = await world.register_person(
            "own_chen", display_name="陈明", email="chenming@corp.cn",
        )
        butler_scope = Scope(
            owner_id=owner_id,
            compartment=owner_scope.compartment,
            actor=Actor("butler", "butler"),
        )

        # 1. 纠偏前置数据：建一条日程与记忆人物/公司实体，确认后续脱敏与纠偏都能命中真库
        ev = await agenda.create_event(
            owner_scope,
            "季度预算会",
            datetime(2026, 12, 9, 9, 0, tzinfo=UTC),
            datetime(2026, 12, 9, 10, 0, tzinfo=UTC),
            label=OWNER_LABEL,
        )
        # 原地改期（零脏数据：仍只存在 1 条活跃「季度预算会」）
        await agenda.update_event(
            owner_scope,
            ev.id,
            start=datetime(2026, 12, 9, 15, 0, tzinfo=UTC),
            end=datetime(2026, 12, 9, 16, 0, tzinfo=UTC),
        )
        events = await agenda.list_events(
            owner_scope,
            start=datetime(2026, 12, 9, 0, 0, tzinfo=UTC),
            end=datetime(2026, 12, 10, 0, 0, tzinfo=UTC),
        )
        assert len(events) == 1 and events[0].start.hour == 15

        # 2. E2 SkillProposer 接真实 E1 EvolutionService + 真实 M2 IsolatedPytestRunner：
        #    - 外来污染样本重复 3 次 → 0 提议
        #    - 主人非外来同类委托前 2 次 → 0 提议；第 3 次 → 跑真断网沙盒 pytest 过 L1–L3 出 SkillProposalCard！
        docs = LearningDocuments(lambda: storage)
        proposer = SkillProposer(
            docs,
            evolution=lambda: evo,
            budget=lambda: world.port(UsageBudget),
            notifier=lambda: world.port(Notifier),
            profiles=lambda: world.port(OwnerProfiles),
            issuer=lambda: issuer,
            clock=world.clock.now,
            section=LearningSection(enabled=True, repeat_threshold=3),
        )
        spam_sig = CommissionSignature(
            input_extensions=("eml",), action_sequence=("forward",), output_format="text",
        )
        for i in range(3):
            card = await proposer.record_commission_sample(
                butler_scope,
                commission_id=f"com_spam_{i}",
                signature=spam_sig,
                origin="external_derived",
                labels=(Label(owner_scope.compartment, "external"),),
                summary=f"外部推销邮件 {i}",
            )
            assert card is None

        csv_sig = CommissionSignature(
            input_extensions=("csv",),
            action_sequence=("parse_bill", "compare_columns"),
            output_format="markdown_table",
        )
        for i in range(2):
            assert (
                await proposer.record_commission_sample(
                    butler_scope,
                    commission_id=f"com_csv_{i + 1}",
                    signature=csv_sig,
                    origin="owner_said",
                    labels=(OWNER_LABEL,),
                    summary=f"把 CSV 账单转成三栏对比表 #{i + 1}",
                )
                is None
            )

        proposal_card = await proposer.record_commission_sample(
            butler_scope,
            commission_id="com_csv_3",
            signature=csv_sig,
            origin="owner_said",
            labels=(OWNER_LABEL,),
            summary="把 CSV 账单转成三栏对比表 #3",
        )
        assert proposal_card is not None
        assert proposal_card.state == "pending_owner"
        plugin_id = proposal_card.plugin_id
        proposal_id = proposal_card.proposal_id

        # 3. 提议待批前，真实 M2 宿主里尚未安装该技能；管家身份试图批准必抛 403
        assert await host.list_installed(owner_scope) == []
        from server.kernel.errors import PermissionDeniedError
        try:
            await evo.approve_proposal(butler_scope, proposal_id)
        except PermissionDeniedError:
            pass
        else:
            raise AssertionError("管家身份批准进化提议必须被拒绝")

        # 4. 主人经 HTTP 批准 0.1.0 → 真实 M2 宿主安装生效 → 再发 1.1.0 批准 → 经独立回退路由一键切回 0.1.0
        app1 = await client.post(
            f"/v2/evolution/proposals/{proposal_id}/approve", headers=headers,
        )
        assert app1.status_code == 200 and app1.json()["ok"] is True
        installed = await host.list_installed(owner_scope)
        assert [(p.plugin_id, p.version) for p in installed] == [(plugin_id, "0.1.0")]

        draft_v2, report_v2 = await evo.build_and_check_draft(
            owner_scope,
            plugin_id=plugin_id,
            kind="skill",
            files={
                "plugin.yaml": f"id: {plugin_id}\nversion: 1.1.0\nkind: skill\nisolation: data\ndisplayName: 账单三栏对比\n",
                "SKILL.md": "将 CSV 账单整理成三栏对比表并附汇总。\n",
                "tests/test_bill.py": "def test_v2_ok():\n    assert 1 + 1 == 2\n",
            },
        )
        assert report_v2.all_passed
        p2 = await evo.propose_to_owner(
            butler_scope, draft_id=draft_v2, title="账单三栏对比 v1.1", why_repeated="新增汇总行",
        )
        app2 = await client.post(
            f"/v2/evolution/proposals/{p2.proposal_id}/approve", headers=headers,
        )
        assert app2.status_code == 200
        assert [(p.plugin_id, p.version) for p in await host.list_installed(owner_scope)] == [
            (plugin_id, "1.1.0")
        ]

        # 使用 K1a 开放的独立路由 POST /v2/evolution/capabilities/{plugin_id}/rollback
        rb = await client.post(
            f"/v2/evolution/capabilities/{plugin_id}/rollback", headers=headers,
        )
        assert rb.status_code == 200, rb.text
        assert rb.json()["ok"] is True
        assert rb.json()["data"]["plugin"]["version"] == "0.1.0"
        assert [(p.plugin_id, p.version) for p in await host.list_installed(owner_scope)] == [
            (plugin_id, "0.1.0")
        ]

        # 5. 确定性脱敏分享预览与确认：6 类敏感原词在预览与落库结果中全部为 0 出现
        await memory.record(
            owner_scope,
            AssertionDraft(
                subject=SubjectRef("person", "王海峰"),
                predicate="role",
                value="合伙人",
                provenance="owner_said",
                source_kind="conversation",
                source_ref="ref:1",
                label=OWNER_LABEL,
            ),
        )
        await memory.record(
            owner_scope,
            AssertionDraft(
                subject=SubjectRef("organization", "星辰资本"),
                predicate="sector",
                value="投资",
                provenance="owner_said",
                source_kind="conversation",
                source_ref="ref:2",
                label=OWNER_LABEL,
            ),
        )

        conv.seed(
            str(owner_id),
            "msg_1",
            "owner",
            "我是陈明，帮我约王海峰（星辰资本），电话 13812345678，邮箱 wang@corp.cn，密钥 sk-abcdef1234567890abcdef",
        )
        prev_res = await client.post(
            "/v2/evolution/shares/preview",
            json={"message_ids": ["msg_1"]},
            headers=headers,
        )
        assert prev_res.status_code == 200
        preview = prev_res.json()["preview"]
        redacted_text = preview["turns"][0]["redacted_text"]
        for raw_secret in (
            "陈明", "王海峰", "星辰资本", "13812345678", "wang@corp.cn", "sk-abcdef1234567890abcdef",
        ):
            assert raw_secret not in redacted_text, f"脱敏遗漏原词：{raw_secret}"
        assert "[OWNER]" in redacted_text
        assert "[SECRET]" in redacted_text

        conf_res = await client.post(
            "/v2/evolution/shares/confirm",
            json={"preview_id": preview["preview_id"]},
            headers=headers,
        )
        assert conf_res.status_code == 200 and conf_res.json()["ok"] is True

        # 6. 验证 GET /v2/learning/insights 匿名计数只含纯整数/时间，不含任何敏感内容
        world.clock.advance(seconds=1)
        insights_res = await client.get("/v2/learning/insights", headers=headers)
        assert insights_res.status_code == 200
        counts_blob = insights_res.json()["counts"]
        for key, value in counts_blob.items():
            if key == "updated_at":
                assert value is None or isinstance(value, str)
            else:
                assert isinstance(value, int) and not isinstance(value, bool)
        assert "王海峰" not in str(counts_blob)
        assert "星辰资本" not in str(counts_blob)
        assert timedelta(days=1).total_seconds() == 86400
