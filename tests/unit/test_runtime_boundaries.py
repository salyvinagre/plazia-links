"""Runtime failures, secret selection and authority boundaries without services."""

import json
import logging
import time
from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from redis.exceptions import RedisError
from shared_identity import ApplicationId, OrganizationId, UserId
from shared_kernel import RequestContext

from app.contexts.access.adapters.authorization import OpenFgaOrganizationAuthority
from app.contexts.access.adapters.redis_state import RedisState
from app.contexts.access.application.authorization import AuthorizationAttempt
from app.contexts.access.contracts import AccessDeniedError, AccessUnavailableError, Principal
from app.platform.settings import IdentitySettings, Settings, WorkerSettings
from tests.identity_support import ORG_A, bearer


@pytest.fixture
def principal():
    return Principal(
        "https://identity.example",
        UserId("0199a112-3456-7000-8000-000000000003"),
        "client",
        OrganizationId(ORG_A),
        frozenset({"links:read", "links:create"}),
        int(time.time()) + 300,
    )


async def test_openfga_reader_manager_application_and_denial(principal):
    authority = OpenFgaOrganizationAuthority("http://localhost:8080", "store", "model")
    context = RequestContext.for_actor(
        actor_id=str(principal.subject),
        actor_type="user",
        request_id="request",
        source_channel="http",
        traceparent="00-" + "1" * 32 + "-" + "2" * 16 + "-01",
    )
    authority._authorization._client = AsyncMock()
    authority._authorization._client.check.return_value.allowed = True
    await authority.require(AuthorizationAttempt(principal, "links:read", context))
    assert authority._authorization._client.check.await_args.args[0].relation == "can_read_links"
    assert (
        authority._authorization._client.check.await_args.args[0].user
        == f"user:{principal.subject}"
    )
    for permission in (
        "pools:read",
        "pixels:read",
        "statistics:read",
        "pools:create",
        "pixels:delete",
    ):
        await authority.require(
            AuthorizationAttempt(
                replace(principal, scopes=frozenset({permission})), permission, context
            )
        )
        relation = authority._authorization._client.check.await_args.args[0].relation
        assert relation == (
            "can_read_links" if permission.endswith(":read") else "can_manage_links"
        )
    await authority.require(
        AuthorizationAttempt(
            replace(principal, subject=ApplicationId(uuid=principal.subject.uuid)),
            "links:create",
            context,
        )
    )
    request = authority._authorization._client.check.await_args.args[0]
    assert request.relation == "can_manage_links"
    assert request.user == f"application:{principal.subject}"
    assert request.object == "organization:" + ORG_A
    authority._authorization._client.check.return_value.allowed = False
    with pytest.raises(AccessDeniedError):
        await authority.require(AuthorizationAttempt(principal, "links:read", context))
    authority._authorization._client.check.side_effect = OSError("private endpoint")
    with pytest.raises(AccessUnavailableError):
        await authority.require(AuthorizationAttempt(principal, "links:read", context))
    await authority.close()


def test_missing_authority_configuration_is_rejected():
    with pytest.raises(ValueError):
        OpenFgaOrganizationAuthority("", "", "")


@pytest.mark.parametrize(
    "method,args",
    [
        ("put", ("session", "key", "value", 300)),
        ("get", ("session", "key")),
        ("take", ("session", "key")),
        ("remove", ("session", "key")),
        ("consume_once", ("proof", 60)),
    ],
)
async def test_redis_outages_fail_closed(method, args):
    redis = AsyncMock()
    redis.set.side_effect = RedisError()
    redis.get.side_effect = RedisError()
    redis.getdel.side_effect = RedisError()
    redis.delete.side_effect = RedisError()
    getter = AsyncMock(return_value=redis)
    with pytest.raises(AccessUnavailableError):
        await getattr(RedisState(getter), method)(*args)


async def test_redis_keys_are_hashed_and_state_is_consumed_atomically():
    redis = AsyncMock()
    redis.get.return_value = "state"
    redis.getdel.return_value = None
    redis.set.return_value = True
    store = RedisState(AsyncMock(return_value=redis))
    await store.put("session", "private-handle", "value", 0)
    key = redis.set.await_args.args[0]
    assert "private-handle" not in key and redis.set.await_args.kwargs["ex"] == 1
    assert await store.get("session", "private-handle") == "state"
    assert await store.take("session", "private-handle") is None
    await store.remove("session", "private-handle")
    assert await store.consume_once("proof", 60)
    assert redis.set.await_args.kwargs == {"nx": True, "ex": 60}


