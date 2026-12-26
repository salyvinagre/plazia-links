"""Worker recovery and competing claims against the actual Flyway-owned schema."""

import asyncio
from datetime import UTC, datetime

import pytest
from shared_delivery.events import (
    MessageProjectionDto,
    MessageStatusChangedPayloadDto,
    event_partition_key,
    restore_payload,
    retain_payload,
)
from shared_delivery.ids import DeliveryConsumerId
from shared_delivery.messages import MessageChannelRequest
from shared_identity import OrganizationId
from shared_kernel.contacts import NormalizedEmail
from shared_messaging import IntegrationEventEnvelope
from shared_persistence import PostgresConnectionContext
from shared_persistence.inbox import PostgresEventInbox

from app.contexts.links.domain.link import LinkPatch, PublicCode
from app.platform.database import PostgresDatabase
from app.platform.persistence.schema import SchemaAuthority, SchemaError
from tests.integration.test_postgres_links import _bind_organization, _cleanup
from tests.integration.test_postgres_links import postgres_urls as postgres_urls
from tests.unit.test_notifications import postgres_queue


@pytest.mark.slow
async def test_claims_recovery_bounded_retries_and_runtime_roles(postgres_urls):
    urls = postgres_urls
    assert SchemaAuthority(urls.app).check(runtime="app").revision == "9"
    assert SchemaAuthority(urls.worker).check(runtime="worker").revision == "9"
    with pytest.raises(SchemaError, match="dedicated role"):
        SchemaAuthority(urls.owner).check(runtime="app")
    org = OrganizationId.new()
    database = PostgresDatabase(urls.app)
    try:
        await _bind_organization(urls.owner, "https://identity.example.test", org)
        async with database.scope(org, readonly=False) as scope:
            pool = await scope.links.reserve(org, "Worker recovery", (PublicCode.generate(),))
            link = (await scope.links.list(org, 1, 20, pool.id)).items[0]
            for email in ("first@example.test", "second@example.test"):
                await scope.links.subscribe(link.id, NormalizedEmail(email))
            await scope.links.update(
                org, link.id, LinkPatch(frozenset({"destination_url"}), "https://example.com/ready")
            )
            await scope.links.ready_subscriptions(org, link.id)
        queue = postgres_queue(urls.worker)
        first, retry = await asyncio.gather(queue.claim(), queue.claim())
        assert first is not None and retry is not None and first.id != retry.id
        assert await queue.claim() is None

        # A concurrent reader can bind acceptance before the submit response is observed.
        business = first.intent.beneficiary.business_id
        consumer = DeliveryConsumerId.new()
        feed_scope = event_partition_key(str(consumer), business, None)
        inbox = PostgresEventInbox(
            urls.worker, retain=retain_payload, restore=restore_payload, scope=feed_scope
        )
        now = datetime.now(UTC)
        fact = MessageStatusChangedPayloadDto(
            consumer_id=str(consumer.uuid),
            business_id=business,
            message=MessageProjectionDto(
                message_id="01900000-0000-7000-8000-000000000001",
                request_ref=first.intent.request_ref,
                channel=MessageChannelRequest.model_validate(first.intent.channel.model_dump()),
                state="accepted",
                revision=3,
                created_at=now,
                updated_at=now,
                accepted_at=now,
                expires_at=first.intent.expires_at,
            ),
        )
        event = IntegrationEventEnvelope.create(
            event_type="delivery.message.status_changed",
            producer="plazia-delivery",
            subject="messages/01900000-0000-7000-8000-000000000001",
            partition_key=feed_scope,
            payload=fact.model_dump(mode="json"),
            occurred_at=now,
        )
        async with PostgresConnectionContext.open(urls.owner) as connection:
            before = await connection.execute(
                "SELECT sent_at FROM platform.activation_emails WHERE id=%s",
                (first.id,),
            )
            assert await before.fetchone() == (None,)
        assert await inbox.receive((event,), checkpoint=(None, "page-one"))
        assert await inbox.apply_one(queue.apply_delivery)
        await queue.bind_delivery(first, "01900000-0000-7000-8000-000000000001")
        with pytest.raises(ValueError, match="conflicts"):
            await queue.bind_delivery(first, "01900000-0000-7000-8000-000000000002")
        async with PostgresConnectionContext.open(urls.owner) as connection:
            after = await connection.execute(
                "SELECT sent_at FROM platform.activation_emails WHERE id=%s",
                (first.id,),
            )
            assert await after.fetchone() == (now,)
            await connection.execute(
                "UPDATE platform.activation_emails SET attempts=4,next_attempt_at=now() "
                "WHERE id=%s",
                (retry.id,),
            )
            await connection.commit()
        recovered = await queue.claim()
        assert recovered is not None and recovered.id == retry.id and recovered.attempts == 5
        assert recovered.intent == retry.intent
        assert await queue.claim() is None
        retry_id = retry.id
        async with database.scope(org, readonly=False) as scope:
            await scope.links.delete(org, link.id)
        async with PostgresConnectionContext.open(urls.worker) as connection:
            count = await (
                await connection.execute(
                    "SELECT count(*) FROM platform.activation_emails WHERE id=%s", (retry_id,)
                )
            ).fetchone()
            assert count == (0,)
    finally:
        await database.close()
        await _cleanup(urls.owner, (org,))


