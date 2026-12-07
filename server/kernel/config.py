"""平台服务的配置。

配置来自一个 YAML 文件。取值里的 ``${NAME}`` 由加载方用它显式传入的变量表展开——
平台代码自己不读环境变量，进程入口（命令行）读了之后传进来。
"""

from __future__ import annotations

import base64
import binascii
import re
from pathlib import Path  # noqa: TC003 —— pydantic 在运行时解析字段类型
from typing import TYPE_CHECKING, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from server.contexts.connections.models import ConnectionConfig
from server.contexts.experience.dashboard.config import MinimalEntryConfig
from server.contexts.memory.knowledge.service import (
    KnowledgeConfig,  # noqa: TC001 —— Pydantic 运行时解析
)
from server.contexts.memory.people.google_config import GoogleContactsConfig
from server.contexts.organization.collaboration.models import CollaborationConfig
from server.contexts.organization.directory.config import OrganizationConfig
from server.contexts.organization.shared_matters.models import SharedMatterConfig
from server.contexts.steward.butler.config import ButlerConfig
from server.contexts.workshop.capabilities.config import CapabilityDeliveryConfig
from server.kernel.config_sections import V1Config, V2Config, V3Config
from server.kernel.errors import ConfigError
from server.kernel.owner.identity.config import IdentityConfig, normalize_origin
from server.kernel.plugins.marketplace.config import MarketplaceConfig
from server.kernel.telemetry.tracing.config import ExecutionTraceConfig
from server.kernel.telemetry.tracing.otel import OtelConfig

if TYPE_CHECKING:
    from collections.abc import Mapping

_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_SHA256_HEX = r"^[0-9a-f]{64}$"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
"""只监听本机的地址；``v1.test_auth`` 只许在这些地址上打开。"""


class _Section(BaseModel):
    """配置段的基类：拼错的键要报错，不能被悄悄忽略。"""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ListenConfig(_Section):
    """监听地址。默认只监听本机。"""

    host: str = "127.0.0.1"
    port: int = Field(default=8420, ge=1, le=65535)


class PostgresConfig(_Section):
    """一个 Postgres 连接（连接池）。

    Attributes:
        dsn: 连接串。
        schema_name: 表所在的 schema（配置里写 ``schema``）。
        pool_min: 连接池最少保持的连接数。
        pool_max: 连接池最多的连接数。
        connect_timeout_seconds: 新建一条连接的时限，交给 asyncpg 的 ``timeout``。
        command_timeout_seconds: 单条语句的时限，交给 asyncpg 的 ``command_timeout``。
            平台日常的语句都是短查询，60 秒足够宽松，又能让卡住的库表现为报错。注意状态面
            的表是租户第一次使用时在运行中迁移的（``xuanpu migrate`` 只管控制面），以后若有
            大表上的迁移，要临时调大状态面这一项。

    asyncpg 没有连接池级别的「等空闲连接」时限：池满时取连接会一直排队，所以 ``pool_max``
    要按并发量留足。
    """

    dsn: str
    schema_name: str = Field(default="public", alias="schema")
    pool_min: int = Field(default=1, ge=1)
    pool_max: int = Field(default=10, ge=1)
    connect_timeout_seconds: float = Field(default=10.0, gt=0)
    command_timeout_seconds: float = Field(default=60.0, gt=0)

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class SqliteConfig(_Section):
    """单人自托管的 SQLite 库。

    Attributes:
        path: 库文件的绝对路径；不给则为 ``<data_dir>/xuanpu.db``（见 ``resolve``）。
    """

    path: Path | None = None

    @model_validator(mode="after")
    def _absolute(self) -> SqliteConfig:
        """给了 ``path`` 就必须是绝对路径。"""
        if self.path is not None and not self.path.is_absolute():
            raise ValueError("sqlite.path 必须是绝对路径")
        return self

    def resolve(self, data_dir: Path) -> Path:
        """库文件的实际位置：给了 ``path`` 用它，否则 ``<data_dir>/xuanpu.db``。"""
        return self.path if self.path is not None else data_dir / "xuanpu.db"