def test_plzk_secret_file_toml_precedence_and_guard(monkeypatch, tmp_path):
    from shared_settings.secrets import SettingsError

    config = tmp_path / "runtime.toml"
    config.write_text(
        '[worker]\ndelivery_sender="configured@example.test"\n[identity]\nsession_ttl=600\n'
        'machine_issuers=["https://machine.example"]\n'
    )
    config.chmod(0o600)
    monkeypatch.setenv("PLZK_CONFIG_FILE", str(config))
    assert (
        WorkerSettings().delivery_sender == "configured@example.test"
        and IdentitySettings().session_ttl == 600
    )
    assert IdentitySettings().machine_issuers == ("https://machine.example",)
    monkeypatch.setenv("PLZK_WORKER_DELIVERY_SENDER", "env@example.test")
    assert WorkerSettings().delivery_sender == "env@example.test"
    assert WorkerSettings(delivery_sender="job@example.test").delivery_sender == "job@example.test"
    secret = tmp_path / "database-url"
    secret.write_text("postgresql://links_app@db/links")
    secret.chmod(0o600)
    monkeypatch.setenv("PLZK_DATABASE_URL_FILE", str(secret))
    assert Settings().database_url.get_secret_value() == "postgresql://links_app@db/links"
    monkeypatch.setenv("PLZK_DATABASE_URL", "postgresql://other")
    with pytest.raises(SettingsError):
        Settings()
    monkeypatch.delenv("PLZK_DATABASE_URL")
    monkeypatch.delenv("PLZK_DATABASE_URL_FILE")
    config.write_text('[app]\ndatabase_url="postgresql://secret"\n')
    with pytest.raises(SettingsError):
        Settings()


@pytest.mark.parametrize(
    ("trusted", "headers", "expected"),
    [
        (False, [("X-Forwarded-For", "203.0.113.1")], "10.0.0.10"),
        (True, [("X-Forwarded-For", "203.0.113.1")], "203.0.113.1"),
        (True, [("X-Forwarded-For", "spoofed, 203.0.113.2")], "203.0.113.2"),
        (True, [("X-Forwarded-For", "spoofed")], "10.0.0.10"),
        (
            True,
            [("X-Forwarded-For", "203.0.113.1"), ("X-Forwarded-For", "203.0.113.2")],
            "10.0.0.10",
        ),
    ],
)
async def test_rate_identity_requires_exact_trusted_peer(
    application, monkeypatch, trusted, headers, expected
):
    import hashlib

    import httpx2

    from app.interfaces.middleware import rate_limiter

    redis = AsyncMock()
    redis.eval.return_value = [1, 60]
    monkeypatch.setattr(rate_limiter, "get_redis", AsyncMock(return_value=redis))
    rate_limiter.setup_rate_limiter(
        application, frozenset({"10.0.0.10"}) if trusted else frozenset()
    )
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=application, client=("10.0.0.10", 123)),
        base_url="http://links.test",
    ) as client:
        assert (await client.get("/unknown", headers=headers)).status_code == 404
    assert redis.eval.await_args.args[2].endswith(hashlib.sha256(expected.encode()).hexdigest())


async def test_rate_admission_atomic_and_unavailable(application, monkeypatch):
    import httpx2

    from app.interfaces.middleware import rate_limiter

    redis = AsyncMock()
    redis.eval.return_value = [21, 30]
    monkeypatch.setattr(rate_limiter, "get_redis", AsyncMock(return_value=redis))
    rate_limiter.setup_rate_limiter(application)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=application), base_url="http://127.0.0.1:8000"
    ) as client:
        assert (await client.get("http://api:8000/healthz")).json() == {"status": "ok"}
        assert (await client.get("http://api:8000/readyz")).status_code == 503
        redis.eval.assert_not_awaited()
        assert (await client.get("/healthz")).status_code == 404
        assert (await client.get("/readyz")).status_code == 404
        assert (await client.get("/healthz-more")).status_code == 404
        assert redis.eval.await_count == 3
        denied = await client.post("/unknown/subscriptions", headers={"X-Forwarded-For": "spoofed"})
        assert denied.status_code == 429 and denied.headers["retry-after"] == "30"
        assert "spoofed" not in redis.eval.await_args.args[2]
        redis.eval.side_effect = RedisError()
        assert (await client.get("/login")).status_code == 503
        base = application.state.access.config.public_base_url.rstrip("/")
        response = await client.get(
            base + "/K7MP3XN8", headers={"Accept": "text/html", "Accept-Language": "es"}
        )
        assert response.status_code == 503 and "Volver a intentar" in response.text
        assert 'href="/K7MP3XN8"' in response.text and "waiting-link" not in response.text
        redis.eval.side_effect = None
        redis.eval.return_value = [1, 60]
        assert (await client.get("/")).status_code == 303


