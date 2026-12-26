"""The composition root binds application intent handlers to shared dispatch/UoW."""

import hashlib
import json
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import asdict, dataclass
from typing import Any, Protocol, cast

from dependency_injector import containers, providers
from shared_identity import OrganizationId
from shared_messaging import InProcessCommandBus, InProcessQueryBus
from shared_messaging.command_bus import CommandEnvelope, CommandHandlerResolver
from shared_messaging.invocation import Invocation
from shared_messaging.query_bus import QueryEnvelope
from shared_messaging.unit_of_work import CommandUnitOfWorkFactory
from shared_observability.telemetry import TelemetryService

from app.contexts.access.application.authorization import (
    AuthorizationAttempt,
    OrganizationAuthority,
)
from app.contexts.access.application.commands.bind_organization.handler import (
    BindOrganizationHandler,
)
from app.contexts.access.application.commands.disable_organization.handler import (
    DisableOrganizationHandler,
)
from app.contexts.access.application.queries.resolve_organization.handler import (
    ResolveOrganizationHandler,
)
from app.contexts.access.application.queries.resolve_organization.query import (
    ResolveOrganizationQuery,
)
from app.contexts.access.contracts import (
    BindOrganizationCommand,
    DisableOrganizationCommand,
    Principal,
)
from app.contexts.links.application.commands.create_link.command import CreateLinkCommand
from app.contexts.links.application.commands.create_link.handler import CreateLinkHandler
from app.contexts.links.application.commands.create_pixel.command import CreatePixelCommand
from app.contexts.links.application.commands.create_pixel.handler import CreatePixelHandler
from app.contexts.links.application.commands.delete_link.command import DeleteLinkCommand
from app.contexts.links.application.commands.delete_link.handler import DeleteLinkHandler
from app.contexts.links.application.commands.delete_links.command import DeleteLinksCommand
from app.contexts.links.application.commands.delete_links.handler import DeleteLinksHandler
from app.contexts.links.application.commands.delete_pixel.command import DeletePixelCommand
from app.contexts.links.application.commands.delete_pixel.handler import DeletePixelHandler
from app.contexts.links.application.commands.delete_pool.command import DeletePoolCommand
from app.contexts.links.application.commands.delete_pool.handler import DeletePoolHandler
from app.contexts.links.application.commands.record_pixel_request.command import (
    RecordPixelRequestCommand,
)
from app.contexts.links.application.commands.record_pixel_request.handler import (
    RecordPixelRequestHandler,
)
from app.contexts.links.application.commands.record_visit.command import RecordVisitCommand
from app.contexts.links.application.commands.record_visit.handler import RecordVisitHandler
from app.contexts.links.application.commands.rename_pool.command import RenamePoolCommand
from app.contexts.links.application.commands.rename_pool.handler import RenamePoolHandler
from app.contexts.links.application.commands.reserve_pool.command import ReservePoolCommand
from app.contexts.links.application.commands.reserve_pool.handler import ReservePoolHandler
from app.contexts.links.application.commands.subscribe_link.command import SubscribeLinkCommand
from app.contexts.links.application.commands.subscribe_link.handler import SubscribeLinkHandler
from app.contexts.links.application.commands.update_link.command import UpdateLinkCommand
from app.contexts.links.application.commands.update_link.handler import UpdateLinkHandler
from app.contexts.links.application.dto.links import CommandResultDto, LinkDto, PoolDto
from app.contexts.links.application.queries.get_link.handler import GetLinkHandler
from app.contexts.links.application.queries.get_link.query import GetLinkQuery
from app.contexts.links.application.queries.get_pixel.handler import GetPixelHandler
from app.contexts.links.application.queries.get_pixel.query import GetPixelQuery
from app.contexts.links.application.queries.get_pool.handler import GetPoolHandler
from app.contexts.links.application.queries.get_pool.query import GetPoolQuery
from app.contexts.links.application.queries.get_statistics.handler import GetStatisticsHandler
from app.contexts.links.application.queries.get_statistics.query import GetStatisticsQuery
from app.contexts.links.application.queries.list_links.handler import ListLinksHandler
from app.contexts.links.application.queries.list_links.query import ListLinksQuery
from app.contexts.links.application.queries.list_pixels.handler import ListPixelsHandler
from app.contexts.links.application.queries.list_pixels.query import ListPixelsQuery
from app.contexts.links.application.queries.list_pools.handler import ListPoolsHandler
from app.contexts.links.application.queries.list_pools.query import ListPoolsQuery
from app.contexts.links.application.queries.resolve_link.handler import ResolveLinkHandler
from app.contexts.links.application.queries.resolve_link.query import ResolveLinkQuery
from app.contexts.links.application.queries.resolve_pixel.handler import ResolvePixelHandler
from app.contexts.links.application.queries.resolve_pixel.query import ResolvePixelQuery
from app.contexts.links.domain.link import Entropy, InvalidLinkError, Visibility
from app.kernel.ids import receipt_text
from app.platform.database import PostgresDatabase, PostgresUowFactory, Scope
from app.platform.settings import OwnerSettings