@pytest.mark.slow
async def test_cleanup_retains_recent_terminal_jobs_before_subscription_age(postgres_urls):
    urls = postgres_urls
    org = OrganizationId.new()
    database = PostgresDatabase(urls.app)
    try:
        await _bind_organization(urls.owner, "https://identity.example.test", org)
        async with database.scope(org, readonly=False) as scope:
            pool = await scope.links.reserve(
                org,
                "Subscription retention",
                tuple(PublicCode.generate() for _ in range(4)),
            )
            links = (await scope.links.list(org, 1, 20, pool.id)).items
            emails = (
                "delivered@example.test",
                "recent-dead@example.test",
                "expired-dead@example.test",
                "waiting@example.test",
            )
            for link, email in zip(links, emails, strict=True):
                await scope.links.subscribe(link.id, NormalizedEmail(email))
            for link in links[:-1]:
                await scope.links.update(
                    org,
                    link.id,
                    LinkPatch(frozenset({"destination_url"}), "https://example.com/ready"),
                )
                await scope.links.ready_subscriptions(org, link.id)

        async with PostgresConnectionContext.open(urls.owner) as connection:
            await connection.execute(
                "UPDATE links.subscriptions SET created_at=now()-interval '400 days' "
                "WHERE organization_id=%s",
                (org.uuid,),
            )
            await connection.execute(
                "UPDATE platform.activation_emails j "
                "SET attempts=5,created_at=now()-interval '400 days', "
                "sent_at=CASE WHEN s.email='delivered@example.test' THEN now() END, "
                "next_attempt_at=CASE "
                "WHEN s.email='recent-dead@example.test' THEN now() "
                "WHEN s.email='expired-dead@example.test' THEN now()-interval '31 days' "
                "ELSE j.next_attempt_at END "
                "FROM links.subscriptions s "
                "WHERE j.subscription_id=s.id AND s.organization_id=%s",
                (org.uuid,),
            )
            await connection.commit()
        await postgres_queue(urls.worker).cleanup()

        async with PostgresConnectionContext.open(urls.owner) as connection:
            emails = await (
                await connection.execute(
                    "SELECT email FROM links.subscriptions WHERE organization_id=%s ORDER BY email",
                    (org.uuid,),
                )
            ).fetchall()
        assert emails == [("delivered@example.test",), ("recent-dead@example.test",)]
    finally:
        await database.close()
        await _cleanup(urls.owner, (org,))
