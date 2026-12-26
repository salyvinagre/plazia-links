"""Concurrent durable replay through the real shared command bus and PostgreSQL UoW."""

import asyncio
from dataclasses import replace

import pytest
from shared_identity import ApplicationId, OrganizationId, UserId
from shared_kernel import ActorContext, OperationContext, RequestContext
from shared_kernel.contacts import NormalizedEmail

from app.contexts.access.domain.principal import Principal
from app.contexts.links.contracts import (
    DeleteLinksCommand,
    DeletePoolCommand,
    RenamePoolCommand,
    ReservePoolCommand,
    UpdateLinkCommand,
)
from app.contexts.links.domain.link import IdempotencyConflictError, LinkNotFoundError, LinkPatch
from app.platform.composition import Container
from app.platform.database import PostgresDatabase, PostgresUowFactory
from tests.integration.test_postgres_links import _bind_organization, _cleanup, _ready_emails
from tests.integration.test_postgres_links import postgres_urls as postgres_urls
from tests.support import FixtureAuthority


@pytest.mark.slow
async def test_same_key_concurrency_produces_one_pool_and_original_result(postgres_urls):
    org = OrganizationId.new()
    issuer = "https://identity.example.test"
    database = PostgresDatabase(postgres_urls.app)
    actor = Principal(issuer, UserId.new(), "client", org, frozenset({"pools:create"}), 9999999999)
    context = RequestContext(
        ActorContext(str(actor.subject), "user"),
        OperationContext("req-1", idempotency_key="reserve-1"),
    )
    try:
        await _bind_organization(postgres_urls.owner, issuer, org)
        bus, _ = Container.buses(database, PostgresUowFactory(database), FixtureAuthority())
        command = ReservePoolCommand(actor, 3, "Launch")
        first, second = await asyncio.wait_for(
            asyncio.gather(
                bus.dispatch(command, context=context), bus.dispatch(command, context=context)
            ),
            timeout=5,
        )
        assert first.value == second.value and first.replayed != second.replayed
        async with database.scope(org) as scope:
            assert (await scope.links.pools(org, 1, 10)).total == 1
            assert (await scope.links.list(org, 1, 10)).total == 3
        with pytest.raises(IdempotencyConflictError):
            await bus.dispatch(ReservePoolCommand(actor, 4, "Launch"), context=context)
        later = await bus.dispatch(command, context=context)
        assert later.value == first.value and later.replayed
        application = replace(actor, subject=ApplicationId(uuid=actor.subject.uuid))
        app_context = RequestContext(
            ActorContext(str(application.subject), "application"), context.operation_context
        )
        other = await bus.dispatch(replace(command, actor=application), context=app_context)
        assert not other.replayed and other.value.id != first.value.id
        assert (await bus.dispatch(command, context=context)).value == first.value
    finally:
        await database.close()
        await _cleanup(postgres_urls.owner, (org,))