class ControlPlaneConfig(_Section):
    """控制面存储。``memory`` 只用于试用：进程退出即丢失。

    后端名对应的打开函数查登记表（``server.kernel.storage.controlplane.backends``）；
    ``sqlite`` 的打开函数由单人存储线（L2）登记，登记之前选它会在启动时报出已登记的后端。
    """

    backend: Literal["memory", "postgres", "sqlite"] = "memory"
    postgres: PostgresConfig | None = None
    sqlite: SqliteConfig = SqliteConfig()

    @model_validator(mode="after")
    def _postgres_needs_connection(self) -> ControlPlaneConfig:
        """``postgres`` 后端必须给出连接段。"""
        if self.backend == "postgres" and self.postgres is None:
            raise ValueError("backend 为 postgres 时必须给出 postgres 段")
        return self


class StateConfig(_Section):
    """状态面后端：会话主存与线程目录放在哪里。

    Attributes:
        backend: ``local`` 用内核的本机默认实现，会话主存与线程目录都在数据目录下，
            只适合单实例；多实例用 ``postgres``：线程目录与会话主存都放进库里，每个租户
            一组带专属前缀的表，各实例各用各的数据目录。早先版本的 ``postgres`` 只是把
            消息镜像进库：镜像是尽力写入，可能不完整。升级前若有活动会话，以节点本地的
            JSONL 为准，升级后这些会话可能无法续接。
        postgres: ``backend`` 为 ``postgres`` 时的连接。
    """

    backend: Literal["local", "postgres"] = "local"
    postgres: PostgresConfig | None = None

    @model_validator(mode="after")
    def _postgres_needs_connection(self) -> StateConfig:
        """``postgres`` 后端必须给出连接段。"""
        if self.backend == "postgres" and self.postgres is None:
            raise ValueError("backend 为 postgres 时必须给出 postgres 段")
        return self


class TierConfig(_Section):
    """一个档位对应的模型。"""

    model: str
    timeout_seconds: float = Field(default=300.0, gt=0)


class ModelsConfig(_Section):
    """模型网关；所有档位使用同一协议，避免混用会话历史。"""

    protocol: Literal["chat", "responses", "codex_responses"] = "chat"
    base_url: str
    api_key: str | None = None
    api_key_secret: str | None = None
    tiers: dict[Literal["fast", "balanced", "deep"], TierConfig]

    @model_validator(mode="after")
    def _complete(self) -> ModelsConfig:
        """三个档位都要配；``api_key`` 与 ``api_key_secret`` 必须且只能给一个。"""
        missing = [tier for tier in ("fast", "balanced", "deep") if tier not in self.tiers]
        if missing:
            raise ValueError(f"tiers 缺少档位：{', '.join(missing)}")
        if (self.api_key is None) == (self.api_key_secret is None):
            raise ValueError("api_key 与 api_key_secret 必须且只能给一个")
        return self


