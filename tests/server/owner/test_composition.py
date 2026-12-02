"""主人线的组合模块：与补齐的假实现一起收尾成功，端口、迁移集合、命令都接上。"""

from __future__ import annotations

from server.composition import compose_all, lane_modules
from server.kernel.commands import CommandBus
from server.kernel.owner.accounts import OwnerAccounts
from server.kernel.owner.scope_issuer import DirectoryScopeIssuer
from server.kernel.scope import ScopeIssuer
from tests.server.owner.test_http import make_config

FILLER = "tests.fakes.composition_filler"
COMMANDS = {"owner.update_profile", "owner.update_preferences", "owner.change_password",
            "owner.remove_login_method", "owner.sign_out_others", "owner.request_export",
            "owner.delete_account"}


def test_owner_module_composes_with_filler() -> None:
    """真的 ScopeIssuer、owner 迁移集合、七条命令都在。"""
    composer = compose_all(make_config(), modules=[*lane_modules(), FILLER])
    assert isinstance(composer.port(ScopeIssuer), DirectoryScopeIssuer)
    assert "owner" in composer.migration_sets()
    assert COMMANDS <= set(composer.commands())
    assert COMMANDS <= {f.command for f in composer.port(CommandBus).forms("zh")}
    assert isinstance(composer.port(OwnerAccounts), OwnerAccounts)
    assert "owner.export" in composer.workers()
