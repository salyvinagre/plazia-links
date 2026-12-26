"""Run Links activation jobs, retention or the Delivery receipt reader."""

import asyncio
import json
import ssl
from argparse import ArgumentParser
from time import monotonic

from plazia_authlib.authn.transport import IdentityHttpTransport
from shared_delivery.channels import BeneficiaryRequest, EmailSenderOptionsDto
from shared_delivery.events import event_partition_key, restore_payload, retain_payload
from shared_delivery.installations import ProvisionInstallationRequest
from shared_delivery.messages import MessageChannelRequest
from shared_http.httpx import HttpxClient, HttpxTextClient
from shared_identity import BusinessId, OrganizationId
from shared_notifications import (
    NotificationsClient,
    NotificationsFeedError,
    NotificationsRequestError,
)
from shared_notifications.feed import DeliveryFeedReader
from shared_persistence.inbox import PostgresEventInbox

from app.contexts.links.adapters.repositories.sql.notifications import PostgresDeliveryQueue
from app.contexts.links.application.workflows.notifications import ActivationEmailsWorkflow
from app.platform.logging import get_logger, setup_logging
from app.platform.persistence.schema import SchemaAuthority
from app.platform.settings import PublicSettings, WorkerSettings
from app.platform.telemetry import build_telemetry


class WorkerRuntime:
    def __init__(self, settings: WorkerSettings, origin: PublicSettings) -> None:
        setup_logging()
        settings.validate_runtime()
        production = settings.environment in {"production", "prod"}
        origin.validate_endpoints(
            (origin.public_base_url, origin.issuer, settings.delivery_origin), production=production
        )
        url = settings.database_url.get_secret_value()
        SchemaAuthority(url).check(runtime="worker")
        beneficiary = BeneficiaryRequest(
            business_id=BusinessId(settings.delivery_business_id).canonical(),
            organization_id=(
                OrganizationId(settings.delivery_organization_id).canonical()
                if settings.delivery_organization_id
                else None
            ),
        )
        self._settings = settings
        self._beneficiary = beneficiary
        self._queue = PostgresDeliveryQueue(
            url,
            beneficiary=beneficiary,
            sender=settings.delivery_sender,
            origin=origin.public_base_url,
        )
        self._http = HttpxTextClient(follow_redirects=False, verify=ssl.create_default_context())
        self._identity_http = HttpxClient(follow_redirects=False)
        self._issuer = origin.issuer
        self._telemetry = build_telemetry(settings, "worker")
        self._interval = settings.interval

    def _client(self, scope: str) -> NotificationsClient:
        settings = self._settings
        return NotificationsClient.from_identity(
            base_url=settings.delivery_origin,
            audience=settings.delivery_audience or None,
            client=self._http,
            identity=IdentityHttpTransport(base_url=self._issuer, client=self._identity_http),
            private_jwk=json.loads(settings.delivery_dpop_private_jwk.get_secret_value()),
            client_id=settings.delivery_client_id,
            client_secret=settings.delivery_client_secret.get_secret_value(),
            scope=scope,
        )

    async def _read_events(self) -> None:
        settings, beneficiary = self._settings, self._beneficiary
        request = ProvisionInstallationRequest(
            purpose="links.activation",
            channel=MessageChannelRequest(
                name="email", options=EmailSenderOptionsDto(sender=settings.delivery_sender)
            ),
        )
        delivery = self._client("delivery_installations:manage events:read messages:read")
        delay = self._interval
        while True:
            try:
                installation = await delivery.provision_installation(
                    request, idempotency_key=f"links.activation:{settings.delivery_client_id}"
                )
                break
            except NotificationsRequestError as error:
                if error.outcome == "rejected" and error.status_code != 429:
                    raise
                get_logger(__name__).warning(
                    "Delivery installation unavailable (%s)",
                    error.status_code or type(error.__cause__ or error).__name__,
                )
                await asyncio.sleep(max(delay, (error.retry_after_ms or 0) / 1000))
                delay = min(delay * 2, 60)
        if (
            installation.purpose != request.purpose
            or installation.channel.options != request.channel.options
            or installation.channel.name != "email"
        ):
            raise ValueError("Delivery returned a different activation route")
        inbox = PostgresEventInbox(
            settings.database_url.get_secret_value(),
            retain=retain_payload,
            restore=restore_payload,
            scope=event_partition_key(
                installation.consumer_id, beneficiary.business_id, beneficiary.organization_id
            ),
        )
        reader = DeliveryFeedReader(
            client=delivery, beneficiary=beneficiary, inbox=inbox, apply=self._queue.apply_delivery
        )
        while True:
            try:
                await reader.follow()
            except NotificationsFeedError as error:
                if error.code is not None:
                    raise
                get_logger(__name__).warning("Delivery feed temporarily unavailable")
                await asyncio.sleep(self._interval)

    async def run(self, *, cleanup: bool = False, read_events: bool = False) -> None:
        budget = 90.0
        deadline = monotonic() + budget
        try:
            if read_events:
                await self._read_events()
                return
            if cleanup:
                async with asyncio.timeout(budget):
                    await self._queue.cleanup()
                return
            try:
                async with asyncio.timeout(max(0.0, deadline - monotonic())):
                    await self._queue.sample(self._telemetry)
            except Exception as error:
                get_logger(__name__).warning(
                    "Activation queue sample failed",
                    extra={"error_type": type(error).__name__},
                )
            workflow = ActivationEmailsWorkflow(
                self._queue, self._client("messages:create messages:read"), self._telemetry
            )
            # A claimed submission can finish and bind its receipt after the deadline.
            for _ in range(16):
                if monotonic() >= deadline or not await workflow.run_once():
                    break
        finally:
            try:
                await asyncio.gather(self._http.aclose(), self._identity_http.aclose())
            finally:
                try:
                    self._telemetry.force_flush()
                finally:
                    self._telemetry.shutdown()


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--cleanup", action="store_true")
    modes.add_argument("--read-events", action="store_true")
    options = parser.parse_args()
    try:
        asyncio.run(
            WorkerRuntime(WorkerSettings(), PublicSettings()).run(
                cleanup=options.cleanup, read_events=options.read_events
            )
        )
    except KeyboardInterrupt:
        pass
    except Exception as error:
        get_logger(__name__).error("Links job failed", extra={"error_type": type(error).__name__})
        raise SystemExit(1) from None