def test_logging_preserves_safe_request_id():
    from app.interfaces.middleware.request_id import request_id_var
    from app.platform.logging import JSONFormatter, LoggerAdapter, setup_logging

    setup_logging()
    request_id_var.set("operation-1")
    logger = LoggerAdapter(logging.getLogger("fixture"), {})
    msg, kwargs = logger.process("safe message", {})
    record = logging.makeLogRecord(
        {"msg": msg, "levelname": "INFO", "name": "fixture", **kwargs["extra"]}
    )
    payload = json.loads(JSONFormatter().format(record))
    assert payload["request_id"] == "operation-1" and payload["msg"] == "safe message"


@pytest.mark.parametrize("failure", [None, "startup", "flush", "database"])
async def test_startup_composes_readonly_schema_and_closes_runtime(monkeypatch, issuer, failure):
    from app import main
    from app.platform.access import AccessRuntime
    from tests.identity_support import MemoryState
    from tests.support import FixtureAuthority, MemoryDatabase, MemoryRepository, MemoryUowFactory

    db = MemoryDatabase(MemoryRepository(issuer.url))
    db.close = AsyncMock()
    authority = FixtureAuthority()
    authority.close = AsyncMock()
    from unittest.mock import Mock

    schema = Mock()
    telemetry = Mock()
    if failure == "flush":
        telemetry.force_flush.side_effect = RuntimeError()
    elif failure == "database":
        db.close.side_effect = RuntimeError()
    monkeypatch.setattr(main, "build_telemetry", lambda *args: telemetry)
    monkeypatch.setattr(main, "SchemaAuthority", lambda *args: schema)
    monkeypatch.setattr(main, "PostgresDatabase", lambda *args, **kwargs: db)
    monkeypatch.setattr(main, "PostgresUowFactory", MemoryUowFactory)
    monkeypatch.setattr(main, "OpenFgaOrganizationAuthority", lambda *args: authority)
    monkeypatch.setattr(main, "IdentitySettings", issuer.config)
    monkeypatch.setattr(
        main,
        "get_redis",
        AsyncMock(
            return_value=AsyncMock(), side_effect=RuntimeError() if failure == "startup" else None
        ),
    )
    monkeypatch.setattr(main, "close_redis", AsyncMock())
    builder = Mock(return_value=AccessRuntime.build(issuer.config(), MemoryState()))
    monkeypatch.setattr(main.AccessRuntime, "build", builder)
    application = main.create_app(
        config=Settings(database_url="postgresql://links_app@db/links", rate_limit_enabled=False)
    )
    transport = None
    with pytest.raises(RuntimeError) if failure else nullcontext():
        async with application.router.lifespan_context(application):
            await application.state.access.tokens.access_token(
                bearer(issuer)["Authorization"].split()[1]
            )
            transport = application.state.access.tokens._http_client._client
            assert transport is not None and not transport.is_closed
            schema.check.assert_called_once()
            assert application.state.commands.handles(
                __import__(
                    "app.contexts.links.contracts", fromlist=["ReservePoolCommand"]
                ).ReservePoolCommand
            )
    db.close.assert_awaited_once()
    authority.close.assert_awaited_once()
    main.close_redis.assert_awaited_once()
    telemetry.force_flush.assert_called_once_with()
    telemetry.shutdown.assert_called_once_with()
    if transport is not None:
        assert transport.is_closed


def test_domain_validation_rejects_private_ambiguous_and_reserved_inputs():

    from shared_links import LinkId

    from app.contexts.links.domain.link import Destination, LinkDraft, LinkPatch, PublicCode
    from app.kernel.ids import PoolId

    for url in (
        "https://localhost",
        "http://192.168.1.1",
        "http://2130706433",
        "https://user:pass@example.com",
        "https://example.com:bad",
        "https://example.com/ a",
        "http://[::1]",
    ):
        with pytest.raises(ValueError):
            Destination().normalize(url, "destination_url")
    for code in ("login", "a" * 33, "a b"):
        with pytest.raises(ValueError):
            PublicCode().normalize(code, "short_code")
    with pytest.raises(ValueError):
        LinkDraft(None)
    with pytest.raises(ValueError):
        LinkPatch(frozenset())
    with pytest.raises(ValueError):
        LinkPatch(frozenset({"destination_url"}))
    with pytest.raises(ValueError):
        LinkPatch(frozenset({"is_active"}), is_active="yes")
    link = LinkId.new()
    assert LinkId(str(link).upper()) == link
    assert link != PoolId(uuid=link.uuid)
    with pytest.raises(ValueError):
        LinkId(link.v1_key)


