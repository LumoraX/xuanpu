"""HTTP 接入层。

接入层只做三件事：认证、把请求翻译成对 ``Platform`` 的调用、把结果与异常翻译成响应。
业务规则（权限、租户隔离、配额）都在平台里，不在这里。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_PLAIN_0_0_4

from server import __version__
from server.api import schemas
from server.api.artifacts import artifacts_router
from server.api.assistant import assistant_router
from server.api.assistant_actions import assistant_actions_router
from server.api.audit_usage import audit_usage_router
from server.api.auth import Caller, bearer
from server.api.butler import butler_router
from server.api.butler_deliveries import butler_deliveries_router
from server.api.capabilities import capabilities_router
from server.api.collaboration_notifications import collaboration_notifications_router
from server.api.connections import connections_router
from server.api.console import register_console_routes
from server.api.dashboard import dashboard_router
from server.api.dispatches import dispatches_router
from server.api.file_bridge import file_bridge_router
from server.api.forge import forge_router
from server.api.groups import groups_router
from server.api.handoffs import handoffs_router
from server.api.history import history_router
from server.api.identity import identity_router
from server.api.instance import InstanceMiddleware
from server.api.integration_actions import integration_actions_router
from server.api.knowledge import knowledge_router
from server.api.localization import request_locale
from server.api.marketplace import marketplace_router
from server.api.organization import organization_router
from server.api.organizational_approvals import organizational_approvals_router
from server.api.outcomes import outcomes_router
from server.api.people import people_router
from server.api.plugins import plugins_router
from server.api.proactive import proactive_router
from server.api.reminders import reminders_router
from server.api.shared_contexts import shared_contexts_router
from server.api.shared_matters import shared_matters_router
from server.api.shared_notifications import shared_notifications_router
from server.api.sse import frame, stream_turn
from server.api.task_definitions import task_definitions_router
from server.api.traces import traces_router
from server.api.transcripts import transcripts_router
from server.api.v2 import mount as mount_v2
from server.api.wecom import wecom_router
from server.api.work_tasks import work_tasks_router
from server.api.workspace import workspace_router
from server.api.workspace_discovery import discovery_router
from server.composition import Composer, platform_port_impls
from server.contexts.steward.assistant.workspace import prepare_business_message
from server.kernel.audit import SENSITIVE_KINDS
from server.kernel.config_sections import V1Config
from server.kernel.errors import (
    ApprovalConflictError,
    AuthenticationError,
    InvalidRequestError,
    LoginSessionInvalidError,
    NotFoundError,
    PackageInvalidError,
    PlatformError,
    SessionBusyError,
)
from server.kernel.gate.content_access import can_read_content
from server.kernel.gate.receipt_watch import ReplayedTurn
from server.kernel.owner.identity.cookies import clear_login_cookie
from server.kernel.owner.tenancy import is_owner_id
from server.kernel.runtime.cancellation import CancellationRequest

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from server.kernel.runtime.sessions import Turn
    from server.kernel.storage.controlplane.models import SessionRecord
    from server.platform import Platform

logger = logging.getLogger(__name__)

MAX_ARCHIVE_BYTES = 64 * 1024 * 1024


def _error(status: int, code: str, message: str, **extra: Any) -> JSONResponse:
    """统一的错误响应。"""
    return JSONResponse(
        status_code=status, content={"error": {"code": code, "message": message, **extra}}
    )


def _turn_response(turn: Turn, platform: Platform, who: Caller) -> StreamingResponse:
    """一轮对话的事件流响应。"""
    async def check_sources() -> object:
        """实际外发各帧前复查本人来源；机器普通会话不带共享上下文。"""
        return await platform.shared_contexts.check_runtime(who, turn.session_id) if who.user_id else None
    return StreamingResponse(
        stream_turn(turn, check_sources=check_sources),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "X-Submission-Id": turn.submission_id,
        },
    )


def _install_error_handlers(app: FastAPI) -> None:
    """把平台异常翻译成响应。"""

    @app.exception_handler(PlatformError)
    async def _platform_error(request: Request, exc: PlatformError) -> JSONResponse:
        extra: dict[str, Any] = {}
        if isinstance(exc, PackageInvalidError):
            extra["problems"] = list(exc.problems)
        if isinstance(exc, SessionBusyError):
            extra["owner"] = exc.owner
        if isinstance(exc, ApprovalConflictError):
            extra.update(operation_id=exc.operation_id, state=exc.state,
                         submission_id=exc.submission_id)
        if exc.status >= 500:
            logger.error("请求失败：%s（%s）", exc.message, exc.code)
        response = _error(exc.status, exc.code, exc.message, **extra)
        if isinstance(exc, LoginSessionInvalidError):
            # 登录会话已失效（过期、员工或租户停用）：让浏览器丢掉这个 cookie
            platform: Platform = request.app.state.platform
            clear_login_cookie(response, secure=platform.identity.settings.cookie_secure)
        return response

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        problems = [
            f"{'.'.join(str(part) for part in item['loc'])}：{item['msg']}" for item in exc.errors()
        ]
        return _error(400, "invalid_request", "请求参数不合法", problems=problems)

    @app.exception_handler(ValueError)
    async def _value_error(_: Request, exc: ValueError) -> JSONResponse:
        return _error(400, "invalid_request", str(exc))

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
        # 未预料的异常：细节只进日志，不回给调用方
        logger.exception("未处理的异常", exc_info=exc)
        return _error(500, "internal_error", "服务内部错误")


def _provide_platform_ports(composer: Composer, platform: Platform) -> None:
    """把打开的平台里的存储作为平台端口交给第一版的组合根。

    组合模块已经交出的（测试里接的假实现）不再交：平台不盖掉别人的实现，也不报错。
    """
    for port_type, impl in platform_port_impls(platform).items():
        if port_type not in composer.ports():
            composer.provide_platform(port_type, impl)


def create_app(  # noqa: PLR0915, C901 —— 路由登记的平铺清单
    platform: Platform, *, console_dir: Path | None = None, composer: Composer | None = None
) -> FastAPI:
    """用一个装配好的平台创建 HTTP 应用。

    Args:
        platform: 装配好的平台。
        console_dir: 前端静态页面的目录；给了就挂在根路径（``/``、``/workspace/*``、``/admin/*``、``/assets/*``），
            第一版开着时 ``/`` 与主壳页面改由 ``v1/index.html`` 承接。
        composer: 第一版的组合根（``compose_all`` 的结果）；不给就是开关关着，``/v2`` 一律 404。
    """
    # 没给组合根就是开关关着：显式写 enabled=False，不随 V1Config 的默认值变
    v1 = composer if composer is not None else Composer(V1Config(enabled=False))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await platform.start()
        try:
            if v1.enabled:
                _provide_platform_ports(v1, platform)
            # 第一版：打开资源 → 补接线 → on_ready → 工作者；开关关着时什么都不做
            async with v1.run():
                yield
        finally:
            await platform.close()

    # 自动生成的接口描述与交互式文档页面都不开放：它们不需要凭据，接口参考以 http-api.md 为准
    app = FastAPI(
        title="xuanpu",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.platform = platform
    app.state.v1_enabled = v1.enabled  # 旧入口据此对主人隐藏（legacy_entry）
    _install_error_handlers(app)

    app.add_middleware(InstanceMiddleware, platform=platform)
    app.include_router(identity_router(platform))
    app.include_router(connections_router(platform))
    app.include_router(organization_router(platform))
    app.include_router(capabilities_router(platform))
    app.include_router(marketplace_router(platform))
    app.include_router(knowledge_router(platform))
    app.include_router(outcomes_router(platform))
    app.include_router(shared_matters_router(platform))
    app.include_router(handoffs_router(platform))
    app.include_router(organizational_approvals_router(platform))
    app.include_router(collaboration_notifications_router(platform))
    app.include_router(shared_contexts_router(platform))
    app.include_router(shared_notifications_router(platform))
    app.include_router(wecom_router(platform))
    app.include_router(audit_usage_router(platform))
    app.include_router(history_router(platform))
    app.include_router(assistant_router(platform))
    app.include_router(butler_router(platform))
    app.include_router(butler_deliveries_router(platform))
    app.include_router(groups_router(platform))
    app.include_router(dispatches_router(platform))
    app.include_router(assistant_actions_router(platform))
    app.include_router(reminders_router(platform))
    app.include_router(workspace_router(platform))
    app.include_router(discovery_router(platform))
    app.include_router(people_router(platform))
    app.include_router(traces_router(platform))
    app.include_router(transcripts_router(platform))
    app.include_router(artifacts_router(platform))
    app.include_router(forge_router(platform))
    app.include_router(plugins_router(platform))
    app.include_router(dashboard_router(platform))
    app.include_router(file_bridge_router(platform))
    app.include_router(work_tasks_router(platform))
    app.include_router(task_definitions_router(platform))
    app.include_router(proactive_router(platform))
    app.include_router(integration_actions_router(platform))

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        """存活探测。不需要凭据，也不透露租户信息。"""
        return {"status": "ok", "version": __version__, "instance": platform.instance_id}

    @app.get("/metrics")
    async def metrics(authorization: Annotated[str | None, Header()] = None) -> Response:
        """Prometheus 抓取。凭据是单独的抓取令牌，不是根凭据或 API key；没配抓取令牌就不开。

        内容类型用文本格式 0.0.4：Prometheus 2.x、3.x 与常见的抓取代理都认。
        """
        if not platform.metrics_enabled:
            raise NotFoundError("指标端点没有开启（没有配置 metrics.token_hash）")
        if not platform.verify_metrics_token(bearer(authorization)):
            raise AuthenticationError("凭据无效")
        return Response(platform.metrics.render(), media_type=CONTENT_TYPE_PLAIN_0_0_4)

    # --- 平台管理 ---

    @app.post("/v1/admin/tenants", status_code=201)
    async def create_tenant(body: schemas.CreateTenantBody, who: Caller) -> dict[str, Any]:
        """新建租户。"""
        tenant = await platform.create_tenant(
            who, tenant_id=body.tenant_id, name=body.name, quota=body.quota.limits()
        )
        return schemas.tenant_view(tenant)

    @app.get("/v1/admin/tenants")
    async def list_tenants(who: Caller) -> dict[str, Any]:
        """列出租户。"""
        who.require_platform_admin()
        tenants = await platform.store.list_tenants()
        # 主人的影子租户不归运营方管，不列出来
        return {"tenants": [schemas.tenant_view(tenant) for tenant in tenants
                            if not is_owner_id(tenant.tenant_id)]}

    @app.put("/v1/admin/tenants/{tenant_id}/status")
    async def set_tenant_status(
        tenant_id: str, body: schemas.TenantStatusBody, who: Caller
    ) -> dict[str, Any]:
        """启用或停用租户。"""
        return schemas.tenant_view(await platform.set_tenant_status(who, tenant_id, body.status))

    @app.put("/v1/admin/tenants/{tenant_id}/quota")
    async def set_tenant_quota(
        tenant_id: str, body: schemas.QuotaBody, who: Caller
    ) -> dict[str, Any]:
        """整体替换租户的配额：请求体里没给的项恢复为不限。"""
        return schemas.tenant_view(await platform.set_tenant_quota(who, tenant_id, body.limits()))

    @app.post("/v1/admin/tenants/{tenant_id}/keys", status_code=201)
    async def issue_tenant_key(
        tenant_id: str, body: schemas.IssueKeyBody, who: Caller
    ) -> dict[str, Any]:
        """给某个租户签发 API key。完整的 key 只在这次响应里出现。"""
        who.require_platform_admin()
        issued = await platform.issue_key(
            who,
            tenant_id=tenant_id,
            name=body.name,
            role=body.role,
            act_as_users=body.act_as_users,
        )
        return {"key": issued.key, **schemas.key_view(issued.record)}

    # --- 凭据 ---

    @app.post("/v1/keys", status_code=201)
    async def issue_key(body: schemas.IssueKeyBody, who: Caller) -> dict[str, Any]:
        """给本租户签发 API key。"""
        issued = await platform.issue_key(
            who, tenant_id=None, name=body.name, role=body.role, act_as_users=body.act_as_users
        )
        return {"key": issued.key, **schemas.key_view(issued.record)}

    @app.get("/v1/keys")
    async def list_keys(who: Caller) -> dict[str, Any]:
        """列出本租户的 API key。"""
        records = await platform.store.list_api_keys(who.require_tenant_admin())
        return {"keys": [schemas.key_view(record) for record in records]}

    @app.delete("/v1/keys/{key_id}")
    async def revoke_key(key_id: str, who: Caller) -> dict[str, Any]:
        """吊销本租户的一把 API key。"""
        if not await platform.revoke_key(who, key_id):
            raise NotFoundError("API key 不存在或已吊销")
        return {"revoked": True}

    # --- 密钥 ---

    @app.put("/v1/secrets/{name}")
    async def put_secret(name: str, body: schemas.SecretBody, who: Caller) -> dict[str, Any]:
        """写入或覆盖一条密钥。"""
        await platform.put_secret(who, name, body.value)
        return {"name": name}

    @app.get("/v1/secrets")
    async def list_secrets(who: Caller) -> dict[str, Any]:
        """列出密钥名。取值写入之后不可再读出。"""
        return {"names": await platform.vault.names(who.require_tenant_admin())}

    @app.get("/v1/secrets/declared")
    async def list_declared_secrets(request: Request, who: Caller) -> dict[str, Any]:
        """列出已配置密钥名与当前租户业务包声明需要的密钥及使用方（供配置页下拉选择）。"""
        tenant_id = who.require_tenant_admin()
        names = await platform.vault.names(tenant_id)
        configured = set(names)
        declared = await platform.packages.declared_secrets(
            tenant_id, locale=request_locale(request)
        )
        items = [
            {**item, "configured": item["name"] in configured}
            for item in declared
        ]
        return {"names": names, "declared": items}

    @app.delete("/v1/secrets/{name}")
    async def delete_secret(name: str, who: Caller) -> dict[str, Any]:
        """删除一条密钥。"""
        if not await platform.delete_secret(who, name):
            raise NotFoundError(f"密钥 {name!r} 不存在")
        return {"deleted": True}

    # --- 业务包 ---

    @app.post("/v1/packages", status_code=201)
    async def publish_package(
        request: Request, who: Caller, activate: Annotated[bool, Query()] = False
    ) -> dict[str, Any]:
        """发布业务包。请求体是归档本身（``application/zip``）。"""
        who.require_tenant_admin()
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_ARCHIVE_BYTES:
                raise InvalidRequestError(f"归档超过 {MAX_ARCHIVE_BYTES} 字节")
            chunks.append(chunk)
        record = await platform.packages.publish(who, b"".join(chunks), activate=activate)
        active = await platform.packages.active_version(record.tenant_id, record.name)
        return schemas.package_view(record, active=active, locale=request_locale(request))

    @app.get("/v1/packages")
    async def list_packages(
        request: Request, who: Caller, name: Annotated[str | None, Query()] = None
    ) -> dict[str, Any]:
        """列出本租户已发布的业务包版本。"""
        tenant_id = who.require_tenant()
        records = await platform.packages.list_versions(tenant_id, name)
        active = {
            item: await platform.packages.active_version(tenant_id, item)
            for item in {record.name for record in records}
        }
        return {
            "packages": [
                schemas.package_view(
                    record, active=active[record.name], locale=request_locale(request)
                )
                for record in records
            ]
        }

    @app.post("/v1/packages/{name}/activate")
    async def activate_package(
        name: str, body: schemas.ActivateBody, who: Caller
    ) -> dict[str, Any]:
        """切换生效版本（前进或回滚）。"""
        await platform.packages.activate(who, name, body.version)
        return {"name": name, "active": body.version}

    @app.post("/v1/packages/{name}/evals")
    async def run_evals(name: str, body: schemas.EvalBody, who: Caller) -> dict[str, Any]:
        """运行业务包的评测用例，返回报告。用例较多时这个请求会比较久。"""
        report = await platform.evals.run(who, name, version=body.version, names=body.names)
        return report.as_dict()

    # --- 会话 ---

    async def named(record: SessionRecord, locale: str) -> str | None:
        """会话所属匠人按请求语言取显示名；版本记录不在时用包名。"""
        from spec.localization import display_name_for

        labels = await platform.packages.labels(record.tenant_id, record.package, record.version)
        return display_name_for(labels.display_name, locale) if labels else None

    @app.post("/v1/sessions", status_code=201)
    async def create_session(request: Request, body: schemas.CreateSessionBody, who: Caller) -> dict[str, Any]:
        """新建会话。"""
        record = await platform.sessions.create(
            who,
            package=body.package,
            version=body.version,
            entry=body.entry,
            metadata=body.metadata,
        )
        return schemas.session_view(record, display_name=await named(record, request_locale(request)))

    @app.get("/v1/sessions")
    async def list_sessions(
        request: Request, who: Caller,
        status: Annotated[str | None, Query(pattern="^(active|closed)$")] = None,
        mine: Annotated[bool, Query()] = False,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> dict[str, Any]:
        """列出调用者看得见的会话；``mine=true`` 只看自己的（普通成员总是只看自己的）。"""
        records = await platform.sessions.list_sessions(who, status=status, mine=mine, limit=limit)
        locale = request_locale(request)
        return {"sessions": [schemas.session_view(record, include_content=can_read_content(who, record),
                                                  display_name=await named(record, locale)) for record in records]}

    @app.get("/v1/sessions/{session_id}")
    async def get_session(session_id: str, request: Request, who: Caller) -> dict[str, Any]:
        """取会话。"""
        record = await platform.sessions.get(who, session_id)
        return schemas.session_view(record, include_content=can_read_content(who, record),
                                    display_name=await named(record, request_locale(request)))

    @app.delete("/v1/sessions/{session_id}")
    async def close_session(session_id: str, request: Request, who: Caller) -> dict[str, Any]:
        """关闭会话。进行中的对话会被取消。"""
        record = await platform.sessions.close(who, session_id)
        return schemas.session_view(record, include_content=can_read_content(who, record),
                                    display_name=await named(record, request_locale(request)))

    @app.get("/v1/sessions/{session_id}/pending")
    async def pending_requests(session_id: str, request: Request, who: Caller) -> dict[str, Any]:
        """会话当前等待处理的审批或表单请求；审批项的工具附上给员工看的名字。"""
        items = await platform.sessions.pending(who, session_id)
        record = await platform.sessions.get(who, session_id)
        labels = await platform.packages.labels(record.tenant_id, record.package, record.version)
        named_items = []
        for item in items:
            detail = item.get("detail")
            if isinstance(detail, dict) and isinstance(detail.get("target"), str):
                # 另造副本：待处理记录与已发出的事件共用对象，不能就地改
                from spec.localization import display_name_for

                shown = (display_name_for(labels.tools.get(detail["target"]), request_locale(request))
                         if labels else None) or detail["target"]
                item = {**item, "detail": {**detail, "display_name": shown}}
            named_items.append(item)
        return {"pending": named_items}

    @app.get("/v1/sessions/{session_id}/events")
    async def replay_events(
        session_id: str,
        who: Caller,
        submission_id: Annotated[str, Query()],
        after_seq: Annotated[int, Query(ge=-1)] = -1,
    ) -> dict[str, Any]:
        """回放一轮对话已记入审计的事件：断线之后用它补齐，而不是重发消息。"""
        events = await platform.sessions.replay(who, session_id, submission_id, after_seq=after_seq)
        return {"submission_id": submission_id, "events": events}

    @app.post("/v1/sessions/{session_id}/messages")
    async def send_message(
        session_id: str, body: schemas.MessageBody, who: Caller
    ) -> StreamingResponse:
        """发一条消息，响应是这一轮对话的事件流。"""
        await platform.sessions.content(who, session_id)
        text, attachments = await prepare_business_message(platform, who, body.text, body.attachments)
        return _turn_response(await platform.sessions.send_message(
            who, session_id, text, attachments=attachments, audit_text=body.text
        ), platform, who)

    @app.post("/v1/sessions/{session_id}/resume")
    async def resume_session(
        session_id: str, body: schemas.ResumeBody, who: Caller
    ) -> StreamingResponse:
        """送回审批结果或表单答案，响应是续跑部分的事件流。"""
        result = await platform.sessions.resume(who, session_id, body.resolutions)
        if isinstance(result, ReplayedTurn):
            async def replay_frames() -> AsyncIterator[bytes]:
                """原提交的审计快照；未结束时继续用原标识补读。"""
                yield frame("turn", {"session_id": result.session_id, "submission_id": result.submission_id, "replayed": True})
                for event in result.events:
                    if who.user_id:
                        await platform.shared_contexts.check_runtime(who, session_id)
                    if event["kind"] not in SENSITIVE_KINDS:
                        yield frame(event["kind"], {"submission_id": result.submission_id, **event})
                yield frame("end", {"submission_id": result.submission_id, "replayed": True})
            return StreamingResponse(replay_frames(), media_type="text/event-stream",
                headers={"X-Submission-Id": result.submission_id, "X-Xuanpu-Replayed": "true",
                         "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        return _turn_response(result, platform, who)

    @app.post("/v1/sessions/{session_id}/cancel")
    async def cancel_turns(
        session_id: str, who: Caller, body: schemas.CancelBody | None = None
    ) -> dict[str, Any]:
        """停止生成：取消会话里在途的对话（请求体可省略），返回停了哪些 submission。"""
        submission_id = body.submission_id if body is not None else None
        targets = await platform.sessions.cancel(who, session_id, submission_id)
        result: dict[str, Any] = {"cancelled": list(targets)}
        if isinstance(targets, CancellationRequest) and (targets or targets.preparing_cancelled or targets.unconfirmed):
            result.update(request_id=targets.request_id, status="requested" if targets or targets.preparing_cancelled else "unconfirmed",
                          requested=list(targets), preparing_cancelled=targets.preparing_cancelled,
                          unconfirmed=targets.unconfirmed)
        return result

    if console_dir is not None:
        register_console_routes(app, console_dir, v1_shell=v1.enabled)

    # 第一版的 /v2 挂在现有路由之后；开关关着时 /v2 下一律 404
    mount_v2(app, v1)
    return app


__all__ = ["MAX_ARCHIVE_BYTES", "create_app"]
