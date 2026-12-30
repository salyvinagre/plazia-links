import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid7

import pytest
from plazia_authlib.authn.auth import JoseDpopKey
from shared_delivery.channels import BeneficiaryRequest
from shared_delivery.events import retain_intent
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


def job(attempts=1, parent=None, language="en"):
    repository, identifier = postgres_queue(), uuid7()
    return EmailJobDto(
        identifier,
        repository._intent(identifier, "private@example.com", "private-code", NOW, language),
        attempts,
        parent,
    )


def receipt(job):
    return MessageReceiptResponse(
        message_id="01900000-0000-7000-8000-000000000001",
        request_ref=job.intent.request_ref,
        created_at=NOW,
        expires_at=job.intent.expires_at,
        estimated_arrival_ms=0,
        retry_after_ms=0,
    )


@pytest.mark.parametrize(
    ("language", "subject"), [("es", "Tu enlace está listo"), ("en", "Your link is ready")]
)
async def test_admission_binds_id_but_does_not_set_sent(language, subject):
    work = job(language=language)
    queue = AsyncMock()
    queue.claim.return_value = work
    client = AsyncMock()
    client.submit_delivery.return_value = receipt(work)
    assert await ActivationEmailsWorkflow(queue, client).run_once()
    client.submit_delivery.assert_awaited_once_with(
        work.intent, idempotency_key=work.intent.request_ref
    )
    queue.bind_delivery.assert_awaited_once_with(work, "01900000-0000-7000-8000-000000000001")
    assert work.intent.subject == subject
    assert work.intent.text_body.count("https://") == 1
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
    queue.bind_delivery.assert_awaited_once_with(work, "01900000-0000-7000-8000-000000000001")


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
    payload = retain_intent(original.intent) if prepared else None
    cursor.fetchone.return_value = (
        original.id,
        "updated@example.test",
        "changed",
        3,
        None,
        None,
        payload,
        NOW,
        "es",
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
        and claimed.intent.subject == "Tu enlace está listo"
    )
    await repository.cleanup()


@pytest.fixture
def worker_settings():
    import worker.run as worker

    settings = worker.WorkerSettings(
        database_url="postgresql://worker",
        delivery_origin="https://delivery.example",
        delivery_business_id=str(BusinessId.new()),
        delivery_sender="links@example.test",
        delivery_client_id="links",
        delivery_client_secret="fixture",
        delivery_dpop_private_jwk=json.dumps(JoseDpopKey.generate().private_jwk()),
    )
    return settings, worker.PublicSettings(
        public_base_url="https://links.example", issuer="https://id.example"
    )


@pytest.fixture
def receipts(monkeypatch):
    from worker.run import WorkerRuntime

    reader = AsyncMock()
    monkeypatch.setattr(WorkerRuntime, "_read_events", reader)
    return reader


@pytest.mark.parametrize("flush_failure", [False, True])
async def test_job_failure_closes_telemetry_and_can_be_retried(
    monkeypatch, caplog, flush_failure, worker_settings, receipts
):
    import worker.run as worker

    settings, public = worker_settings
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
    with pytest.raises(OSError):
        await worker.WorkerRuntime(settings, public).run()
    workflow.run_once.assert_awaited_once()
    telemetry.force_flush.assert_called_once_with()
    telemetry.shutdown.assert_called_once_with()
    assert "subscriber@example.com" not in caplog.text


@pytest.mark.parametrize("audience", ["", "https://delivery.example/api/v1"])
async def test_worker_keeps_the_delivery_audience_on_private_transport(
    monkeypatch, worker_settings, audience, receipts
):
    import worker.run as worker

    settings, public = worker_settings
    transport = Mock(return_value=AsyncMock())
    monkeypatch.setattr(worker, "HttpxTextClient", transport)
    settings.delivery_origin = "https://notifications.internal"
    settings.delivery_audience = audience
    client = Mock()
    monkeypatch.setattr(worker.NotificationsClient, "from_identity", client)
    monkeypatch.setattr(worker, "SchemaAuthority", Mock())
    monkeypatch.setattr(worker, "build_telemetry", Mock())
    monkeypatch.setattr(worker, "PostgresDeliveryQueue", Mock(return_value=AsyncMock()))
    workflow = AsyncMock()
    workflow.run_once.return_value = False
    monkeypatch.setattr(worker, "ActivationEmailsWorkflow", Mock(return_value=workflow))
    await worker.WorkerRuntime(settings, public).run()
    assert client.call_args.kwargs["scope"] == "messages:create messages:read"
    trust = transport.call_args.kwargs["verify"]
    assert trust.check_hostname and trust.verify_mode == worker.ssl.CERT_REQUIRED
    assert client.call_args.kwargs["base_url"] == settings.delivery_origin
    assert client.call_args.kwargs["audience"] == (audience or None)


