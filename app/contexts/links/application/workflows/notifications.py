"""Submit one committed activation intent without holding a database transaction."""

import logging
from time import perf_counter

from shared_observability.telemetry import TelemetryService
from shared_observability.tracing import finish_span, start_client_span

from app.contexts.links.application.ports.notifications import DeliveryQueue, EmailTransport
from app.contexts.links.application.telemetry.signals import (
    DELIVERY_DURATION,
    LEASES,
    OUTCOME,
    PROCESS,
    PROCESS_DURATION,
)


class ActivationEmailsWorkflow:
    def __init__(
        self,
        queue: DeliveryQueue,
        transport: EmailTransport,
        telemetry: TelemetryService | None = None,
    ) -> None:
        self._queue, self._transport, self._telemetry = queue, transport, telemetry

    async def run_once(self) -> bool:
        started = perf_counter()
        if (job := await self._queue.claim()) is None:
            return False
        carrier = {
            key: value
            for key, value in (("traceparent", job.traceparent), ("tracestate", job.tracestate))
            if value
        }
        outcome = "retry"
        if self._telemetry is not None:
            self._telemetry.metrics.emit(LEASES, value=1)
        try:
            with PROCESS.start(
                self._telemetry, carrier=carrier or None, instrumentation_name=__name__
            ):
                with start_client_span(
                    self._telemetry, name="submit delivery", instrumentation_name=__name__
                ) as span:
                    try:
                        receipt = await self._transport.submit_delivery(
                            job.intent,
                            idempotency_key=job.intent.request_ref,
                        )
                        if receipt.expires_at != job.intent.expires_at:
                            raise ValueError("Delivery receipt changed the Links intent expiry")
                        await self._queue.bind_delivery(job, receipt.message_id)
                        outcome = "admitted"
                    except Exception as error:
                        outcome = "dead" if job.attempts >= 5 else "retry"
                        finish_span(span, error=error)
                        logging.getLogger(__name__).warning(
                            "Activation email submission failed",
                            extra={"error_type": type(error).__name__},
                        )
        finally:
            if self._telemetry is not None:
                elapsed = perf_counter() - started
                self._telemetry.metrics.emit(LEASES, value=0)
                self._telemetry.metrics.emit(
                    DELIVERY_DURATION, value=elapsed, attributes={"links.outcome": outcome}
                )
                self._telemetry.metrics.emit(
                    PROCESS_DURATION, value=elapsed, attributes={"links.outcome": outcome}
                )
                self._telemetry.metrics.emit(
                    OUTCOME, value=1, attributes={"links.outcome": outcome}
                )
        return True