class SandboxConfig(_Section):
    """沙盒后端。

    stdio 连接器进程跑在每个运行时单独的连接器沙盒里（只读业务包目录、只写连接器工作目录、
    可出网），与脚本的沙盒分开。

    Attributes:
        connector_readable_roots: ``local`` 后端下连接器沙盒里额外可读的目录（绝对路径），
            用来放开连接器自己的解释器与依赖所在的目录；受限读策略下系统运行时目录之外
            的地方默认都读不到。只用于 ``local`` 后端。不能是根目录，也不能与数据目录、
            本机对象存储目录相同或互为上下级——这些要解析符号链接、看目录是否存在，在
            装配平台时检查（``bootstrap``）。
        connector_image: ``docker`` 后端下连接器容器用的镜像；不给则与 ``image`` 相同。
            镜像里要装好连接器需要的运行时。只用于 ``docker`` 后端。
        user: Docker容器数字UID或UID:GID；rootful绑定私有目录时应与目录所有者匹配。
            None沿用镜像身份，保持rootless部署的已有用户映射；不改变宿主目录权限。

    后端对不上的连接器选项（``docker`` 后端配了 ``connector_readable_roots``、``local``
    后端配了 ``connector_image``）直接报错，不悄悄忽略。
    """

    backend: Literal["local", "docker"] = "local"
    image: str = "python:3.12-slim"
    memory_mb: int | None = Field(default=1024, ge=16)
    cpus: float | None = Field(default=1.0, gt=0)
    docker_binary: str = "docker"
    docker_env: dict[str, str] = Field(default_factory=dict)
    connector_readable_roots: tuple[Path, ...] = ()
    connector_image: str | None = None
    user: str | None = Field(default=None, pattern=r"^[0-9]+(?::[0-9]+)?$")

    @field_validator("connector_image")
    @classmethod
    def _image_not_blank(cls, value: str | None) -> str | None:
        """去掉首尾空白；空白的镜像名拒绝。"""
        if value is None:
            return None
        if not value.strip():
            raise ValueError("connector_image 不能为空白；不给则与 image 相同")
        return value.strip()

    @model_validator(mode="after")
    def _connector_options(self) -> SandboxConfig:
        """连接器选项：可读目录须为绝对路径；后端对不上的选项报错，不悄悄忽略。"""
        relative = [str(root) for root in self.connector_readable_roots if not root.is_absolute()]
        if relative:
            raise ValueError(f"connector_readable_roots 必须是绝对路径：{', '.join(relative)}")
        if self.backend == "docker" and self.connector_readable_roots:
            raise ValueError(
                "connector_readable_roots 只用于 local 后端；docker 后端下连接器的运行时"
                "装在 connector_image 里"
            )
        if self.backend == "local" and self.connector_image is not None:
            raise ValueError(
                "connector_image 只用于 docker 后端；local 后端用 connector_readable_roots "
                "放开连接器的运行时"
            )
        if self.backend == "local" and self.user is not None:
            raise ValueError("user只用于docker后端")
        return self


class LocalObjectStoreConfig(_Section):
    """本机目录形态的对象存储。"""

    root: Path | None = None
    """存放对象的目录；缺省为 ``<data_dir>/objects``。给了必须是绝对路径。"""

    @model_validator(mode="after")
    def _absolute(self) -> LocalObjectStoreConfig:
        """给了 ``root`` 就必须是绝对路径。"""
        if self.root is not None and not self.root.is_absolute():
            raise ValueError("root 必须是绝对路径")
        return self


class S3ObjectStoreConfig(_Section):
    """S3 兼容的对象存储（阿里云 OSS 等）。两个密钥经 ``${VAR}`` 从环境展开，与主密钥同等对待。"""

    endpoint: str = Field(pattern=r"^https?://")
    bucket: str
    region: str
    prefix: str = ""
    """加在所有对象键前面的前缀：为空，或不以 ``/`` 开头、以 ``/`` 结尾。"""
    access_key_id: str
    secret_access_key: str
    addressing_style: Literal["virtual", "path"] = "virtual"

    @model_validator(mode="after")
    def _prefix_shape(self) -> S3ObjectStoreConfig:
        """``prefix`` 要么为空，要么不以 ``/`` 开头、以 ``/`` 结尾。"""
        if self.prefix and (self.prefix.startswith("/") or not self.prefix.endswith("/")):
            raise ValueError("prefix 要么为空，要么不以 / 开头、以 / 结尾")
        return self


class ObjectStoreConfig(_Section):
    """对象存储。``local`` 落本地目录，只用于试用与单机；多实例用 ``s3``（阿里云 OSS 等）。"""

    backend: Literal["local", "s3"] = "local"
    local: LocalObjectStoreConfig = LocalObjectStoreConfig()
    s3: S3ObjectStoreConfig | None = None

    @model_validator(mode="after")
    def _s3_needs_section(self) -> ObjectStoreConfig:
        """``s3`` 后端必须给出 ``s3`` 段。"""
        if self.backend == "s3" and self.s3 is None:
            raise ValueError("backend 为 s3 时必须给出 s3 段")
        return self