@pytest.mark.slow
async def test_pool_management_and_bulk_delete_are_tenant_scoped_and_durable(postgres_urls):
    org, foreign = OrganizationId.new(), OrganizationId.new()
    issuer = "https://identity.example.test"
    database = PostgresDatabase(postgres_urls.app)
    actor = Principal(
        issuer,
        UserId.new(),
        "client",
        org,
        frozenset({"pools:create", "pools:update", "pools:delete", "links:update", "links:delete"}),
        9999999999,
    )
    other_actor = Principal(issuer, actor.subject, "client", foreign, actor.scopes, 9999999999)

    def context(key):
        return RequestContext(
            ActorContext(str(actor.subject), "user"),
            OperationContext("request", idempotency_key=key),
        )

    try:
        for id in (org, foreign):
            await _bind_organization(postgres_urls.owner, issuer, id)
        bus, _ = Container.buses(database, PostgresUowFactory(database), FixtureAuthority())
        pool = (
            await bus.dispatch(ReservePoolCommand(actor, 100, "Launch"), context=context("reserve"))
        ).value
        other = (
            await bus.dispatch(ReservePoolCommand(actor, 1, "Keep"), context=context("keep"))
        ).value
        foreign_pool = (
            await bus.dispatch(
                ReservePoolCommand(other_actor, 1, "Foreign"), context=context("foreign")
            )
        ).value
        async with database.scope(org, readonly=False) as scope:
            rows = (await scope.links.list(org, 1, 10, pool.id)).items
            for row in (rows[0], rows[2]):
                await scope.links.subscribe(row.id, NormalizedEmail("one@example.com"))
        async with database.scope(foreign) as scope:
            outsider = (await scope.links.list(foreign, 1, 10, foreign_pool.id)).items[0]
        rename = RenamePoolCommand(actor, pool.id, "Renamed")
        first = await bus.dispatch(rename, context=context("rename"))
        await bus.dispatch(RenamePoolCommand(actor, pool.id, "Later"), context=context("later"))
        replay = await bus.dispatch(rename, context=context("rename"))
        assert first.value == replay.value and replay.replayed
        await bus.dispatch(
            UpdateLinkCommand(
                actor,
                rows[0].id,
                LinkPatch(frozenset({"destination_url"}), "https://example.com/ready"),
            ),
            context=context("activate"),
        )
        assert len(await _ready_emails(postgres_urls.worker, org, rows[0].id)) == 1
        with pytest.raises(LinkNotFoundError):
            await bus.dispatch(
                DeleteLinksCommand(actor, (rows[0].id, outsider.id)),
                context=context("foreign-selection"),
            )
        async with database.scope(org) as scope:
            assert (await scope.links.get_pool(org, pool.id)).size == 100
        with pytest.raises(LinkNotFoundError):
            await bus.dispatch(
                DeleteLinksCommand(actor, (rows[0].id,), other.id), context=context("wrong-pool")
            )
        deletion = DeleteLinksCommand(actor, (rows[0].id, rows[1].id), pool.id)
        await bus.dispatch(deletion, context=context("selection"))
        assert (await bus.dispatch(deletion, context=context("selection"))).replayed
        assert not await _ready_emails(postgres_urls.worker, org, rows[0].id)
        async with database.scope(org) as scope:
            assert (await scope.links.get_pool(org, pool.id)).size == 98
        with pytest.raises(LinkNotFoundError):
            await bus.dispatch(
                DeleteLinksCommand(actor, pool_id=foreign_pool.id, all=True),
                context=context("foreign-all"),
            )
        all_pool = DeleteLinksCommand(actor, pool_id=pool.id, all=True)
        await bus.dispatch(all_pool, context=context("all-pool"))
        assert (await bus.dispatch(all_pool, context=context("all-pool"))).replayed
        await bus.dispatch(all_pool, context=context("empty-pool"))
        async with database.scope(org) as scope:
            assert (await scope.links.get_pool(org, pool.id)).size == 0
        delete_pool = DeletePoolCommand(actor, pool.id)
        await bus.dispatch(delete_pool, context=context("delete-pool"))
        assert (await bus.dispatch(delete_pool, context=context("delete-pool"))).replayed
        async with database.scope(org) as scope:
            with pytest.raises(LinkNotFoundError):
                await scope.links.get_pool(org, pool.id)
            assert (await scope.links.get_pool(org, other.id)).size == 1
            for row in rows:
                with pytest.raises(LinkNotFoundError):
                    await scope.links.public(row.short_code)
        extra = (
            await bus.dispatch(ReservePoolCommand(actor, 100, "More"), context=context("more"))
        ).value
        all_links = DeleteLinksCommand(actor, all=True)
        await bus.dispatch(all_links, context=context("all-org"))
        async with database.scope(org) as scope:
            assert (await scope.links.list(org, 1, 20)).total == 0
            assert (await scope.links.get_pool(org, other.id)).size == 0
            assert (await scope.links.get_pool(org, extra.id)).size == 0
        async with database.scope(foreign) as scope:
            assert (await scope.links.get_pool(foreign, foreign_pool.id)).size == 1
        new = (
            await bus.dispatch(ReservePoolCommand(actor, 1, "New"), context=context("new"))
        ).value
        assert (await bus.dispatch(all_links, context=context("all-org"))).replayed
        async with database.scope(org) as scope:
            assert (await scope.links.get_pool(org, new.id)).size == 1
        from psycopg import AsyncConnection

        async with await AsyncConnection.connect(postgres_urls.owner) as connection:
            assert (
                await (
                    await connection.execute(
                        "SELECT count(*) FROM links.subscriptions WHERE organization_id=%s",
                        (org.uuid,),
                    )
                ).fetchone()
            )[0] == 0
            assert (
                await (
                    await connection.execute(
                        "SELECT count(*) FROM platform.audit_events WHERE organization_id=%s "
                        "AND resource_type='link' AND action='delete'",
                        (org.uuid,),
                    )
                ).fetchone()
            )[0] == 201
    finally:
        await database.close()
        await _cleanup(postgres_urls.owner, (org, foreign))


@pytest.mark.slow
async def test_pixel_replay_survives_capture_and_deletion(postgres_urls):
    from app.contexts.links.contracts import CreatePixelCommand, DeletePixelCommand, PixelDraft

    org = OrganizationId.new()
    issuer = "https://identity.example.test"
    database = PostgresDatabase(postgres_urls.app)
    actor = Principal(
        issuer,
        UserId.new(),
        "client",
        org,
        frozenset({"pixels:create", "pixels:delete"}),
        9999999999,
    )

    def context(key):
        return RequestContext(
            ActorContext(str(actor.subject), "user"),
            OperationContext("pixel-request", idempotency_key=key),
        )

    try:
        await _bind_organization(postgres_urls.owner, issuer, org)
        bus, _ = Container.buses(database, PostgresUowFactory(database), FixtureAuthority())
        create = CreatePixelCommand(actor, PixelDraft("delivery-1842"))
        results = await asyncio.wait_for(
            asyncio.gather(
                bus.dispatch(create, context=context("pixel-create")),
                bus.dispatch(create, context=context("pixel-create")),
            ),
            timeout=5,
        )
        assert results[0].value == results[1].value and results[0].replayed != results[1].replayed
        pixel = results[0].value
        async with database.scope(readonly=False) as scope:
            await scope.pixels.record(pixel.id, pixel.code)
        async with database.scope(org) as scope:
            assert (await scope.pixels.list(org, 1, 20)).total == 1
            assert (await scope.pixels.get(org, pixel.id)).statistics.requests == 1
        replay = await bus.dispatch(create, context=context("pixel-create"))
        assert replay.value == pixel and replay.replayed
        delete = DeletePixelCommand(actor, pixel.id)
        await bus.dispatch(delete, context=context("pixel-delete"))
        assert (await bus.dispatch(delete, context=context("pixel-delete"))).replayed
        assert (await bus.dispatch(create, context=context("pixel-create"))).value == pixel
        async with database.scope(org) as scope:
            assert (await scope.pixels.list(org, 1, 20)).total == 0
        from psycopg import AsyncConnection

        async with await AsyncConnection.connect(postgres_urls.owner) as connection:
            counts = await (
                await connection.execute(
                    "SELECT action,count(*) FROM platform.audit_events "
                    "WHERE organization_id=%s AND resource_type='pixel' GROUP BY action",
                    (org.uuid,),
                )
            ).fetchall()
            assert dict(counts) == {"create": 1, "delete": 1}
    finally:
        await database.close()
        await _cleanup(postgres_urls.owner, (org,))
