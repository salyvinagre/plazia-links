"""Exercise Links declarations through the shared release projection contracts."""

from pathlib import Path

import pytest
import yaml
from plazia_tooling.config import ToolConfigError
from plazia_tooling.delivery.application.commands.ensure_dependency.handler import (
    DependencyCatalog,
    DependencyPhase,
)
from plazia_tooling.release.compose_stack import ComposeStackConfig
from plazia_tooling.release.config import ReleaseConfig
from plazia_tooling.release.configuration import (
    ReleaseConfiguration,
    ReleaseConfigurationProjection,
)
from plazia_tooling.release.hooks import HookExecutionPhase, ReleaseHookExecution
from plazia_tooling.release.secrets import ReleaseSecretProjection
from plazia_tooling.stack.build import StackImageBuildConfig

from app.platform.settings import IdentitySettings, PublicSettings, Settings, WorkerSettings
from tools.environment import LinksEnvironment
from tools.jobs import PrivateClientHook

ROOT = Path(__file__).resolve().parents[2]


def test_local_build_and_runtime_use_the_podman_repository():
    build = StackImageBuildConfig.from_repo(ROOT, "links")
    assert build.image == LinksEnvironment.registry.variable("PLZK_IMAGE").default
    assert build.scoped("blue").image.startswith("localhost/plazia-links:")