@pytest.mark.parametrize(
    ("model", "database_selector", "unrelated"),
    [
        (Settings, "PLZK_DATABASE_URL", ("PLZK_WORKER_DATABASE_URL", "PLZK_SCHEMA_DATABASE_URL")),
        (
            WorkerSettings,
            "PLZK_WORKER_DATABASE_URL",
            ("PLZK_DATABASE_URL", "PLZK_IDENTITY_CLIENT_SECRET"),
        ),
    ],
)
def test_runtime_settings_do_not_open_another_process_secret_files(
    monkeypatch, tmp_path, model, database_selector, unrelated
):
    for selector in unrelated:
        monkeypatch.setenv(selector + "_FILE", str(tmp_path / "unrelated-secret"))
    secret = tmp_path / "database"
    secret.write_text("postgresql://fixture@db/links")
    secret.chmod(0o600)
    monkeypatch.setenv(database_selector + "_FILE", str(secret))
    settings = model()
    settings.validate_runtime()
    assert settings.database_url.get_secret_value() == "postgresql://fixture@db/links"
    assert "database_url" not in settings.model_dump()
    assert "fixture@db" not in repr(settings)


def test_owner_and_public_settings_do_not_load_runtime_credentials(monkeypatch, tmp_path):
    from app.platform.settings import OwnerSettings, PublicSettings

    for selector in (
        "PLZK_DATABASE_URL",
        "PLZK_WORKER_DATABASE_URL",
        "PLZK_IDENTITY_CLIENT_SECRET",
    ):
        monkeypatch.setenv(selector + "_FILE", str(tmp_path / "unrelated-secret"))
    monkeypatch.setenv("PLZK_SCHEMA_DATABASE_URL", "postgresql://owner@db/links")
    assert OwnerSettings().database_url.get_secret_value() == "postgresql://owner@db/links"
    assert PublicSettings().public_base_url == "http://localhost:8000"


@pytest.mark.parametrize("model", [Settings, WorkerSettings])
def test_runtime_database_is_required_even_without_provider_configuration(model):
    with pytest.raises(ValueError, match="PostgreSQL runtime URL is required"):
        model(database_url="").validate_runtime()


@pytest.mark.parametrize(
    "section,field",
    [
        ("app", "database_url"),
        ("worker", "delivery_client_secret"),
        ("owner", "database_url"),
        ("identity", "client_secret"),
    ],
)
def test_every_process_rejects_secrets_in_other_toml_sections(
    monkeypatch, tmp_path, section, field
):
    from shared_settings.secrets import SettingsError

    from app.platform.settings import OwnerSettings, PublicSettings

    config = tmp_path / "runtime.toml"
    config.write_text(f'[{section}]\n{field}="private"\n')
    config.chmod(0o600)
    monkeypatch.setenv("PLZK_CONFIG_FILE", str(config))
    for model in (Settings, WorkerSettings, OwnerSettings, PublicSettings):
        with pytest.raises(SettingsError, match="cannot be loaded from TOML"):
            model()


def test_preview_telemetry_skips_absent_collector_but_rejects_partial_bindings() -> None:
    from app.platform.settings import Settings, WorkerSettings
    from app.platform.telemetry import build_telemetry

    for settings in (Settings, WorkerSettings):
        config = settings(environment="preview", telemetry_export_driver="otel")
        build_telemetry(config, "test").shutdown()
        config.telemetry_otlp_logs_endpoint = "https://collector.test/v1/logs"
        with pytest.raises(ValueError, match="OTLP"):
            build_telemetry(config, "test")


def test_production_telemetry_rejects_missing_bindings() -> None:
    from app.platform.settings import Settings, WorkerSettings
    from app.platform.telemetry import build_telemetry

    for settings in (Settings, WorkerSettings):
        config = settings(environment="production")
        with pytest.raises(ValueError, match="OpenTelemetry"):
            build_telemetry(config, "test")
        config.telemetry_export_driver = "otel"
        with pytest.raises(ValueError, match="OTLP"):
            build_telemetry(config, "test")


async def test_probes_require_the_private_authority_and_a_ready_database(application, monkeypatch):
    import httpx2

    from app.platform.settings import Settings

    monkeypatch.setattr(Settings, "validate_runtime", lambda self: None)
    application.state.database.ready = AsyncMock(return_value=True)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=application), base_url="http://api:8000"
    ) as client:
        assert (await client.get("/readyz")).status_code == 503
        async with application.router.lifespan_context(application):
            health = await client.get("/healthz")
            assert health.json() == {"status": "ok"}
            application.state.database.ready.assert_not_awaited()
            assert (await client.get("/readyz")).json() == {"status": "ready"}
            application.state.database.ready.side_effect = RuntimeError("private")
            assert (await client.get("/readyz")).json() == {"status": "not_ready"}
            assert (await client.get("/health")).status_code == 404
        assert (await client.get("/readyz")).status_code == 503
