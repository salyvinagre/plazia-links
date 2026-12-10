from typing import Protocol

from shared_delivery.email import SubmitEmailMessageRequest
from shared_delivery.messages import MessageReceiptResponse

from app.contexts.links.application.dto.notification import EmailJobDto


class EmailTransport(Protocol):
    async def submit_delivery(
        self,
        request: SubmitEmailMessageRequest,
        *,
        idempotency_key: str,
    ) -> MessageReceiptResponse: ...


class DeliveryQueue(Protocol):
    async def claim(self) -> EmailJobDto | None: ...
    async def bind_delivery(self, job: EmailJobDto, message_id: str) -> None: ...
