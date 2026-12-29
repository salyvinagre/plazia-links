"""Bind Links jobs to the admitted runtime image and database."""

import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from plazia_tooling.config import ToolConfigError
from plazia_tooling.delivery.application.commands.ensure_dependency import DependencyCatalog
from plazia_tooling.release.config import ReleaseConfig, ReleaseSelection
from plazia_tooling.release.hooks import (
    ReleaseHookExecution,
    ReleaseHookProvider,
    ReleaseHookResult,
    register_provider,
)
from plazia_tooling.release.service import ReleaseServiceRunner


@dataclass(frozen=True, slots=True)
class Job(ReleaseHookProvider):
    name: str
    options: tuple[str, ...] = ()
    service = "activation-email"

    @property
    def provider(self) -> str:
        return self.name

    @property
    def arguments(self) -> tuple[str, ...]:
        return ("python", "-m", "worker.run", *self.options)

    def capture_operation(
        self, *, selection: ReleaseSelection, environment: Mapping[str, str], **_: object
    ) -> tuple[dict[str, str], dict[str, str]]:
        return (
            {
                "repository": "salyvinagre/plazia-links",
                "selector": "PLZK_IMAGE",
                "image": environment["PLZK_IMAGE"],
            },
            {
                "environment": selection.environment,
                "database_id": environment["PLZK_SCHEMA_DATABASE_ID"],
            },
        )

    def secret_selectors(self, **_: object) -> tuple[str, ...]:
        return ()

    generated_selectors = secret_selectors

    async def execute(self, **_: object) -> NoReturn:
        raise ValueError("Links jobs run through the release controller.")


class PrivateClientHook:
    provider = "links-private-client"

    def secret_selectors(self, **_: object) -> tuple[str, ...]:
        return ()

    generated_selectors = secret_selectors

    async def execute(
        self,
        *,
        repo_root: Path,
        execution: ReleaseHookExecution,
        environment: Mapping[str, str],
        config: Mapping[str, object],
        **_kwargs: object,
    ) -> ReleaseHookResult:
        if execution.dry_run or execution.action not in {"provision", "up"}:
            return ReleaseHookResult()
        approval = json.loads(execution.transient.get("PLZI_APPROVED_WORKLOAD") or "{}")
        if (
            approval.get("organization_relation") != "links_operator"
            or approval.get("api_id") != environment.get("PLZK_IDENTITY_API_ID")
            or approval.get("audience") != environment.get("PLZK_IDENTITY_AUDIENCE")
            or not execution.deployment
            or approval.get("environment") != execution.deployment.environment
        ):
            raise ToolConfigError("Links requires an admitted organization workload.")
        dependency = DependencyCatalog.from_repo(
            repo_root, source_context=execution.source_context
        ).resolve(str(config["dependency"]))
        owner = ReleaseConfig.from_repo(dependency.repository).resolve(
            environment=execution.deployment.environment,
            destination=execution.deployment.destination,
        )
        authority, deployment = execution.owner(dependency.repository, owner)
        service = "schema-finish"
        projection, release_id, platforms = ReleaseServiceRunner.admitted(
            authority, deployment, service=service, image_selector="PLZK_IMAGE"
        )
        _ = await asyncio.to_thread(
            ReleaseServiceRunner().execute_retained,
            authority,
            projection,
            service=service,
            release_id=release_id,
            identity_labels={},
            platforms=platforms,
            ephemeral=True,
            command=(
                "bind-organization",
                approval["organization_id"],
                "--initial",
                "--name",
                approval["application"],
                "--issuer",
                "https://" + approval["domain"],
                "--private-client",
                approval["client_id"],
            ),
        )
        return ReleaseHookResult()


register_provider(PrivateClientHook())
register_provider(Job("links-activation-email"))
register_provider(Job("links-subscription-cleanup", ("--cleanup",)))
