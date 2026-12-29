from shared_messaging.invocation import Invocation

from app.contexts.access.application.commands.bind_organization.command import (
    BindOrganizationCommand,
)
from app.contexts.access.application.ports.organizations import OrganizationRepository


class BindOrganizationHandler:
    def __init__(self, repository: OrganizationRepository) -> None:
        self._repository = repository

    async def execute(self, command: BindOrganizationCommand, *, context: Invocation) -> None:
        await self._repository.bind(
            command.issuer,
            command.organization_id,
            command.name,
            command.private_clients,
            initial=command.initial,
        )
        if command.initial:
            existing = await self._repository.find(command.issuer, command.organization_id)
            if (
                not existing
                or not existing.is_active
                or existing.private_clients != command.private_clients
            ):
                raise ValueError("Organization binding was disabled or changed by its owner")