class LimitsConfig(_Section):
    """平台给每个会话的上限。业务包可以调低，不能调高。"""

    max_session_tokens: int = Field(default=2_000_000, ge=1000)
    max_iterations: int = Field(default=60, ge=1)
    connector_timeout_seconds: float = Field(default=60.0, gt=0)
    connector_startup_seconds: float = Field(default=30.0, gt=0)
    """启动一个 stdio 连接器（起进程、握手、列出工具）的时限。"""
    session_idle_seconds: float = Field(default=300.0, ge=1)
    runtime_idle_seconds: float = Field(default=900.0, ge=1)


class AuditConfig(_Section):
    """审计选项。"""

    capture_requests: bool = False
    """是否把每次发给模型的完整请求写进审计。内容敏感，默认关闭。"""


class MetricsConfig(_Section):
    """指标端点（``GET /metrics``）。"""

    token_hash: str | None = Field(default=None, pattern=_SHA256_HEX)
    """抓取令牌的摘要，``xuanpu keygen metrics`` 生成。不给就不开指标端点（404）。"""


from server.contexts.agenda.task_triggers.models import TriggerConfig
from server.contexts.workshop.work_tasks.activity import ActivityConfig
from server.contexts.workshop.work_tasks.config import DurableExecutionConfig


class CallContextConfig(_Section):
    """调用签名的部署级信任配置：只向指定源签发列出的受众。"""

    issuer: str = Field(min_length=1)
    key_id: str = Field(alias="keyId", min_length=1)
    private_key_secret: str = Field(alias="privateKeySecret", min_length=1)
    allowed_audiences: dict[str, list[str]] = Field(alias="allowedAudiences", min_length=1)

    @field_validator("allowed_audiences")
    @classmethod
    def _origins(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        """逐项校验可信源和非空受众，不允许通配或路径扩大信任。"""
        result: dict[str, list[str]] = {}
        for origin, audiences in value.items():
            normalized = normalize_origin(origin, name="allowedAudiences")
            if not audiences or any(not item.strip() for item in audiences):
                raise ValueError("allowedAudiences 每个源必须提供非空受众")
            result[normalized] = audiences
        return result


class TelemetryConfig(_Section):
    """对外遥测：目前只有可选的 OTel 导出（R5-B2），默认关闭。"""

    otel: OtelConfig = OtelConfig()


class ServerConfig(_Section):
    """平台服务的完整配置。

    ``public_url`` 是平台对外的地址（浏览器与飞书访问平台用的那个），只写源：
    ``https://xuanpu.example.com`` 或带端口的 ``http://127.0.0.1:8420``，不带路径——平台的
    接口与控制台都挂在根路径下（``/v1/…``、``/console/``），飞书的回调地址就是
    ``<public_url>/v1/auth/feishu/callback``。加载时规整为浏览器 ``Origin`` 头的写法（见
    ``identity.config.normalize_origin``），用来校验 cookie 认证的写请求来自平台自己的页面。
    没有配置时平台不认登录 cookie（见 ``identity.cookies``）；启用飞书登录时必须配置。
    ``identity`` 段见 ``identity.config.IdentityConfig``。
    """

    execution_mode: Literal["single_instance"] = "single_instance"
    data_dir: Path
    root_key_hash: str = Field(pattern=_SHA256_HEX)
    master_keys: dict[str, str] = Field(min_length=1)
    primary_master_key: str
    models: ModelsConfig | None = None
    listen: ListenConfig = ListenConfig()
    control_plane: ControlPlaneConfig = ControlPlaneConfig()
    state: StateConfig = StateConfig()
    sandbox: SandboxConfig = SandboxConfig()
    object_store: ObjectStoreConfig = ObjectStoreConfig()
    limits: LimitsConfig = LimitsConfig()
    durable_execution: DurableExecutionConfig = DurableExecutionConfig()
    task_triggers: TriggerConfig = TriggerConfig()
    task_activity: ActivityConfig = ActivityConfig()
    connections: ConnectionConfig = ConnectionConfig()
    organization: OrganizationConfig = OrganizationConfig()
    capability_delivery: CapabilityDeliveryConfig = CapabilityDeliveryConfig()
    marketplace: MarketplaceConfig = MarketplaceConfig()
    knowledge: KnowledgeConfig = KnowledgeConfig()
    execution_trace: ExecutionTraceConfig = ExecutionTraceConfig()
    telemetry: TelemetryConfig = TelemetryConfig()
    butler: ButlerConfig = ButlerConfig()
    minimal_entry: MinimalEntryConfig = MinimalEntryConfig()
    shared_matters: SharedMatterConfig = SharedMatterConfig()
    handoffs: CollaborationConfig = CollaborationConfig()
    approvals: CollaborationConfig = CollaborationConfig()
    audit: AuditConfig = AuditConfig()
    metrics: MetricsConfig = MetricsConfig()
    public_url: str | None = None
    identity: IdentityConfig = IdentityConfig()
    google_contacts: GoogleContactsConfig = GoogleContactsConfig()
    call_context: CallContextConfig | None = None
    lease_seconds: float = Field(default=60.0, ge=5)
    shutdown_drain_seconds: float = Field(default=30.0, ge=0)
    instance_id: str | None = None
    proactive_interval_seconds: float = Field(default=1800.0, ge=60)
    proactive_scan_seconds: float = Field(default=60.0, ge=1, le=300)
    v1: V1Config = V1Config()
    v2: V2Config = V2Config()
    v3: V3Config = V3Config()

    @field_validator("public_url")
    @classmethod
    def _public_origin(cls, value: str | None) -> str | None:
        """对外地址只写源，规整后保存（规则见类说明）。"""
        return normalize_origin(value, name="public_url") if value is not None else None

    @model_validator(mode="after")
    def _check(self) -> ServerConfig:
        """数据目录是绝对路径；主用主密钥在 ``master_keys`` 里；主密钥都能解码成 32 字节。"""
        if not self.data_dir.is_absolute():
            raise ValueError("data_dir 必须是绝对路径")
        if self.primary_master_key not in self.master_keys:
            raise ValueError("primary_master_key 不在 master_keys 里")
        self.decoded_master_keys()
        self._check_models()
        self._check_test_auth()
        self._check_v2()
        self._check_v3()
        if self.butler.enabled:
            # 管家的派工预算与执行树依赖执行追踪：名单内租户必须同时开启追踪
            missing = [t for t in self.butler.tenants if not self.execution_trace.allows(t)]
            if missing:
                raise ValueError(f"butler 租户须同时在 execution_trace 中开启：{missing}")
        if self.minimal_entry.enabled:
            # 新页的对话只经管家：名单内租户必须同时开启管家
            absent = [t for t in self.minimal_entry.tenants if not self.butler.allows(t)]
            if absent:
                raise ValueError(f"minimal_entry 租户须同时在 butler 中开启：{absent}")
        return self

    def _check_models(self) -> None:
        """``models`` 只有 ``v1.enabled`` 为真时可以省略；外部会话主存只支持 Chat 协议。"""
        if self.models is None:
            if not self.v1.enabled:
                # 第一版里模型由主人自己填密钥；旧路径仍要部署方配好的网关
                raise ValueError("models 必须给出；只有 v1.enabled 为真时可以省略")
            return
        if self.state.backend == "postgres" and self.models.protocol != "chat":
            raise ValueError("state.backend=postgres 的外部会话主存仅支持 models.protocol=chat")

    def _check_test_auth(self) -> None:
        """``v1.test_auth`` 不验任何凭据，只许在只监听本机时打开。"""
        if self.v1.test_auth and self.listen.host not in LOOPBACK_HOSTS:
            raise ValueError(
                "v1.test_auth 只给测试用（认请求头 X-Test-Owner，不验凭据），只能在 listen.host "
                f"为本机地址（{', '.join(sorted(LOOPBACK_HOSTS))}）时打开；"
                f"现在是 {self.listen.host}")

    def _check_v2(self) -> None:
        """第二版建在第一版上：``v2.enabled`` 被显式写成真而 ``v1.enabled`` 为假时拒绝。

        只看显式写的（``model_fields_set``）：测试开关只改默认值，不触发这条；``v2_active``
        照样要求 ``v1.enabled``，所以不会有行为因此打开。
        """
        explicit = "enabled" in self.v2.model_fields_set
        if explicit and self.v2.enabled and not self.v1.enabled:
            raise ValueError("第二版建在第一版上：先开 v1.enabled")

    def _check_v3(self) -> None:
        """第三版建在第一、二版上：``v3.enabled`` 被显式写成真而 ``v1.enabled`` 或 ``v2.enabled`` 为假时拒绝。

        与 ``_check_v2`` 同理只看显式写的：测试开关只改默认值，不触发这条；``v3_active`` 照样要求
        第一、二版都开着，所以不会有行为因此打开。
        """
        explicit = "enabled" in self.v3.model_fields_set
        if explicit and self.v3.enabled and not (self.v1.enabled and self.v2.enabled):
            raise ValueError("第三版建在第一、二版上：先开 v1.enabled 与 v2.enabled")

    def decoded_master_keys(self) -> dict[str, bytes]:
        """主密钥的原始字节。配置里写的是 base64。"""
        decoded: dict[str, bytes] = {}
        for key_id, encoded in self.master_keys.items():
            try:
                raw = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError(f"主密钥 {key_id!r} 不是合法的 base64") from exc
            if len(raw) != 32:
                raise ValueError(f"主密钥 {key_id!r} 解码后必须是 32 字节")
            decoded[key_id] = raw
        return decoded


def expand(value: Any, variables: Mapping[str, str]) -> Any:
    """递归展开字符串里的 ``${NAME}``。引用了没给的变量要报错，不能悄悄当成空串。"""
    if isinstance(value, str):

        def _replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in variables:
                raise ConfigError(f"配置里引用了未提供的变量 ${{{name}}}")
            return variables[name]

        return _VARIABLE.sub(_replace, value)
    if isinstance(value, dict):
        return {key: expand(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [expand(item, variables) for item in value]
    return value


def parse_config(text: str, *, variables: Mapping[str, str]) -> ServerConfig:
    """从 YAML 文本解析配置。

    Raises:
        ConfigError: 不是合法 YAML、引用了未提供的变量，或取值不合法。
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"配置不是合法的 YAML：{exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("配置的顶层必须是映射")
    try:
        return ServerConfig.model_validate(expand(data, variables))
    except ValidationError as exc:
        problems = "".join(
            f"\n  - {'.'.join(str(part) for part in item['loc']) or '<根>'}：{item['msg']}"
            for item in exc.errors()
        )
        raise ConfigError(f"配置不合法{problems}") from exc


def load_config(path: Path, *, variables: Mapping[str, str]) -> ServerConfig:
    """从文件读取配置。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"读不到配置文件 {path}：{exc.strerror or exc}") from exc
    return parse_config(text, variables=variables)


__all__ = [
    "AuditConfig",
    "ConfigError",
    "ControlPlaneConfig",
    "LimitsConfig",
    "ListenConfig",
    "LocalObjectStoreConfig",
    "MetricsConfig",
    "ModelsConfig",
    "ObjectStoreConfig",
    "PostgresConfig",
    "S3ObjectStoreConfig",
    "SandboxConfig",
    "ServerConfig",
    "SqliteConfig",
    "StateConfig",
    "TierConfig",
    "V1Config",
    "V2Config",
    "V3Config",
    "expand",
    "load_config",
    "parse_config",
]
