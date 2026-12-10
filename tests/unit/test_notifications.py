import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid7

import pytest
from plazia_authlib.authn.auth import JoseDpopKey
from shared_delivery.channels import BeneficiaryRequest
from shared_delivery.ids import DeliveryConsumerId
from shared_delivery.messages import MessageReceiptResponse
from shared_identity import BusinessId

from app.contexts.links.adapters.repositories.sql.notifications import PostgresDeliveryQueue
from app.contexts.links.application.dto.notification import EmailJobDto
from app.contexts.links.application.workflows.notifications import ActivationEmailsWorkflow

NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)


def postgres_queue(url="postgresql://worker"):
    return PostgresDeliveryQueue(
        url,
        beneficiary=BeneficiaryRequest(business_id=str(BusinessId.new())),
        sender="links@example.test",
        origin="https://links.example",
    )


def job(attempts=1, parent=None):
    repository, identifier = postgres_queue(), uuid7()
    return EmailJobDto(
        identifier,
        repository._intent(identifier, "private@example.com", "private-code", NOW),
        attempts,
        parent,
    )


def receipt(job):
    return MessageReceiptResponse(
        message_id="message",
        request_ref=job.intent.request_ref,
        created_at=NOW,
        expires_at=job.intent.expires_at,
        estimated_arrival_ms=0,
        retry_after_ms=0,
    )


async def test_admission_binds_id_but_does_not_set_sent():
    work = job()
    queue = AsyncMock()
    queue.claim.return_value = work
    client = AsyncMock()
    client.submit_delivery.return_value = receipt(work)
    assert await ActivationEmailsWorkflow(queue, client).run_once()
    client.submit_delivery.assert_awaited_once_with(
        work.intent, idempotency_key=work.intent.request_ref
    )
    queue.bind_delivery.assert_awaited_once_with(work, "message")
    assert "https://links.example/private-code" in work.intent.text_body
    assert work.intent.html_body is None


async def test_cancelled_and_lost_response_do_not_bind_the_queued_intent():
    work = job()
    queue = AsyncMock()
    queue.claim.return_value = work
    client = AsyncMock()
    client.submit_delivery.side_effect = [
        asyncio.CancelledError(),
        OSError("lost response"),
        receipt(work),
    ]
    workflow = ActivationEmailsWorkflow(queue, client)
    with pytest.raises(asyncio.CancelledError):
        await workflow.run_once()
    assert await workflow.run_once()
    queue.bind_delivery.assert_not_awaited()
    assert await workflow.run_once()
    assert (
        len(set(call.kwargs["idempotency_key"] for call in client.submit_delivery.await_args_list))
        == 1
    )
    assert all(call.args[0] == work.intent for call in client.submit_delivery.await_args_list)
    queue.bind_delivery.assert_awaited_once_with(work, "message")


async def test_empty_queue_does_no_delivery_io():
    queue, client = AsyncMock(), AsyncMock()
    queue.claim.return_value = None
    assert not await ActivationEmailsWorkflow(queue, client).run_once()
    client.submit_delivery.assert_not_awaited()


@pytest.mark.parametrize("prepared", [False, True])
async def test_queue_commits_private_intent_before_returning_claim(monkeypatch, prepared):
    from app.contexts.links.adapters.repositories.sql import notifications

    repository, original = postgres_queue(), job()
    conn, cursor = AsyncMock(), AsyncMock()
    transaction_states = []

    @asynccontextmanager
    async def transaction():
        transaction_states.append("begin")
        yield
        transaction_states.append("commit")

    conn.transaction = transaction
    payload = original.intent.model_dump(mode="json") if prepared else None
    cursor.fetchone.return_value = (
        original.id,
        "updated@example.test",
        "changed",
        3,
        None,
        None,
        payload,
        NOW,
    )
    conn.execute.return_value = cursor

    @asynccontextmanager
    async def connection(url):
        yield conn

    monkeypatch.setattr(notifications.PostgresConnectionContext, "open", connection)

    claimed = await repository.claim()
    assert claimed.attempts == 4
    assert transaction_states == ["begin", "commit"]
    assert conn.execute.await_args.args[1][-1] == original.id
    assert "SET attempts=attempts+1, delivery_intent" in conn.execute.await_args.args[0]
    assert (
        claimed.intent == original.intent
        if prepared
        else claimed.intent.recipient == "updated@example.test"
    )
    await repository.cleanup()


@pytest.mark.parametrize("flush_failure", [False, True])
async def test_worker_failures_retry_without_exposing_recipient(monkeypatch, caplog, flush_failure):
    import worker.run as worker

    configured = worker.WorkerSettings(
        database_url="postgresql://worker",
        delivery_origin="https://delivery.example",
        delivery_consumer_id=str(DeliveryConsumerId.new()),
        delivery_business_id=str(BusinessId.new()),
        delivery_sender="links@example.test",
        delivery_client_id="links",
        delivery_client_secret="fixture",
        delivery_dpop_private_jwk=json.dumps(JoseDpopKey.generate().private_jwk()),
    )
    public = worker.PublicSettings(
        public_base_url="https://links.example", issuer="https://id.example"
    )
    monkeypatch.setattr(worker, "SchemaAuthority", Mock())
    monkeypatch.setattr(worker, "PostgresEventInbox", lambda *args, **kwargs: AsyncMock())
    workflow = AsyncMock()
    workflow.run_once.side_effect = [OSError("subscriber@example.com"), False]
    monkeypatch.setattr(worker, "ActivationEmailsWorkflow", lambda *args: workflow)
    telemetry = Mock()
    if flush_failure:
        telemetry.force_flush.side_effect = OSError()
    monkeypatch.setattr(worker, "build_telemetry", lambda *args: telemetry)
    monkeypatch.setattr(worker, "PostgresDeliveryQueue", lambda *args, **kwargs: AsyncMock())
    monkeypatch.setattr(worker.WorkerRuntime, "read_events", AsyncMock())
    monkeypatch.setattr(
        worker.asyncio, "sleep", AsyncMock(side_effect=[None, asyncio.CancelledError])
    )
    with pytest.raises(OSError if flush_failure else asyncio.CancelledError):
        await worker.WorkerRuntime(configured, public).run()
    assert workflow.run_once.await_count == 2
    telemetry.force_flush.assert_called_once_with()
    telemetry.shutdown.assert_called_once_with()
    assert "subscriber@example.com" not in caplog.text
