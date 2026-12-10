from dataclasses import dataclass
from uuid import UUID

from shared_delivery.email import SubmitEmailMessageRequest


@dataclass(frozen=True, slots=True)
class EmailJobDto:
    id: UUID
    intent: SubmitEmailMessageRequest
    attempts: int
    traceparent: str | None = None
    tracestate: str | None = None