class Database(Protocol):
    def scope(
        self,
        organization_id: OrganizationId | None = None,
        *,
        readonly: bool = True,
        actor: Principal | None = None,
    ) -> AbstractAsyncContextManager[Scope]: ...


COMMANDS = {
    CreatePixelCommand: CreatePixelHandler,
    DeletePixelCommand: DeletePixelHandler,
    RecordPixelRequestCommand: RecordPixelRequestHandler,
    RecordVisitCommand: RecordVisitHandler,
    CreateLinkCommand: CreateLinkHandler,
    UpdateLinkCommand: UpdateLinkHandler,
    DeleteLinkCommand: DeleteLinkHandler,
    DeleteLinksCommand: DeleteLinksHandler,
    DeletePoolCommand: DeletePoolHandler,
    RenamePoolCommand: RenamePoolHandler,
    ReservePoolCommand: ReservePoolHandler,
    SubscribeLinkCommand: SubscribeLinkHandler,
}
QUERIES = {
    GetPixelQuery: GetPixelHandler,
    ListPixelsQuery: ListPixelsHandler,
    ResolvePixelQuery: ResolvePixelHandler,
    GetStatisticsQuery: GetStatisticsHandler,
    GetLinkQuery: GetLinkHandler,
    GetPoolQuery: GetPoolHandler,
    ListLinksQuery: ListLinksHandler,
    ListPoolsQuery: ListPoolsHandler,
    ResolveLinkQuery: ResolveLinkHandler,
    ResolveOrganizationQuery: ResolveOrganizationHandler,
}
PERMISSIONS = {
    CreatePixelCommand: "pixels:create",
    DeletePixelCommand: "pixels:delete",
    GetPixelQuery: "pixels:read",
    ListPixelsQuery: "pixels:read",
    GetStatisticsQuery: "statistics:read",
    CreateLinkCommand: "links:create",
    UpdateLinkCommand: "links:update",
    DeleteLinkCommand: "links:delete",
    DeleteLinksCommand: "links:delete",
    DeletePoolCommand: "pools:delete",
    RenamePoolCommand: "pools:update",
    ReservePoolCommand: "pools:create",
    GetLinkQuery: "links:read",
    GetPoolQuery: "pools:read",
    ListLinksQuery: "links:read",
    ListPoolsQuery: "pools:read",
    ResolveOrganizationQuery: "links:read",
}


@dataclass(frozen=True, slots=True)
class ScopedQueryHandler:
    database: Database
    kind: type[Any]

    async def execute(self, query: object, *, context: Invocation | None = None) -> Any:
        actor = getattr(query, "actor", None)
        async with self.database.scope(
            actor.organization_id if isinstance(actor, Principal) else None,
            actor=actor if isinstance(actor, Principal) else None,
        ) as scope:
            return await Container.handler(self.kind, scope).execute(query, context=context)


@dataclass(frozen=True, slots=True)
class ScopedCommandHandler:
    kind: type[Any]
    scope: Scope
    telemetry: TelemetryService | None = None

    async def execute(self, command: Any, *, context: Invocation) -> Any:
        # Binding revocation and capabilities apply to replay as well as first execution.
        organization = await self.scope.access.require(
            command.actor, cast(Any, PERMISSIONS[type(command)])
        )
        key = context.operation_context.idempotency_key
        if not key:
            raise ValueError("Mutation requires an idempotency key")
        payload = asdict(command)
        del payload["actor"]
        fingerprint = hashlib.sha256(
            json.dumps(
                payload,
                sort_keys=True,
                default=lambda value: (
                    sorted(value) if isinstance(value, (set, frozenset)) else receipt_text(value)
                ),
            ).encode()
        ).hexdigest()
        action = type(command).__name__
        saved = await self.scope.links.replay(command.actor, action, key, fingerprint)
        if saved is not None:
            if command.actor.client_id in organization.private_clients and isinstance(
                saved.value, (LinkDto, PoolDto)
            ):
                if (
                    saved.value.entropy not in (Entropy.high, Entropy.human)
                    or saved.value.visibility != Visibility.client_private
                ):
                    raise InvalidLinkError("Earlier receipt does not satisfy private client policy")
            return saved
        result = await Container.handler(self.kind, self.scope, self.telemetry).execute(
            command, context=context
        )
        await self.scope.links.remember(command.actor, action, key, result)
        return CommandResultDto(result)