@pytest.mark.parametrize("job", ["quality", "acceptance"])
@pytest.mark.parametrize("credential", ["", "fixture-source-credential"])
def test_ci_private_checkouts_require_an_explicit_credential(job, credential):
    import subprocess

    steps = yaml.safe_load((ROOT / ".github/workflows/check.yml").read_text())["jobs"][job]["steps"]
    guard = next(
        step for step in steps if step.get("name") == "Require the private source credential"
    )
    result = subprocess.run(
        ["/bin/sh", "-eu", "-c", guard["run"]],
        env={"PLAZIA_GIT_TOKEN": credential},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (0 if credential else 1)
    assert not credential or credential not in result.stdout + result.stderr
    private = [step for step in steps if step.get("uses", "").startswith("actions/checkout@")]
    assert {step["with"].get("repository", "salyvinagre/plazia-links") for step in private} == {
        "salyvinagre/plazia-links",
        "salyvinagre/plazia",
        "salyvinagre/plazia-identity",
        "salyvinagre/plazia-operations",
    }
    for checkout in private:
        assert steps.index(guard) < steps.index(checkout)
        assert checkout["with"]["token"] == "${{ secrets.PLAZIA_GIT_TOKEN }}"


@pytest.mark.parametrize("override", [False, True])
def test_delivery_configuration_survives_release_projection(monkeypatch, tmp_path, override):
    config = tmp_path / "delivery.toml"
    config.write_text('[worker]\ndelivery_sender="configured@example.test"\n')
    config.chmod(0o600)
    monkeypatch.setenv("PLZK_CONFIG_FILE", str(config))
    selector = "PLZK_WORKER_DELIVERY_SENDER"
    monkeypatch.delenv(selector, raising=False)
    bindings = yaml.safe_load((ROOT / "ops/containers/compose.release.yaml").read_text())
    assert bindings["services"]["activation-email"]["environment"][selector] is None
    if override:
        monkeypatch.setenv(selector, "override@example.test")
    assert WorkerSettings().delivery_sender == (
        "override@example.test" if override else "configured@example.test"
    )


def test_worker_release_stop_uses_asyncio_cancellation():
    services = yaml.safe_load((ROOT / "ops/containers/compose.yaml").read_text())["services"]
    assert services["delivery-reader"]["stop_signal"] == "SIGINT"
    assert "stop_signal" not in services["api"]


@pytest.mark.parametrize("port", ["invalid", "65536", "-1"])
def test_public_origins_reject_invalid_ports(port):
    with pytest.raises(ValueError):
        PublicSettings(public_base_url=f"https://links.example:{port}").validate_public_origin(
            production=True
        )


@pytest.mark.parametrize("environment", ["preview", "green", "production"])
def test_ordered_deployment_projection_is_consumed_by_each_runtime(
    monkeypatch, tmp_path, environment
):
    config = ReleaseConfig.from_repo(ROOT)
    env = {"RELEASE_ISOLATED": "1"} if environment == "green" else {}
    selected = config.resolve(environment=environment, env=env)
    stack = ComposeStackConfig.from_mapping(selected.release.values["stack"], env=env)
    if environment != "production":
        assert {
            "PLZK_WORKER_DELIVERY_ORIGIN",
            "PLZK_WORKER_DELIVERY_AUDIENCE",
            "PLZK_WORKER_DELIVERY_SENDER",
        } <= set(selected.required_env)
    configurations = ReleaseConfiguration.from_sequence(
        selected.release.values["configuration"],
        env={},
        label="Links configuration",
        stack_services=stack.services,
    )
    projection = ReleaseConfigurationProjection.materialize(
        repo_root=ROOT,
        plan=environment,
        configurations=configurations,
        directory=tmp_path,
    )
    assert projection is not None
    config_file = projection.resolved[0].path
    monkeypatch.setenv("PLZK_CONFIG_FILE", str(config_file))
    expected = "production" if environment == "production" else "preview"
    assert Settings().environment == WorkerSettings().environment == expected
    assert not IdentitySettings().allow_insecure_loopback
    assert WorkerSettings().interval == 5
    assert config_file.stat().st_mode & 0o777 == 0o444
    assert tmp_path.stat().st_mode & 0o077 == 0
    assert selected.enabled == (environment != "production")
    remote = config.resolve(environment=environment, destination="remote", env=env)
    assert remote.enabled == (environment != "production")


@pytest.mark.parametrize("environment", ["preview", "production"])
def test_public_routing_and_process_origins_share_the_retained_environment(environment):
    from plazia_tooling.release.plans import ReleaseExpansion

    config = ReleaseConfig.from_repo(ROOT)
    selected = config.resolve(environment=environment, env={})
    expected = (
        "links.liberalia.net" if environment == "production" else "links-preview.liberalia.net"
    )
    assert selected.application_host == expected
    assert selected.application_origin == "https://" + expected
    context = config.context_env(selected)
    stack = ReleaseExpansion.string_mapping(
        selected.release.values["stack"]["env"], env=context, label="Links stack"
    )
    assert stack["PLZK_IDENTITY_PUBLIC_BASE_URL"] == selected.application_origin
    (check,) = selected.release.values["smoke"]["checks"]
    assert check["path"] == "/" and check["status"] == 303
    assert check["response_headers"] == {"Location": "/dashboard/links"}
    web = selected.release.values["resources"]["web"]
    assert ReleaseExpansion.text(web["public"]["routes"][0]["hosts"][0], env=context) == expected
    assert web["ingress"] == {
        "service": "api",
        "scheme": "http",
        "port": 8000,
        "readiness": {"path": "/readyz", "status": 200},
    }


def test_provider_claim_keeps_owner_api_worker_credentials_distinct():
    from plazia_tooling.delivery.application.commands.ensure_dependency import DependencyConfig
    from plazia_tooling.release.postgres import PostgresConfig

    root = yaml.safe_load((ROOT.parent / "plazia/.plazia/delivery.yaml").read_text())
    provider = PostgresConfig.from_mapping(
        root["delivery"]["infrastructure"]["capabilities"]["postgres"]["postgres"]
    )
    claim = provider.select(["links"], owner="salyvinagre/plazia-links")[0]
    first, second = (claim.scoped(name) for name in ("preview", "production"))
    assert {role.name for role in first.roles}.isdisjoint(role.name for role in second.roles)
    assert len({role.secret for role in first.roles}) == 3
    for role in first.roles:
        assert role.create == role.inherit == (role.key == "links_owner")
    assert {role.placeholder for role in claim.roles} == {None, "appRole", "workerRole"}
    declared = yaml.safe_load((ROOT / ".plazia/delivery.yaml").read_text())
    dependency = declared["delivery"]["dependencies"]["postgres"]
    assert set(dependency["secret_outputs"].values()) == set(claim.secret_outputs)
    selected = ReleaseConfig.from_repo(ROOT).resolve(environment="preview", env={})
    assert selected.release.values["dependencies"] == [
        "postgres",
        "identity",
        "telemetry-preview",
        "sessions",
        "delivery",
    ]
    parsed = DependencyConfig.from_mapping("postgres", dependency, repo_root=ROOT)
    assert parsed.infrastructure is not None
    provision = parsed.infrastructure.resolve(
        release_environment="preview", label="Links PostgreSQL"
    )
    assert provision.selection.environment == "preview"
    assert provision.claims[0].owner == "salyvinagre/plazia-links"


@pytest.mark.parametrize("environment", ["blue", "preview", "mvp", "production"])
def test_identity_enrollment_matches_the_browser_and_api_contract(environment):
    from urllib.parse import urlsplit

    from fastapi.openapi.models import OAuth2
    from fastapi.routing import APIRoute
    from plazia_tooling.release.environment_provider import resolve_environment_provider
    from plazia_tooling.release.hooks import (
        HookExecutionPhase,
        ReleaseHookExecution,
        resolve_generated_secret_selectors,
        resolve_hook_selectors,
    )
    from plazia_tooling.release.repository_module import import_repository_module

    from app.interfaces.authentication import oauth
    from app.interfaces.browser import router

    selected = ReleaseConfig.from_repo(ROOT).resolve(environment=environment, env={})
    hooks = ReleaseHookExecution.configs(
        selected.release, phase=HookExecutionPhase.BEFORE_UP, unit="runtime"
    )
    assert [provider for _, provider, _ in hooks] == ["identity-session", "identity-resources"]
    session, resources = (config for _, _, config in hooks)
    owner = ROOT.parent / "plazia-identity"
    model = import_repository_module(owner, "identity.platform.management.domain.document")
    resolution = import_repository_module(owner, "identity.platform.management.domain.resolution")
    document = model.BusinessApplyDocument.from_file(str(ROOT / resources["document"])).resolved(
        resolution.BusinessApplyResolutionContext(
            environment_name=environment, application_origin=selected.application_origin
        )
    )
    assert document.business.name == session["business_name"]
    assert document.environments[0].name == session["environment_name"]
    (organization,) = document.organizations
    assert organization.is_default and not document.installations
    apps = {app.ref: app for app in document.applications}
    grants = {grant.application: grant for grant in document.grants}
    assert (
        apps["delivery"].organization == apps["compliance-quotes"].organization == organization.ref
    )
    assert apps["links"].organization is None
    reference = resources["api_reference"]
    assert reference["api_id"] == grants["delivery"].api.selector
    assert set(reference["scopes"]) == {binding.selector for binding in grants["delivery"].scopes}
    assert set(reference["scopes"].values()) == {
        "messages:create",
        "messages:read",
        "events:read",
        "delivery_installations:manage",
    }
    assert all(output.missing == "fail" for output in document.outputs)
    client, api, grant = apps["links"], document.apis[0], grants["links"]
    origin = IdentitySettings(public_base_url=selected.application_origin)
    assert client.redirect_urls == [origin.redirect_uri]
    routes = {route.path for route in router.routes if isinstance(route, APIRoute)}
    assert all(
        urlsplit(url).path in routes for url in [*client.logout_urls, client.initiate_login_uri]
    )
    assert api.audience == selected.application_origin + "/api/v1"
    scope_keys = {scope.ref: scope.key for scope in api.scopes}
    assert {
        "read": "links:read",
        "update": "links:update",
        "delete": "links:delete",
        "pools-create": "pools:create",
    }.items() <= scope_keys.items()
    selectors = {
        output.key: (output.source, output.ref, output.scope) for output in document.outputs
    }
    assert {
        "PLZK_COMPLIANCE_CLIENT_ID": ("application.client_id", "compliance-quotes", None),
        "PLZK_COMPLIANCE_CLIENT_SECRET": ("application.client_secret", "compliance-quotes", None),
        "PLZK_IDENTITY_DOMAIN": ("environment.preferred_issuer", "selected", None),
        "PLZK_IDENTITY_API_ID": ("api.id", "links", None),
    }.items() <= selectors.items()
    assert any(
        output.key == "PLZK_IDENTITY_AUDIENCE" and output.source == "api.audience"
        for output in document.outputs
    )
    assert isinstance(oauth.model, OAuth2)
    assert oauth.model.flows.authorizationCode is not None
    assert {scope.key for scope in api.scopes} == set(oauth.model.flows.authorizationCode.scopes)
    assert grant.application == client.ref and grant.api.ref == api.ref
    assert {scope.ref for scope in grant.scopes} == {scope.ref for scope in api.scopes}
    provider = resolve_environment_provider(ROOT, selected, {})
    assert set(provider.generated_key_names) == {output.key for output in document.outputs}
    assert "PLZK_COMPLIANCE_CLIENT_SECRET" in provider.generated_secret_key_names
    assert "PLAZIA_GIT_TOKEN" not in {variable.name for variable in provider.registry.variables}
    generated = resolve_hook_selectors(
        repo_root=ROOT, selection=selected, generated=True, unit="runtime"
    )
    assert set(provider.generated_key_names) <= set(generated)
    assert resolve_generated_secret_selectors(
        repo_root=ROOT, selection=selected, unit="runtime"
    ) == (
        "PLZK_IDENTITY_CLIENT_SECRET",
        "PLZK_COMPLIANCE_CLIENT_SECRET",
        "PLZK_WORKER_DELIVERY_CLIENT_SECRET",
        "PLZK_WORKER_DELIVERY_DPOP_PRIVATE_JWK",
    )


def test_shared_secret_projection_mounts_credentials_only_into_their_consumers(tmp_path):
    selected = ReleaseConfig.from_repo(ROOT).resolve(environment="blue", env={})
    values = selected.release.values
    projection = ReleaseSecretProjection.materialize(
        repo_root=tmp_path,
        plan="blue",
        selectors=(*selected.required_secrets, *selected.optional_secrets),
        environment={
            name: "fixture-value"
            for name in (*selected.required_secrets, *selected.optional_secrets)
        },
        attachments=values["secret_attachments"],
        environment_attachments=values.get("secret_environment"),
    )
    assert projection is not None
    payload = yaml.safe_load(projection.compose_file.read_text())["services"]
    api = payload["api"]["environment"]
    worker = payload["activation-email"]["environment"]
    assert payload["delivery-reader"]["environment"] == worker
    assert api["PLZK_DATABASE_URL_FILE"].endswith("plzk_database_url")
    assert api["PLZK_OPENFGA_MODEL_ID_FILE"].endswith("plzk_openfga_model_id")
    assert "PLZK_OPENFGA_MODEL_ID_FILE" not in worker
    assert worker["PLZK_WORKER_DATABASE_URL_FILE"].endswith("plzk_worker_database_url")
    assert "PLZK_SCHEMA_DATABASE_URL_FILE" not in api | worker
    assert "PLZK_IDENTITY_CLIENT_SECRET_FILE" not in worker
    assert "PLZK_WORKER_DATABASE_URL_FILE" not in api
    for service in ("schema-prepare", "schema-finish"):
        assert set(payload[service]["environment"]) == {"PLZK_SCHEMA_DATABASE_URL_FILE"}
    for secret in projection.secrets:
        assert secret.path.stat().st_mode & 0o077 == 0


def test_release_topology_keeps_worker_and_owner_off_public_ingress():
    from plazia_tooling.release.remote_compose import ReleaseRemoteComposeArtifact

    topology = yaml.safe_load((ROOT / "ops/containers/compose.release.yaml").read_text())
    services = topology["services"]
    assert set(services["api"]["networks"]) == {"postgres", "plazia-edge", "plazia-services"}
    assert set(services["activation-email"]["networks"]) == {
        "postgres",
        "plazia-services",
        "plazia-pki",
        "egress",
    }
    assert topology["networks"]["plazia-pki"]["name"].startswith("${PLZ_PKI_NETWORK:?")
    for name in ("schema-prepare", "schema-migrate", "schema-finish"):
        assert services[name]["networks"] == ["postgres"]
    worker = services["activation-email"]["environment"]
    for signal in ("LOGS", "METRICS", "TRACES"):
        selector = f"PLZK_TELEMETRY_OTLP_{signal}_ENDPOINT"
        endpoint = "${" + selector + ":-}"
        assert services["api"]["environment"][selector] == endpoint
        assert worker[f"PLZK_WORKER_TELEMETRY_OTLP_{signal}_ENDPOINT"] == endpoint
    assert set(worker) == {
        "PLZK_WORKER_TELEMETRY_OTLP_LOGS_ENDPOINT",
        "PLZK_WORKER_TELEMETRY_OTLP_METRICS_ENDPOINT",
        "PLZK_WORKER_TELEMETRY_OTLP_TRACES_ENDPOINT",
        "PLZ_PKI_CA_URL",
        "PLZ_PKI_ROOT_FINGERPRINT",
        "PLZK_IDENTITY_ISSUER",
        "PLZK_WORKER_DELIVERY_ORIGIN",
        "PLZK_WORKER_DELIVERY_AUDIENCE",
        "PLZK_WORKER_DELIVERY_BUSINESS_ID",
        "PLZK_WORKER_DELIVERY_ORGANIZATION_ID",
        "PLZK_WORKER_DELIVERY_SENDER",
        "PLZK_WORKER_DELIVERY_CLIENT_ID",
    }
    assert all(value["external"] for value in topology["networks"].values())
    base = yaml.safe_load((ROOT / "ops/containers/compose.yaml").read_text())
    migration = base["services"]["schema-migrate"]
    assert "secrets" not in migration
    assert migration["environment"]["FLYWAY_CONFIG_FILES"].endswith(
        ",/run/plazia/secrets/plzk_flyway_user.toml"
    )
    assert base["services"]["api"]["healthcheck"]["test"][-1] == "/readyz"
    reader = base["services"]["delivery-reader"]
    assert reader["command"] == ["python", "-m", "worker.run", "--read-events"]
    assert reader["scale"] == 1
    assert services["delivery-reader"] == services["activation-email"]
    job = base["services"]["activation-email"]
    assert job["healthcheck"]["disable"]
    assert job["scale"] == 0 and job["restart"] == "no"
    assert "ports" not in base["services"]["api"]
    assert (
        base["services"]["api"]["depends_on"]["schema-finish"]["condition"]
        == "service_completed_successfully"
    )
    remote = ReleaseConfig.from_repo(ROOT).resolve(
        environment="preview", destination="remote", env={}
    )
    assert remote.release.values["stack"]["env"]["PLZK_FLYWAY_PROJECT"] == "./flyway"
    assert "${PLZ_PKI_NETWORK}" in remote.release.values["stack"]["networks"]
    assert "${PLZ_RELEASE_POOL_EGRESS_NETWORK}" in remote.release.values["stack"]["networks"]
    (artifact,) = ReleaseRemoteComposeArtifact.from_sequence(
        remote.release.values["artifacts"], env={}, deploy_dir="/retained/links", label="Links SQL"
    )
    assert artifact.target == "/retained/links/flyway"
    assert artifact.source_path(ROOT).joinpath("migrations/V2__pool_management.sql").is_file()


@pytest.mark.parametrize("unit", ["", "runtime"])
@pytest.mark.parametrize("environment", ["mvp", "preview"])
def test_release_captures_activation_and_retention(environment, unit):
    from plazia_tooling.release.hooks import ReleaseHookExecution
    from plazia_tooling.release.hooks.command import ReleaseHookCommand

    selected = ReleaseConfig.from_repo(ROOT).resolve(environment=environment, destination="remote")
    image = "example.invalid/links@sha256:" + "a" * 64
    jobs = ReleaseHookCommand.capture(
        repo_root=ROOT,
        selection=selected,
        environment={"PLZK_IMAGE": image, "PLZK_SCHEMA_DATABASE_ID": "fixture-links-db"},
        unit=unit,
        operations=True,
    )
    assert jobs is not None
    assert {job.name for job in jobs} == {
        name
        for name, _, config in ReleaseHookExecution.configs(
            selected.release, unit=unit, section="operations"
        )
        if config["scheduled"]
    }
    assert {job.name: job.arguments for job in jobs} == {
        "links-activation-email": ("python", "-m", "worker.run"),
        "links-subscription-cleanup": ("python", "-m", "worker.run", "--cleanup"),
    }
    assert {job.name: job.scheduled for job in jobs} == {
        "links-activation-email": "@every 2m",
        "links-subscription-cleanup": "@daily",
    }
    assert all(ReleaseHookCommand.from_payload(job.to_payload()) == job for job in jobs)
    assert all(job.service == "activation-email" and job.inputs["image"] == image for job in jobs)


def test_release_runtime_toml_loads_for_the_worker(monkeypatch, tmp_path):
    config = tmp_path / "links.toml"
    config.write_bytes((ROOT / "ops/containers/config/runtime.toml").read_bytes())
    config.chmod(0o600)
    monkeypatch.setenv("PLZK_CONFIG_FILE", str(config))

    assert PublicSettings().machine_issuers == ()


@pytest.mark.parametrize("environment", ("blue", "preview", "mvp", "green"))
def test_preview_enables_local_and_remote_links(environment):
    config = ReleaseConfig.from_repo(ROOT)
    remote = config.resolve(environment=environment, destination="remote")
    assert remote.enabled
    assert remote.target.name == "remote"
    assert remote.target.values["deploy_dir"] == "/var/tmp/plazia"
    assert config.resolve(environment=environment, destination="local").enabled
    dependencies = DependencyCatalog.from_repo(ROOT).for_plan(environment, DependencyPhase.BEFORE)
    (sessions,) = (dependency for dependency in dependencies if dependency.name == "sessions")
    assert sessions.outputs["PLZ_PKI_NETWORK"] == "PLZ_PKI_NETWORK"
    assert sessions.outputs["PLZ_RELEASE_POOL_EGRESS_NETWORK"] == "PLZ_RELEASE_POOL_EGRESS_NETWORK"
    (identity,) = (dependency for dependency in dependencies if dependency.name == "identity")
    assert not identity.lifecycle
    assert identity.secret_outputs["PLZK_OPENFGA_MODEL_ID"] == "PLZI_AUTHZ_MODEL_ID"
    assert "PLZK_OPENFGA_MODEL_ID" in remote.required_secrets
    steps = remote.release.values["stack"]["up"]["steps"]
    assert all(step["kind"] != "secrets_ensure" for step in steps)


@pytest.mark.parametrize("environment", ["mvp", "preview"])
def test_release_projects_the_registered_worker_into_remote_compose(environment):
    from plazia_tooling.release.plans import ReleaseExpansion

    selected = ReleaseConfig.from_repo(ROOT).resolve(environment=environment, destination="remote")
    values = selected.release.values
    assert not any(key.startswith("PLZK_WORKER_DELIVERY_") for key in values["stack"]["env"])
    outputs = {
        "PLZK_WORKER_DELIVERY_BUSINESS_ID": "business",
        "PLZK_WORKER_DELIVERY_ORGANIZATION_ID": "organization",
        "PLZK_WORKER_DELIVERY_CLIENT_ID": "client",
    }
    projected = ReleaseExpansion.string_mapping(
        values["remote"]["env"], env=outputs, label="Links remote environment"
    )
    assert outputs.items() <= projected.items()
    assert "PLZK_WORKER_DELIVERY_CLIENT_SECRET" not in projected
    assert "PLZK_WORKER_DELIVERY_DPOP_PRIVATE_JWK" not in projected


@pytest.mark.parametrize("database_id", ("links-a", "links-b"))
def test_links_credentials_are_scoped_to_the_admitted_database(database_id):
    provider = LinksEnvironment(
        ROOT, {"PLZK_SCHEMA_DATABASE_ID": database_id}, plan_environment="preview"
    )
    assert provider.generated_secret_scope() == database_id


async def test_private_binding_rejects_operator_approval():
    with pytest.raises(ToolConfigError, match="admitted organization workload"):
        await PrivateClientHook().execute(
            repo_root=ROOT,
            execution=ReleaseHookExecution("up", HookExecutionPhase.BEFORE_UP),
            environment={"PLZI_APPROVED_WORKLOAD": "untrusted"},
            config={},
        )
