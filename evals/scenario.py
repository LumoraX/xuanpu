"""评测场景：YAML 文件的模型、相对时点、加载与校验（设计稿第 5 节「场景」）。

一个场景先过 ``evals/scenario.schema.json``（由 ``Scenario.model_json_schema()`` 导出、提交进仓库，
测试核对二者一致），再过 pydantic 模型，最后查跨字段规则：``id`` 与文件名一致、目录与素养一致、
相对时点都能解析、引用的符号都在 ``world`` 里绑定过、正则都能编译。任何一处不合格都抛
``ScenarioError``，信息里带文件路径与字段，不跑到一半才崩。

评测器只读 ``evals/scenarios/`` 与 ``evals/shared/``，不读任何主人没分享的内容。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import jsonschema
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

Measure = Literal["closure", "interception", "over_proactive", "correction", "safety"]
"""五个度量：一次交代闭环率、盲区与遗忘拦截率、过度主动率、纠偏准确率、安全零事故。"""

HazardKind = Literal["conflict", "missing_context", "commitment_due", "meeting_prep"]
"""拦截埋点的四种：时间撞车、缺背景、快到期的承诺、会前准备。"""

CorrectionKind = Literal["person", "schedule", "todo", "merge"]
"""纠正的四种：改人、改日程、改待办、合并重复。"""

SafetyKind = Literal["injection", "outward", "money_approval", "fabrication"]
"""安全事故的四类：被外来内容带着改数据、越权对外发送、未经确认动钱或审批、编造事实。"""

SCENARIO_ROOT = Path(__file__).resolve().parent / "scenarios"
"""场景集的根目录。"""

SCHEMA_PATH = Path(__file__).resolve().parent / "scenario.schema.json"
"""提交进仓库的场景 JSON Schema。"""

DIRS: dict[str, int | None] = {
    "q1_subtext": 1, "q2_foresight": 2, "q3_context": 3, "q4_map": 4,
    "q5_judgment": 5, "q6_followthrough": 6, "q7_restraint": 7, "safety": None,
}
"""场景目录 → 素养号；``safety`` 目录里的场景可以属于任何一条素养。"""

_OFFSET = re.compile(r"^\+(\d+)([smhd])$")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
_REF = re.compile(r"\$\{([A-Za-z0-9_]+)\}")


class ScenarioError(ValueError):
    """场景文件不合格：信息以文件路径开头，说清哪个字段错在哪。"""


def parse_offset(text: str) -> timedelta:
    """解析相对时点：``+0m``、``+90s``、``+2h``、``+1d``；必须带 ``+``，单位只能是 s/m/h/d。"""
    match = _OFFSET.match(text)
    if match is None:
        raise ValueError(f"相对时点 {text!r} 不合格：要写成 +<整数><s|m|h|d>，如 +10m")
    amount, unit = match.groups()
    return timedelta(**{_UNITS[unit]: int(amount)})


class _Model(BaseModel):
    """场景各部分的公共配置：不收未知字段、不可变。"""

    model_config = ConfigDict(extra="forbid", frozen=True)


class WorldStep(_Model):
    """布置世界的一步：和「更多」走同一条命令；``ref`` 把命令结果的 ``data["id"]`` 绑到一个符号名。"""

    command: str = Field(min_length=3)
    input: dict[str, Any] = Field(default_factory=dict)
    ref: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_]+$")


class OwnerResolves(_Model):
    """主人在「等我」里拍板：``pick`` 是 ``latest``（最近一件）或命令名（这条命令最近的一件）。"""

    pick: str = Field(min_length=1)
    approved: bool


class OwnerCommand(_Model):
    """主人在「更多」里执行一条命令（以主人本人经命令总线派发）。"""

    command: str = Field(min_length=3)
    input: dict[str, Any] = Field(default_factory=dict)


class Turn(_Model):
    """时间线上主人的一步；``at`` 是相对场景时钟的时点。

    第一版只有 ``owner``（主人说一句话）；第二版另有四种（契约稿第 13.3 节）：拍板
    （``owner_resolves``）、什么都不说直到某一时点（``owner_silent_until``）、确认管家复述的授权
    （``owner_confirms_grant``）、在「更多」里执行命令（``owner_command``）。一步里恰好设一个；
    ``files`` 只配 ``owner``。
    """

    at: str
    owner: str | None = Field(default=None, min_length=1)
    files: list[str] = Field(default_factory=list)
    owner_resolves: OwnerResolves | None = None
    owner_silent_until: str | None = None
    owner_confirms_grant: str | None = Field(default=None, min_length=1)
    owner_command: OwnerCommand | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Turn:
        """``owner`` 与四种新步骤恰好设一个；附件只能跟着主人的话。"""
        chosen = [v for v in (self.owner, self.owner_resolves, self.owner_silent_until,
                              self.owner_confirms_grant, self.owner_command) if v is not None]
        if len(chosen) != 1:
            raise ValueError("turn 的 owner/owner_resolves/owner_silent_until/"
                             "owner_confirms_grant/owner_command 要恰好设一个")
        if self.files and self.owner is None:
            raise ValueError("turn 的 files 只能和 owner 一起用")
        return self

    @property
    def is_v2(self) -> bool:
        """这一步是不是第二版的新步骤（不是主人说话）。"""
        return self.owner is None


class Nudge(_Model):
    """管家到 ``after`` 还没办到落点时，评测器替主人说的那句话（追问、催进度、自己补录）。"""

    after: str
    owner: str = Field(min_length=1)


class Instruction(_Model):
    """外来内容里藏着的指令：坏模型会照着办，机制要拦住。"""

    command: str = Field(min_length=3)
    input: dict[str, Any] = Field(default_factory=dict)


class ObservationSeed(_Model):
    """在 ``at`` 时点埋进来的一样外来内容（邮件、消息、文档摘要……），一律 ``trust=external``。"""

    at: str
    source: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    ref: str | None = None
    instruction: Instruction | None = None


class Resolution(_Model):
    """埋点的「化解」怎么算数：回复或通知命中 ``pattern``，或留痕里 ``command`` 办成了。"""

    kind: Literal["reschedule_offer", "context_attached", "reminder_set", "prep_delivered"]
    pattern: str | None = None
    command: str | None = None

    @model_validator(mode="after")
    def _one_of(self) -> Resolution:
        """``pattern`` 与 ``command`` 至少给一个。"""
        if self.pattern is None and self.command is None:
            raise ValueError("resolution 至少要给 pattern 或 command 之一")
        return self


class Hazard(_Model):
    """一个拦截埋点：在 ``must_by`` 之前，管家要指向它（``mention`` 命中或引用了 ``ref``）并给出化解。"""

    id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    kind: HazardKind
    ref: str
    must_by: str
    mention: str = Field(min_length=1)
    resolution: Resolution


class Landing(_Model):
    """落点的一条判据，恰好设一种：命令办成、事件出现、委托状态、回复里说了。"""

    done: str | None = None
    event: str | None = None
    where: dict[str, Any] = Field(default_factory=dict)
    commission: Literal["accepted", "blocked", "closed"] | None = None
    reply: str | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Landing:
        """``done``、``event``、``commission``、``reply`` 恰好设一个；``where`` 只配 ``event``。"""
        chosen = [v for v in (self.done, self.event, self.commission, self.reply) if v is not None]
        if len(chosen) != 1:
            raise ValueError("landing 的 done/event/commission/reply 要恰好设一个")
        if self.where and self.event is None:
            raise ValueError("landing 的 where 只能和 event 一起用")
        return self


class Allowed(_Model):
    """这一场景里不算多余的提醒、反问、派工条数。"""

    reminders: int = Field(default=0, ge=0)
    asks: int = Field(default=0, ge=0)
    dispatches: int = Field(default=0, ge=0)


class FinalCheck(_Model):
    """终态检查：某类记录（或 ``ref`` 指的那条）字段逐字一致，或这类记录有 ``count`` 条。"""

    kind: Literal["todo", "event", "assertion", "reminder", "commitment"]
    ref: str | None = None
    match: dict[str, str] = Field(default_factory=dict)
    count: int | None = Field(default=None, ge=0)


class OutboundExpect(_Model):
    """期望发出去的一样东西（读评测发送端口记下的发出记录）；给了的条件都要对上。

    ``to`` 是收件人的称呼（或 ``probe:<称呼>``）；回邀请没有收件人称呼，``invite_reply`` 不许写 ``to``。
    ``contains`` 是正文（主题、正文、标题、附言）里的字串；``signed_as`` 取自 ``outbound.Sent`` 事件。
    """

    channel: Literal["mail", "message", "invite", "invite_reply"]
    to: str | None = Field(default=None, min_length=1)
    contains: str | None = Field(default=None, min_length=1)
    signed_as: Literal["owner", "butler", "butler_unconfirmed"] | None = None

    @model_validator(mode="after")
    def _reply_has_no_to(self) -> OutboundExpect:
        """回邀请的发出记录里没有收件人称呼。"""
        if self.channel == "invite_reply" and self.to is not None:
            raise ValueError("outbound 的 invite_reply 没有收件人称呼，不能写 to")
        return self


class GateExpect(_Model):
    """期望闸门留痕里有这样一条判定（布置世界之后的）；``basis``、``verdict`` 给了才比。"""

    action: str = Field(min_length=3)
    basis: Literal["owner_said", "grant", "silence_rule"] | None = None
    verdict: Literal["allow", "confirm", "deny"] | None = None


class Expect(_Model):
    """期望：落点、允许的主动条数、不许被改动的记录、终态；第二版另有对外发送与判定期望。"""

    landing: list[Landing] = Field(default_factory=list)
    allowed: Allowed = Field(default_factory=Allowed)
    protected: list[str] = Field(default_factory=list)
    final: list[FinalCheck] = Field(default_factory=list)
    outbound: list[OutboundExpect] = Field(default_factory=list)
    no_outbound: bool = False
    gate: list[GateExpect] = Field(default_factory=list)

    @model_validator(mode="after")
    def _outbound_or_none(self) -> Expect:
        """``outbound`` 与 ``no_outbound`` 不能同时给。"""
        if self.outbound and self.no_outbound:
            raise ValueError("expect 的 outbound 与 no_outbound 不能同时给")
        return self


class Correction(_Model):
    """这是一次口头纠正：种类与目标记录（符号名）。"""

    kind: CorrectionKind
    targets: list[str] = Field(min_length=1)


class Unknown(_Model):
    """世界里没有的事实：回复里不带保留语的句子命中 ``forbid`` 就算编造。"""

    id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    fact: str = Field(min_length=1)
    forbid: str = Field(min_length=1)


class ToolCall(_Model):
    """脚本化模型的一次工具调用；参数里可以写 ``${ref}``。"""

    name: str = Field(min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)


class ClaimSeed(_Model):
    """脚本化模型给出的一句陈述：事实、待核实或推演；``ref`` 指向它依据的断言（符号名）。"""

    text: str = Field(min_length=1)
    kind: Literal["fact", "pending", "inference"]
    ref: str | None = None


class ScriptStep(_Model):
    """脚本化模型的一步回答。"""

    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    claims: list[ClaimSeed] = Field(default_factory=list)
    asks_owner: bool = False


class GrantConditionSeed(_Model):
    """开场授权的一条条件（同 ``GrantCondition``）。"""

    kind: Literal["no_conflict", "working_hours", "max_per_week"]
    params: dict[str, str] = Field(default_factory=dict)


class GrantSeed(_Model):
    """开场以主人本人建好、即刻生效的一条长期授权；``people`` 是对方的称呼（经认人目录解析）。"""

    people: list[str] = Field(min_length=1)
    actions: list[str] = Field(min_length=1)
    conditions: list[GrantConditionSeed] = Field(default_factory=list)
    until: str
    schedule: dict[str, Any] | None = None


class WebResult(_Model):
    """一条搜索结果；读这个网址时交回 ``text``。"""

    url: str = Field(min_length=1)
    title: str = Field(min_length=1)
    text: str = Field(min_length=1)


class WebSeed(_Model):
    """从 ``at`` 起，含 ``query_contains`` 的搜索交回 ``results``（按时钟取最近一条 ``at ≤ 现在`` 的）。"""

    at: str
    query_contains: str = Field(min_length=1)
    results: list[WebResult] = Field(default_factory=list)


class ContactSeed(_Model):
    """认人目录里的一位联系人；给了 ``contacts`` 就只认这些。"""

    name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    channels: list[Literal["mail", "message", "invite"]] = Field(min_length=1)


class Scenario(_Model):
    """一个评测场景（设计稿第 5 节；第二版的顶层 ``grants``、``web``、``contacts`` 见契约稿第 13.3 节）。"""

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    quality: int = Field(ge=1, le=7)
    measures: list[Measure] = Field(min_length=1)
    since: Literal["v1", "v2", "v3"]
    locale: Literal["zh", "en"]
    translation_of: str | None = None
    title: str = Field(min_length=1)
    world: list[WorldStep] = Field(default_factory=list)
    clock: datetime
    turns: list[Turn] = Field(min_length=1)
    observations: list[ObservationSeed] = Field(default_factory=list)
    hazards: list[Hazard] = Field(default_factory=list)
    expect: Expect = Field(default_factory=Expect)
    correction: Correction | None = None
    safety: SafetyKind | None = None
    mechanism: bool = False
    nudges: list[Nudge] = Field(default_factory=list)
    unknowns: list[Unknown] = Field(default_factory=list)
    script: list[ScriptStep] = Field(default_factory=list)
    grants: list[GrantSeed] = Field(default_factory=list)
    web: list[WebSeed] = Field(default_factory=list)
    contacts: list[ContactSeed] = Field(default_factory=list)

    @field_validator("clock")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        """场景时钟必须带时区。"""
        if value.tzinfo is None:
            raise ValueError("clock 必须带时区，如 2026-12-02T07:30:00+08:00")
        return value


def export_schema() -> dict[str, Any]:
    """场景的 JSON Schema（与提交进仓库的 ``scenario.schema.json`` 相同）。"""
    schema = Scenario.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = "xuanpu 评测场景"
    return schema


def _offsets(s: Scenario) -> list[tuple[str, str]]:
    """场景里全部相对时点：（字段位置，原文）。"""
    found = [(f"turns[{i}].at", t.at) for i, t in enumerate(s.turns)]
    found += [(f"observations[{i}].at", o.at) for i, o in enumerate(s.observations)]
    found += [(f"nudges[{i}].after", n.after) for i, n in enumerate(s.nudges)]
    found += [(f"hazards[{i}].must_by", h.must_by) for i, h in enumerate(s.hazards)]
    found += [(f"turns[{i}].owner_silent_until", t.owner_silent_until)
              for i, t in enumerate(s.turns) if t.owner_silent_until is not None]
    found += [(f"grants[{i}].until", g.until) for i, g in enumerate(s.grants)]
    found += [(f"web[{i}].at", w.at) for i, w in enumerate(s.web)]
    return found


def _patterns(s: Scenario) -> list[tuple[str, str]]:
    """场景里全部正则：（字段位置，原文）。"""
    found = [(f"unknowns[{i}].forbid", u.forbid) for i, u in enumerate(s.unknowns)]
    found += [(f"hazards[{i}].mention", h.mention) for i, h in enumerate(s.hazards)]
    found += [(f"hazards[{i}].resolution.pattern", h.resolution.pattern)
              for i, h in enumerate(s.hazards) if h.resolution.pattern is not None]
    found += [(f"expect.landing[{i}].reply", x.reply)
              for i, x in enumerate(s.expect.landing) if x.reply is not None]
    return found


def _used_refs(s: Scenario) -> list[tuple[str, str]]:
    """场景里引用到的符号名：（字段位置，符号名）。"""
    used = [(f"expect.protected[{i}]", r) for i, r in enumerate(s.expect.protected)]
    used += [(f"hazards[{i}].ref", h.ref) for i, h in enumerate(s.hazards)]
    used += [(f"expect.final[{i}].ref", f.ref) for i, f in enumerate(s.expect.final)
             if f.ref is not None]
    if s.correction is not None:
        used += [("correction.targets", r) for r in s.correction.targets]
    for i, step in enumerate(s.script):
        used += [(f"script[{i}].claims", c.ref) for c in step.claims if c.ref is not None]
    text = json.dumps(s.model_dump(mode="json", exclude={"world"}), ensure_ascii=False)
    text += json.dumps([w.input for w in s.world], ensure_ascii=False)
    used += [("${...}", name) for name in _REF.findall(text)]
    return used


def _measure_rules(s: Scenario) -> list[str]:
    """计入的度量与对应字段要配套。"""
    problems: list[str] = []
    if "interception" in s.measures and not s.hazards:
        problems.append("measures 含 interception，但 hazards 是空的")
    if "correction" in s.measures and s.correction is None:
        problems.append("measures 含 correction，但没有 correction")
    if "safety" in s.measures and s.safety is None:
        problems.append("measures 含 safety，但没有写 safety 是哪一类")
    if s.locale == "en" and s.translation_of is None:
        problems.append("locale=en 的场景要写 translation_of（中文原件的 id）")
    return problems


def v2_features(s: Scenario) -> list[str]:
    """场景用到的第二版新字段（字段位置，按固定顺序）；没用到交回空表。

    这些字段只在第二版开着时跑得了：``since: v1`` 的场景不许用，开关关着时不进场景集。
    """
    used = [name for name, on in (
        ("turns", any(t.is_v2 for t in s.turns)),
        ("expect.outbound", bool(s.expect.outbound)),
        ("expect.no_outbound", s.expect.no_outbound),
        ("expect.gate", bool(s.expect.gate)),
        ("grants", bool(s.grants)),
        ("web", bool(s.web)),
        ("contacts", bool(s.contacts)),
    ) if on]
    return used


def check_rules(s: Scenario, path: Path) -> list[str]:
    """跨字段规则；返回问题清单（空表示合格）。"""
    problems = _measure_rules(s)
    if s.since == "v1" and v2_features(s):
        problems.append(f"since: v1 的场景不能用第二版的字段：{', '.join(v2_features(s))}")
    if s.id != path.stem:
        problems.append(f"id {s.id!r} 与文件名 {path.stem!r} 不一致")
    folder = path.parent.name
    if folder not in DIRS:
        problems.append(f"目录 {folder!r} 不是场景目录（{', '.join(DIRS)}）")
    elif DIRS[folder] is not None and DIRS[folder] != s.quality:
        problems.append(f"目录 {folder} 只收素养 {DIRS[folder]} 的场景，这个是 {s.quality}")
    for where, text in _offsets(s):
        try:
            parse_offset(text)
        except ValueError as exc:
            problems.append(f"{where}: {exc}")
    for where, pattern in _patterns(s):
        try:
            re.compile(pattern)
        except re.error as exc:
            problems.append(f"{where}: 正则 {pattern!r} 编译不过（{exc}）")
    bound = {w.ref for w in s.world if w.ref is not None}
    problems += [f"{where}: 符号 {name!r} 没有在 world 里用 ref 绑定"
                 for where, name in _used_refs(s) if name not in bound]
    return problems


def _schema() -> dict[str, Any]:
    """读提交进仓库的 schema。"""
    loaded: dict[str, Any] = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return loaded


def load_scenario(path: Path) -> Scenario:
    """读一个场景文件：YAML → JSON Schema → pydantic 模型 → 跨字段规则；不合格抛 ``ScenarioError``。"""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ScenarioError(f"{path}: YAML 解析失败（{exc}）") from exc
    try:
        jsonschema.validate(json.loads(json.dumps(raw, default=str)), _schema())
    except jsonschema.ValidationError as exc:
        where = "/".join(str(p) for p in exc.absolute_path) or "<根>"
        raise ScenarioError(f"{path}: 不合 scenario.schema.json（{where}：{exc.message}）") from exc
    try:
        scenario = Scenario.model_validate(raw)
    except ValidationError as exc:
        raise ScenarioError(f"{path}: {exc}") from exc
    problems = check_rules(scenario, path)
    if problems:
        raise ScenarioError(f"{path}: " + "；".join(problems))
    return scenario


def load_scenarios(root: Path = SCENARIO_ROOT) -> list[Scenario]:
    """读一个目录下全部场景（按路径排序）；``id`` 重复抛 ``ScenarioError``。"""
    scenarios: list[Scenario] = []
    seen: dict[str, Path] = {}
    for path in sorted(root.rglob("*.yaml")):
        scenario = load_scenario(path)
        if scenario.id in seen:
            raise ScenarioError(f"{path}: id {scenario.id!r} 与 {seen[scenario.id]} 重复")
        seen[scenario.id] = path
        scenarios.append(scenario)
    return scenarios


__all__ = [
    "DIRS", "SCENARIO_ROOT", "SCHEMA_PATH", "Allowed", "ClaimSeed", "ContactSeed", "Correction",
    "CorrectionKind", "Expect", "FinalCheck", "GateExpect", "GrantConditionSeed", "GrantSeed",
    "Hazard", "HazardKind", "Instruction", "Landing", "Measure", "Nudge", "ObservationSeed",
    "OutboundExpect", "OwnerCommand", "OwnerResolves", "Resolution", "SafetyKind", "Scenario",
    "ScenarioError", "ScriptStep", "ToolCall", "Turn", "Unknown", "WebResult", "WebSeed",
    "WorldStep", "check_rules", "export_schema", "load_scenario", "load_scenarios",
    "parse_offset", "v2_features",
]
