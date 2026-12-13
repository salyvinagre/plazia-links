from time import perf_counter

from shared_messaging.invocation import Invocation
from shared_observability.telemetry import TelemetryService

from app.contexts.access.contracts import OrganizationAccessPort
from app.contexts.links.application.commands.update_link.command import UpdateLinkCommand
from app.contexts.links.application.dto.links import LinkDto
from app.contexts.links.application.ports.repository import LinkRepository
from app.contexts.links.application.telemetry.signals import ENQUEUE, ENQUEUE_DURATION
from app.contexts.links.domain.link import Entropy, InvalidLinkError, Visibility


class UpdateLinkHandler:
    def __init__(
        self,
        repository: LinkRepository,
        access: OrganizationAccessPort,
        telemetry: TelemetryService | None = None,
    ) -> None:
        self._repository, self._access = repository, access
        self._telemetry = telemetry

    async def execute(self, command: UpdateLinkCommand, *, context: Invocation) -> LinkDto:
        organization = await self._access.require(command.actor, "links:update")
        previous = await self._repository.get(organization.id, command.link_id, lock=True)
        if (
            command.actor.client_id in organization.private_clients
            and "destination_url" in command.patch.fields
            and (
                previous.entropy not in (Entropy.high, Entropy.human)
                or previous.visibility is not Visibility.client_private
            )
        ):
            raise InvalidLinkError("Private client activation requires a private reservation")
        if previous.entropy is Entropy.human and command.patch.destination_url is not None:
            if previous.destination_url not in (None, command.patch.destination_url):
                raise InvalidLinkError("A human-readable reservation cannot be reassigned")
        activating = previous.destination_url is None and "destination_url" in command.patch.fields
        if activating and (
            command.patch.is_active is False
            or (not previous.is_active and command.patch.is_active is not True)
        ):
            raise InvalidLinkError("Enable a reserved link when assigning its destination")
        link = await self._repository.update(organization.id, command.link_id, command.patch)
        if activating:
            started = perf_counter()
            with ENQUEUE.start(self._telemetry, instrumentation_name=__name__):
                await self._repository.ready_subscriptions(organization.id, link.id, context)
            if self._telemetry is not None:
                self._telemetry.metrics.emit(ENQUEUE_DURATION, value=perf_counter() - started)
        await self._repository.audit(organization.id, "update", (link.id,), context)
        return link
