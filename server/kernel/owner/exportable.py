"""``owner`` 线的 ``Exportable``：导出资料与登录方式（不含口令摘要与令牌），注销时清登录数据。

资料与导出文档由核心的文档 ``Exportable`` 删；旧对应与注销进度留到 ``export_runner`` 最后
``tombstone`` 时删，因为删旧数据那一步还要用对应。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.owner.deferred import Deferred, resolve

if TYPE_CHECKING:
    from server.kernel.export import ExportSink
    from server.kernel.owner.directory import OwnerDirectory
    from server.kernel.owner.profiles import ProfileStore
    from server.kernel.scope import Scope

_PURPOSES = ("verify_email", "reset_password", "setup", "invite")


class OwnerExportable:
    """主人线的导出与删除。"""

    name = "owner"

    def __init__(self, directory: Deferred[OwnerDirectory] | OwnerDirectory,
                 profiles: ProfileStore) -> None:
        """目录可以是组合根的 ``Deferred``。"""
        self._directory = directory
        self._profiles = profiles

    def _dir(self) -> OwnerDirectory:
        """取目录。"""
        d = self._directory
        return resolve(d)

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """写 ``owner/profile``（资料加偏好一行）与 ``owner/login_methods``（每种登录方式一行）。"""
        p, prefs, _ = await self._profiles.read(scope)
        sink.write_jsonl(f"{self.name}/profile", [{
            "display_name": p.display_name, "email": p.email, "locale": p.locale,
            "timezone": p.timezone, "skin": prefs.skin, "tianyan": prefs.tianyan}])
        logins = await self._dir().logins(scope.owner_id)
        sink.write_jsonl(f"{self.name}/login_methods", [{
            "kind": x.kind, "email": x.email,
            "verified_at": None if x.verified_at is None else x.verified_at.isoformat(),
            "created_at": x.created_at.isoformat()} for x in logins])

    async def erase(self, scope: Scope) -> None:
        """删这位主人的登录方式、会话与一次性令牌（含以他的邮箱为键的）。"""
        d = self._dir()
        logins = await d.logins(scope.owner_id)
        # 以邮箱为键、没挂主人的令牌（待验证的注册、绑邮箱的邀请等）也含这位主人的邮箱，一并删，且要在删登录方式之前
        emails = {e for x in logins for e in (x.email, x.subject if x.kind == "password" else None)
                  if e is not None}
        for email in sorted(emails):
            for purpose in _PURPOSES:
                await d.delete_tokens(email=email, purpose=purpose)  # type: ignore[arg-type]
        for x in logins:
            await d.remove_login(scope.owner_id, x.kind, x.subject)
        await d.delete_sessions(scope.owner_id)
        for purpose in _PURPOSES:
            await d.delete_tokens(owner_id=scope.owner_id, purpose=purpose)  # type: ignore[arg-type]
