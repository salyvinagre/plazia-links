from unittest.mock import AsyncMock, Mock

import pytest
from shared_identity import OrganizationId

from app.interfaces import cli
from app.interfaces.cli import OperatorCli
from app.platform import composition
from tests.support import MemoryUowFactory


def test_cli_help_does_not_read_runtime_secrets(tmp_path):
    import os
    import subprocess
    import sys

    env = dict(os.environ)
    env.pop("PLZK_SCHEMA_DATABASE_URL", None)
    env["PLZK_SCHEMA_DATABASE_URL_FILE"] = str(tmp_path / "missing-secret")
    result = subprocess.run(
        [sys.executable, "-m", "app.cli", "--help"], env=env, capture_output=True, text=True
    )
    assert result.returncode == 0
    assert "bind-organization" in result.stdout and "schema-check" in result.stdout


async def test_operator_binds_disables_and_closes_owner_scope(
    monkeypatch, issuer, database, identity_db
):
    monkeypatch.setattr(cli, "PublicSettings", issuer.config)
    monkeypatch.setattr(composition, "PostgresDatabase", lambda *args, **kwargs: database)
    database.close = AsyncMock()
    monkeypatch.setattr(composition, "PostgresUowFactory", MemoryUowFactory)
    org = OrganizationId.new()
    assert (
        await OperatorCli.router().run_async(["bind-organization", str(org), "--name", "Launch"])
        == 0
    )
    assert identity_db.bindings[org].name == "Launch" and identity_db.bindings[org].is_active
    assert await OperatorCli.router().run_async(["disable-organization", str(org)]) == 0
    assert not identity_db.bindings[org].is_active and database.close.await_count == 2
    monkeypatch.setattr(cli, "PublicSettings", lambda: type("Identity", (), {"issuer": ""})())
    assert (
        await OperatorCli.router().run_async(["bind-organization", str(org), "--name", "Launch"])
        == 1
    )


@pytest.mark.parametrize("action", ["prepare", "finish", "check"])
async def test_operator_schema_commands_only_invoke_readonly_authority(monkeypatch, action, capsys):
    authority = Mock()
    monkeypatch.setattr(cli, "SchemaAuthority", lambda *args: authority)
    assert await OperatorCli.router().run_async(["schema-" + action]) == 0
    getattr(authority, action).assert_called_once_with()
    assert "verified" in capsys.readouterr().out


async def test_operator_usage_and_target_failures_are_redacted(monkeypatch, capsys):
    def failed(*args):
        raise OSError("postgresql://private-user:private-password@private-host/db")

    monkeypatch.setattr(cli, "SchemaAuthority", failed)
    assert await OperatorCli.router().run_async(["schema-check"]) == 1
    error = capsys.readouterr().err
    assert "Operator action failed" in error and "private" not in error
    assert await OperatorCli.router().run_async(["bind-organization"]) == 2


async def test_operator_selects_only_configured_organization_issuers(
    monkeypatch, issuer, database, identity_db
):
    machine = "https://tradescale.identity.example"
    config = issuer.config().model_copy(update={"machine_issuers": (machine,)})
    monkeypatch.setattr(cli, "PublicSettings", lambda: config)
    monkeypatch.setattr(composition, "PostgresDatabase", lambda *args, **kwargs: database)
    database.close = AsyncMock()
    monkeypatch.setattr(composition, "PostgresUowFactory", MemoryUowFactory)
    bind = AsyncMock(wraps=identity_db.bind)
    disable = AsyncMock(wraps=identity_db.disable)
    monkeypatch.setattr(identity_db, "bind", bind)
    monkeypatch.setattr(identity_db, "disable", disable)
    org = OrganizationId.new()
    args = ["bind-organization", str(org), "--name", "Printer", "--private-client", "printer"]
    assert await OperatorCli.router().run_async([*args, "--issuer", machine]) == 0
    bind.assert_awaited_once_with(machine, org, "Printer", ("printer",), initial=False)
    assert (
        await OperatorCli.router().run_async(
            ["disable-organization", str(org), "--issuer", machine]
        )
        == 0
    )
    disable.assert_awaited_once_with(machine, org)
    assert (
        await OperatorCli.router().run_async([*args, "--issuer", "https://untrusted.example"]) == 1
    )
    assert bind.await_count == 1


async def test_redis_runtime_uses_shared_secret_pool_and_closes_once(monkeypatch):
    from app.platform import redis

    pool = Mock(disconnect=AsyncMock())
    monkeypatch.setattr(redis, "pool", None)
    factory = Mock(return_value=pool)
    monkeypatch.setattr(redis.ConnectionPool, "from_url", factory)
    monkeypatch.setattr(redis, "Redis", lambda **kwargs: kwargs["connection_pool"])
    assert await redis.get_redis() is pool and await redis.get_redis() is pool
    assert factory.call_count == 1
    await redis.close_redis()
    await redis.close_redis()
    pool.disconnect.assert_awaited_once()


@pytest.mark.parametrize("action", ["fence-check", "fence"])
def test_preview_fence_checks_outstanding_notifications(monkeypatch, action, capsys):
    import json
    from uuid import uuid4

    from app.platform.persistence.schema import SchemaStatus

    settings = Mock(database_id=str(uuid4()))
    authority = Mock()
    authority.check.return_value = SchemaStatus("9", (), ())
    monkeypatch.setattr(cli, "OwnerSettings", lambda: settings)
    monkeypatch.setattr(cli, "SchemaAuthority", lambda _: authority)
    invocation = Mock()
    invocation.str.side_effect = {"operation_id": str(uuid4()), "action": action}.__getitem__
    invocation.optional_int.return_value = 11
    OperatorCli._qualify(invocation)
    assert authority.require_drained.call_count == int(action == "fence")
    assert json.loads(capsys.readouterr().out)["action"] == action
