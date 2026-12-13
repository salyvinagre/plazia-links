import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock
from uuid import uuid7

import pytest

from app.contexts.links.adapters.repositories.sql.notifications import PostgresDeliveryQueue
from app.contexts.links.application.dto.notification import EmailJobDto
from app.contexts.links.application.workflows.notifications import ActivationEmailsWorkflow
from worker.run import WorkerRuntime


class Lease:
    def __init__(self, job):
        self.job = job
        self.complete = AsyncMock()
        self.fail = AsyncMock()


class Queue:
    def __init__(self, lease):
        self.lease = lease
        self.rollback = False

    @asynccontextmanager
    async def claim(self):
        try:
            yield self.lease
        except BaseException:
            self.rollback = True
            raise


@pytest.mark.parametrize(
    ("language", "subject"), [("es", "Tu enlace está listo"), ("en", "Your link is ready")]
)
async def test_success_and_failure_are_acknowledged_only_after_transport(language, subject):
    lease = Lease(EmailJobDto(uuid7(), "subscriber@example.com", "reserved", 0, language=language))
    queue = Queue(lease)
    smtp = AsyncMock()
    workflow = ActivationEmailsWorkflow(queue, smtp, "https://links.example")
    assert await workflow.run_once()
    lease.complete.assert_awaited_once()
    lease.fail.assert_not_awaited()
    payload = smtp.send.await_args.args[0]
    assert payload.variables["short_url"] == "https://links.example/reserved"
    assert payload.subject == subject
    assert (
        payload.text_body.count("https://") == 1
        and payload.variables["short_url"] in payload.text_body
    )
    assert payload.recipient == "subscriber@example.com" and payload.html_body is None
    lease.complete.reset_mock()
    smtp.send.side_effect = OSError("temporary")
    assert await workflow.run_once()
    lease.fail.assert_awaited_once()
    lease.complete.assert_not_awaited()


async def test_cancelled_delivery_rolls_back_the_claim():
    lease = Lease(EmailJobDto(uuid7(), "subscriber@example.com", "reserved", 0))
    queue = Queue(lease)
    smtp = AsyncMock()
    smtp.send.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await ActivationEmailsWorkflow(queue, smtp, "https://links.example").run_once()
    assert queue.rollback
    lease.complete.assert_not_awaited()
    lease.fail.assert_not_awaited()


async def test_empty_queue_does_no_io():
    smtp = AsyncMock()
    assert not await ActivationEmailsWorkflow(
        Queue(Lease(None)), smtp, "https://links.example"
    ).run_once()
    smtp.send.assert_not_awaited()


@pytest.mark.parametrize("row", [None, (uuid7(), "subscriber@example.com", "code123", 3)])
async def test_queue_maps_private_driver_rows_and_updates_only_claimed_job(monkeypatch, row):
    from app.contexts.links.adapters.repositories.sql import notifications

    conn = AsyncMock()

    @asynccontextmanager
    async def transaction():
        yield

    conn.transaction = transaction
    cursor = AsyncMock()
    cursor.fetchone.return_value = row
    conn.execute.return_value = cursor

    @asynccontextmanager
    async def connection(url):
        yield conn

    monkeypatch.setattr(notifications.PostgresConnectionContext, "open", connection)
    queue = PostgresDeliveryQueue("postgresql://worker")
    async with queue.claim() as lease:
        if row:
            assert lease.job.email == row[1] and lease.job.attempts == 3
            await lease.complete()
            await lease.fail()
            assert all(call.args[1] == (row[0],) for call in conn.execute.await_args_list[1:])
        else:
            await lease.complete()
            await lease.fail()
            assert conn.execute.await_count == 1
    await queue.cleanup()


def test_smtp_security_modes_are_mutually_exclusive():
    from app.platform.settings import WorkerSettings

    for security in ("tls", "starttls", "plain"):
        config = WorkerRuntime.transport(WorkerSettings(smtp_security=security))._configuration
        assert config.use_ssl == (security == "tls")
        assert config.starttls == (security == "starttls")


@pytest.mark.parametrize("flush_failure", [False, True])
async def test_job_failure_closes_telemetry_and_can_be_retried(monkeypatch, caplog, flush_failure):
    import worker.run as worker

    configured = worker.WorkerSettings(database_url="postgresql://worker")
    public = worker.PublicSettings(public_base_url="https://links.example")
    monkeypatch.setattr(worker, "SchemaAuthority", Mock())
    workflow = AsyncMock()
    workflow.run_once.side_effect = [OSError("subscriber@example.com"), False]
    monkeypatch.setattr(worker, "ActivationEmailsWorkflow", lambda *args: workflow)
    telemetry = Mock()
    if flush_failure:
        telemetry.force_flush.side_effect = OSError()
    monkeypatch.setattr(worker, "build_telemetry", lambda *args: telemetry)
    monkeypatch.setattr(worker, "PostgresDeliveryQueue", lambda *args: AsyncMock())
    with pytest.raises(OSError):
        await worker.WorkerRuntime(configured, public).run()
    workflow.run_once.assert_awaited_once()
    telemetry.force_flush.assert_called_once_with()
    telemetry.shutdown.assert_called_once_with()
    assert "subscriber@example.com" not in caplog.text


@pytest.mark.parametrize("cleanup", [False, True])
async def test_job_runs_a_bounded_batch_or_retention(monkeypatch, cleanup):
    import worker.run as worker

    monkeypatch.setattr(worker, "SchemaAuthority", Mock())
    monkeypatch.setattr(worker, "build_telemetry", Mock())
    queue = AsyncMock()
    workflow = AsyncMock()
    workflow.run_once.return_value = True
    monkeypatch.setattr(worker, "PostgresDeliveryQueue", lambda *args: queue)
    monkeypatch.setattr(worker, "ActivationEmailsWorkflow", lambda *args: workflow)
    runtime = WorkerRuntime(
        worker.WorkerSettings(database_url="postgresql://worker"),
        worker.PublicSettings(public_base_url="https://links.example"),
    )
    await runtime.run(cleanup=cleanup)
    assert workflow.run_once.await_count == (0 if cleanup else 16)
    assert queue.cleanup.await_count == int(cleanup)


async def test_job_finishes_inflight_attempt_without_claiming_after_deadline(monkeypatch):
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
    monkeypatch.setattr(worker, "PostgresDeliveryQueue", lambda *args: queue)
    monkeypatch.setattr(worker, "ActivationEmailsWorkflow", lambda *args: workflow)
    runtime = WorkerRuntime(
        worker.WorkerSettings(database_url="postgresql://worker"),
        worker.PublicSettings(public_base_url="https://links.example"),
    )

    job = asyncio.create_task(runtime.run())
    await started.wait()
    assert not job.done()
    settled.set()
    await job

    assert attempts == 1
