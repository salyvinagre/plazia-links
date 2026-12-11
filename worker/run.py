"""Run Links admission and receipt work independently of the HTTP API."""

import asyncio
import json
from contextlib import suppress
from time import monotonic

from plazia_authlib.authn.transport import IdentityHttpTransport
from shared_delivery.channels import BeneficiaryRequest
from shared_delivery.events import event_partition_key
from shared_http.httpx import HttpxClient, HttpxTextClient
from shared_identity import BusinessId, OrganizationId
from shared_notifications import NotificationsClient, NotificationsFeedError
from shared_notifications.feed import DeliveryFeedReader
from shared_persistence.inbox import PostgresEventInbox

from app.contexts.links.adapters.repositories.sql.notifications import PostgresDeliveryQueue
from app.contexts.links.application.workflows.notifications import ActivationEmailsWorkflow
from app.platform.logging import get_logger, setup_logging
from app.platform.persistence.schema import SchemaAuthority
from app.platform.settings import PublicSettings, WorkerSettings
from app.platform.telemetry import build_telemetry


class WorkerRuntime:
    """Compose the existing activation queue with a least-privilege Delivery client."""

    def __init__(self, settings: WorkerSettings, origin: PublicSettings) -> None:
        setup_logging()
        settings.validate_runtime()
        production = settings.environment in {"production", "prod"}
        origin.validate_public_origin(production=production)
        origin.validate_endpoints((origin.issuer, settings.delivery_origin), production=production)
        url = settings.database_url.get_secret_value()
        SchemaAuthority(url).check(runtime="worker")
        business = BusinessId(settings.delivery_business_id)
        organization = (
            OrganizationId(settings.delivery_organization_id)
            if settings.delivery_organization_id
            else None
        )
        beneficiary = BeneficiaryRequest(
            business_id=business.canonical(),
            organization_id=None if organization is None else organization.canonical(),
        )
        self._inbox = PostgresEventInbox(
            url,
            scope=event_partition_key(
                settings.delivery_consumer_id,
                beneficiary.business_id,
                beneficiary.organization_id,
            ),
        )
        self._queue = PostgresDeliveryQueue(
            url,
            beneficiary=beneficiary,
            sender=settings.delivery_sender,
            origin=origin.public_base_url,
        )
        self._http = HttpxTextClient(follow_redirects=False)
        self._identity_http = HttpxClient(follow_redirects=False)
        delivery = NotificationsClient.from_identity(
            base_url=settings.delivery_origin,
            client=self._http,
            identity=IdentityHttpTransport(base_url=origin.issuer, client=self._identity_http),
            private_jwk=json.loads(settings.delivery_dpop_private_jwk.get_secret_value()),
            client_id=settings.delivery_client_id,
            client_secret=settings.delivery_client_secret.get_secret_value(),
            scope="messages:create messages:read events:read",
        )
        self._telemetry = build_telemetry(settings, "worker")
        self._workflow = ActivationEmailsWorkflow(self._queue, delivery, self._telemetry)
        self._reader = DeliveryFeedReader(
            client=delivery,
            beneficiary=beneficiary,
            inbox=self._inbox,
            apply=self._queue.apply_delivery,
        )
        self._interval = settings.interval

    async def read_events(self) -> None:
        while True:
            try:
                await self._reader.poll()
            except NotificationsFeedError as error:
                if error.code is not None:
                    raise
                get_logger(__name__).warning("Delivery feed temporarily unavailable")
            await asyncio.sleep(self._interval)

    async def run(self) -> None:
        iterations = 0
        sample_due = 0.0
        reader = asyncio.create_task(self.read_events())
        try:
            await self._inbox.checkpoint()
            while True:
                if reader.done() and not reader.cancelled() and reader.exception() is not None:
                    raise RuntimeError("The Delivery facts reader stopped") from reader.exception()
                if monotonic() >= sample_due:
                    try:
                        await self._queue.sample(self._telemetry)
                    except Exception as error:
                        get_logger(__name__).warning(
                            "Activation queue sample failed",
                            extra={"error_type": type(error).__name__},
                        )
                    sample_due = monotonic() + 60
                try:
                    worked = await self._workflow.run_once()
                    if iterations % 720 == 0:
                        await self._queue.cleanup()
                    iterations += 1
                except Exception as error:
                    get_logger(__name__).error(
                        "Activation delivery iteration failed",
                        extra={"error_type": type(error).__name__},
                    )
                    worked = False
                if not worked:
                    await asyncio.sleep(self._interval)
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            await self._http.aclose()
            await self._identity_http.aclose()
            try:
                self._telemetry.force_flush()
            finally:
                self._telemetry.shutdown()


if __name__ == "__main__":
    with suppress(KeyboardInterrupt):
        asyncio.run(WorkerRuntime(WorkerSettings(), PublicSettings()).run())