@pytest.mark.parametrize("cleanup", [False, True])
async def test_job_runs_a_bounded_batch_or_retention(
    monkeypatch, cleanup, worker_settings, receipts
):
    import worker.run as worker

    monkeypatch.setattr(worker, "SchemaAuthority", Mock())
    monkeypatch.setattr(worker, "build_telemetry", Mock())
    queue = AsyncMock()
    workflow = AsyncMock()
    workflow.run_once.return_value = True
    monkeypatch.setattr(worker, "PostgresDeliveryQueue", lambda *args, **kwargs: queue)
    monkeypatch.setattr(worker, "ActivationEmailsWorkflow", lambda *args: workflow)
    runtime = worker.WorkerRuntime(*worker_settings)
    await runtime.run(cleanup=cleanup)
    assert workflow.run_once.await_count == (0 if cleanup else 16)
    assert queue.cleanup.await_count == int(cleanup)
    assert receipts.await_count == int(not cleanup)


async def test_job_finishes_inflight_attempt_without_claiming_after_deadline(
    monkeypatch, worker_settings, receipts
):
    import worker.run as worker

    clock = [0.0]
    started = asyncio.Event()
    settled = asyncio.Event()
    attempts = 0

    async def run_once():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            started.set()
            clock[0] = 90.0
            await settled.wait()
        return True

    monkeypatch.setattr(worker, "monotonic", lambda: clock[0], raising=False)
    monkeypatch.setattr(worker, "SchemaAuthority", Mock())
    monkeypatch.setattr(worker, "build_telemetry", Mock())
    queue = AsyncMock()
    workflow = AsyncMock()
    workflow.run_once.side_effect = run_once
    monkeypatch.setattr(worker, "PostgresDeliveryQueue", lambda *args, **kwargs: queue)
    monkeypatch.setattr(worker, "ActivationEmailsWorkflow", lambda *args: workflow)
    runtime = worker.WorkerRuntime(*worker_settings)

    job = asyncio.create_task(runtime.run())
    await started.wait()
    assert not job.done()
    settled.set()
    await job

    assert attempts == 1


@pytest.mark.parametrize("feed_outage", [False, True])
async def test_activation_drains_receipts_even_with_an_empty_queue(
    monkeypatch, worker_settings, feed_outage
):
    import worker.run as worker

    queue, workflow, reader = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(worker, "SchemaAuthority", Mock())
    monkeypatch.setattr(worker, "build_telemetry", Mock())
    monkeypatch.setattr(worker, "PostgresDeliveryQueue", lambda *args, **kwargs: queue)
    monkeypatch.setattr(worker, "ActivationEmailsWorkflow", lambda *args: workflow)
    monkeypatch.setattr(worker, "DeliveryFeedReader", lambda **kwargs: reader)
    delivery = AsyncMock()
    consumer_id = str(DeliveryConsumerId.new())

    async def provision(request, *, idempotency_key):
        assert request.purpose == "links.activation"
        assert request.channel.name == "email"
        assert request.channel.options.sender == "links@example.test"
        assert idempotency_key == "links.activation:links"
        return Mock(purpose=request.purpose, channel=request.channel, consumer_id=consumer_id)

    delivery.provision_installation.side_effect = provision
    client = Mock(return_value=delivery)
    monkeypatch.setattr(worker.NotificationsClient, "from_identity", client)
    inbox = Mock()
    monkeypatch.setattr(worker, "PostgresEventInbox", inbox)
    workflow.run_once.return_value = False
    runtime = worker.WorkerRuntime(*worker_settings)
    if feed_outage:
        reader.catch_up.side_effect = OSError("offline")
        with pytest.raises(OSError, match="offline"):
            await runtime.run()
    else:
        await runtime.run()
    assert {call.kwargs["scope"] for call in client.call_args_list} == {
        "delivery_installations:manage events:read messages:read",
        "messages:create messages:read",
    }
    assert inbox.call_args.kwargs["scope"] == worker.event_partition_key(
        consumer_id, worker_settings[0].delivery_business_id, None
    )
    reader.catch_up.assert_awaited_once()
    reader.follow.assert_not_awaited()
    workflow.run_once.assert_awaited_once()
    queue.cleanup.assert_not_awaited()

    delivery.provision_installation.return_value = Mock(purpose="invalid")
    delivery.provision_installation.side_effect = None
    with pytest.raises(ValueError, match="different activation route"):
        await worker.WorkerRuntime(*worker_settings).run()
    reader.catch_up.assert_awaited_once()
