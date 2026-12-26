"""Claim activation intents briefly, then bind and apply canonical Delivery receipts."""

from datetime import datetime, timedelta
from uuid import UUID

from psycopg.types.json import Jsonb
from shared_delivery.channels import BeneficiaryRequest, EmailSenderOptionsDto
from shared_delivery.constants import DISCOVERY_COMPLETED_EVENT, MESSAGE_STATUS_CHANGED_EVENT
from shared_delivery.email import EmailChannelChoiceDto, SubmitEmailMessageRequest
from shared_delivery.events import MessageStatusChangedPayloadDto, restore_intent, retain_intent
from shared_delivery.ids import DeliveryMessageId
from shared_messaging import IntegrationEventEnvelope
from shared_observability.telemetry import TelemetryService
from shared_persistence import PostgresConnectionContext
from shared_persistence.postgres import AsyncPostgresRuntimeConnection

from app.contexts.links.application.dto.notification import EmailJobDto
from app.contexts.links.application.telemetry.signals import DEAD, OLDEST, PENDING


class PostgresDeliveryQueue:
    def __init__(
        self,
        url: str,
        *,
        beneficiary: BeneficiaryRequest,
        sender: str,
        origin: str,
    ) -> None:
        self._url, self._beneficiary, self._origin = url, beneficiary, origin.rstrip("/")
        self._channel = EmailChannelChoiceDto(
            name="email", options=EmailSenderOptionsDto(sender=sender)
        )

    async def claim(self) -> EmailJobDto | None:
        async with PostgresConnectionContext.open(self._url) as connection:
            async with connection.transaction():
                query = await connection.execute("""SELECT j.id,s.email,l.short_code,j.attempts,
                    j.traceparent,j.tracestate,j.delivery_intent,j.created_at,s.language
                    FROM platform.activation_emails j
                    JOIN links.subscriptions s ON s.id=j.subscription_id
                    JOIN links.links l ON l.id=j.link_id
                    WHERE j.sent_at IS NULL AND j.attempts < 5 AND j.next_attempt_at <= now()
                    AND j.delivery_message_id IS NULL AND l.is_active
                    AND l.destination_url IS NOT NULL
                    ORDER BY j.next_attempt_at,j.id FOR UPDATE OF j SKIP LOCKED LIMIT 1""")
                row = await query.fetchone()
                if row is None:
                    return None
                (
                    job_id,
                    email,
                    code,
                    attempts,
                    traceparent,
                    tracestate,
                    payload,
                    created_at,
                    language,
                ) = row
                intent = (
                    self._intent(job_id, email, code, created_at, language)
                    if payload is None
                    else SubmitEmailMessageRequest.model_validate(restore_intent(payload))
                )
                await connection.execute(
                    "UPDATE platform.activation_emails SET attempts=attempts+1, "
                    "delivery_intent=%s, "
                    "next_attempt_at=now()+make_interval(secs=>30*power(2,attempts)::int) "
                    "WHERE id=%s",
                    (Jsonb(retain_intent(intent)), job_id),
                )
        return EmailJobDto(job_id, intent, attempts + 1, traceparent, tracestate)

    def _intent(
        self, job_id: UUID, email: str, code: str, created_at: datetime, language: str
    ) -> SubmitEmailMessageRequest:
        url = f"{self._origin}/{code}"
        expires = created_at + timedelta(days=1)
        return SubmitEmailMessageRequest(
            beneficiary=self._beneficiary,
            request_ref=f"links.activation:{job_id}",
            purpose="links.activation",
            recipient=email,
            channel=self._channel,
            subject="Tu enlace está listo" if language == "es" else "Your link is ready",
            text_body=(
                f"Ya puedes abrir el enlace que solicitaste en Plazia Links.\n\n{url}\n\n"
                "Para abrirlo, usa el mismo navegador en el que pediste el aviso."
                if language == "es"
                else f"The link you asked about is now active.\n\nOpen it here: {url}\n\n"
                "You requested this one-time activation email on Plazia Links."
            ),
            expires_at=expires.replace(microsecond=expires.microsecond // 1000 * 1000),
        )

    async def bind_delivery(self, job: EmailJobDto, message_id: str) -> None:
        binding = DeliveryMessageId(message_id).v1_key
        async with PostgresConnectionContext.open(self._url) as connection:
            async with connection.transaction():
                cursor = await connection.execute(
                    "UPDATE platform.activation_emails SET delivery_message_id=%s WHERE id=%s "
                    "AND (delivery_message_id IS NULL OR delivery_message_id=%s)",
                    (binding, job.id, binding),
                )
                if cursor.rowcount == 0:
                    current = await connection.execute(
                        "SELECT id FROM platform.activation_emails WHERE id=%s", (job.id,)
                    )
                    if await current.fetchone() is not None:
                        raise ValueError(
                            "Delivery receipt conflicts with the Links activation intent"
                        )

    async def apply_delivery(
        self,
        connection: AsyncPostgresRuntimeConnection,
        event: IntegrationEventEnvelope,
    ) -> None:
        if event.producer != "plazia-delivery" or event.schema_version != 1:
            raise ValueError("Unexpected Delivery event contract")
        if event.event_type == DISCOVERY_COMPLETED_EVENT:
            return
        if event.event_type != MESSAGE_STATUS_CHANGED_EVENT:
            raise ValueError("Unexpected Delivery event type")
        fact = MessageStatusChangedPayloadDto.model_validate(event.payload)
        message = fact.message
        prefix, _, key = message.request_ref.partition(":")
        if prefix != "links.activation":
            return
        job_id = UUID(key)
        query = await connection.execute(
            "SELECT delivery_intent,delivery_message_id,delivery_revision FROM "
            "platform.activation_emails WHERE id=%s FOR UPDATE",
            (job_id,),
        )
        row = await query.fetchone()
        if row is None:
            return
        payload, bound_id, revision = row
        binding = DeliveryMessageId(message.message_id).v1_key
        intent = SubmitEmailMessageRequest.model_validate(restore_intent(payload))
        if bound_id not in (None, binding) or not fact.matches_intent(
            intent, partition=event.partition_key
        ):
            raise ValueError("Delivery status conflicts with the Links activation intent")
        if message.revision <= revision:
            return
        accepted_at = message.accepted_at if message.state in {"accepted", "delivered"} else None
        if message.state in {"accepted", "delivered"} and accepted_at is None:
            raise ValueError("A provider acceptance event must carry accepted_at")
        await connection.execute(
            "UPDATE platform.activation_emails SET delivery_message_id=%s,delivery_revision=%s,"
            "sent_at=coalesce(sent_at,%s),attempts=CASE WHEN %s THEN 5 ELSE attempts END "
            "WHERE id=%s",
            (
                binding,
                message.revision,
                accepted_at,
                message.state in {"failed", "expired", "unknown_final"},
                job_id,
            ),
        )

    async def sample(self, telemetry: TelemetryService) -> None:
        """Worker-only aggregate signals; no tenant or recipient dimensions."""
        async with PostgresConnectionContext.open(self._url) as connection:
            async with connection.transaction():
                await connection.execute("SET TRANSACTION READ ONLY")
                row = await (
                    await connection.execute("""SELECT
                    count(*) FILTER (WHERE j.attempts<5),
                    count(*) FILTER (WHERE j.attempts>=5),
                    coalesce(extract(epoch FROM now()-min(j.created_at)
                        FILTER (WHERE j.attempts<5 AND j.next_attempt_at<=now())),0)
                    FROM platform.activation_emails j JOIN links.links l ON l.id=j.link_id
                    WHERE j.sent_at IS NULL AND l.is_active AND l.destination_url IS NOT NULL
                """)
                ).fetchone()
        for definition, value in zip((PENDING, DEAD, OLDEST), row, strict=True):
            telemetry.metrics.emit(definition, value=float(value))

    async def cleanup(self) -> None:
        async with PostgresConnectionContext.open(self._url) as connection:
            async with connection.transaction():
                await connection.execute("""DELETE FROM links.subscriptions s
                    WHERE coalesce((SELECT CASE
                        WHEN j.sent_at IS NOT NULL OR j.attempts >= 5 THEN
                            coalesce(j.sent_at,j.next_attempt_at) < now()-interval '30 days'
                        ELSE s.created_at < now()-interval '365 days'
                            AND NOT (l.is_active AND l.destination_url IS NOT NULL)
                        END
                        FROM platform.activation_emails j
                        JOIN links.links l ON l.id=j.link_id
                        WHERE j.subscription_id=s.id),
                        s.created_at < now()-interval '365 days')
                """)
