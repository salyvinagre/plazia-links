"""An email delivery reference and an unguessable public image locator."""

import re
import secrets
from dataclasses import dataclass
from typing import Annotated

from shared_kernel.fields import AnnotatedFields, BlankAsNoneText, FieldNormalizer, Length


class PixelNotFoundError(Exception):
    """No pixel is available in the selected scope."""


class PixelConflictError(Exception):
    """A generated pixel identity could not be allocated."""


class PixelCode(FieldNormalizer):
    def normalize(self, value: object, field_name: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32}", value):
            raise ValueError(f"{field_name} has an invalid format")
        return value

    @staticmethod
    def generate() -> str:
        return secrets.token_urlsafe(24)


@dataclass(frozen=True, slots=True)
class PixelDraft:
    reference: Annotated[str | None, BlankAsNoneText(), Length(maximum=200)] = None

    def __post_init__(self) -> None:
        AnnotatedFields.normalize(self)