class Container(containers.DeclarativeContainer):
    database: providers.Dependency[Database] = providers.Dependency()
    uow_factory: providers.Dependency[CommandUnitOfWorkFactory] = providers.Dependency()
    authority: providers.Dependency[OrganizationAuthority] = providers.Dependency()

    @staticmethod
    def handler(kind: type[Any], scope: Scope, telemetry: TelemetryService | None = None) -> Any:
        if kind in {ResolvePixelHandler, RecordPixelRequestHandler}:
            return kind(scope.pixels)
        if kind in {CreatePixelHandler, DeletePixelHandler}:
            return kind(scope.pixels, scope.access, scope.links)
        if kind in {GetPixelHandler, ListPixelsHandler}:
            return kind(scope.pixels, scope.access)
        if kind is ResolveOrganizationHandler:
            return kind(scope.access)
        if kind in {SubscribeLinkHandler, ResolveLinkHandler, RecordVisitHandler}:
            return kind(scope.links)
        if kind is UpdateLinkHandler:
            return kind(scope.links, scope.access, telemetry)
        return kind(scope.links, scope.access)

    @staticmethod
    @asynccontextmanager
    async def operator() -> AsyncIterator[InProcessCommandBus[Any]]:
        """Owner-only dispatch and resource lifetime; never part of API composition."""
        database = PostgresDatabase(OwnerSettings().database_url.get_secret_value(), pooled=False)
        try:
            yield InProcessCommandBus(
                handlers={
                    BindOrganizationCommand: lambda uow: BindOrganizationHandler(
                        uow.scope.organizations
                    ),
                    DisableOrganizationCommand: lambda uow: DisableOrganizationHandler(
                        uow.scope.organizations
                    ),
                },
                unit_of_work_factory=PostgresUowFactory(database),
            )
        finally:
            await database.close()

    @classmethod
    def buses(
        cls,
        database: Database,
        uow_factory: CommandUnitOfWorkFactory,
        authority: OrganizationAuthority,
        telemetry: TelemetryService | None = None,
    ) -> tuple[InProcessCommandBus[Any], InProcessQueryBus]:
        container = cls(database=database, uow_factory=uow_factory, authority=authority)

        async def authorize(envelope: CommandEnvelope | QueryEnvelope[Any]) -> None:
            intent = envelope.command if isinstance(envelope, CommandEnvelope) else envelope.query
            await container.authority().require(
                AuthorizationAttempt(
                    getattr(intent, "actor"), cast(Any, PERMISSIONS[type(intent)]), envelope.context
                )
            )

        def command_resolver(intent: type[Any], kind: type[Any]) -> CommandHandlerResolver:
            return lambda uow: (
                ScopedCommandHandler(kind, cast(Scope, uow.scope), telemetry)
                if intent in PERMISSIONS
                else cls.handler(kind, cast(Scope, uow.scope))
            )

        command_bus: InProcessCommandBus[Any] = InProcessCommandBus(
            handlers={intent: command_resolver(intent, kind) for intent, kind in COMMANDS.items()},
            unit_of_work_factory=container.uow_factory(),
            authorizers={intent: authorize for intent in COMMANDS if intent in PERMISSIONS},
        )

        def query_resolver(kind: type[Any]) -> Callable[[QueryEnvelope[Any]], ScopedQueryHandler]:
            def resolve(envelope: QueryEnvelope[Any]) -> ScopedQueryHandler:
                return ScopedQueryHandler(container.database(), kind)

            return resolve

        query_bus = InProcessQueryBus(
            handlers={intent: query_resolver(kind) for intent, kind in QUERIES.items()},
            authorizers={intent: authorize for intent in QUERIES if intent in PERMISSIONS},
        )
        return command_bus, query_bus
