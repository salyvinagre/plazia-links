from dataclasses import dataclass
from typing import Annotated

from shared_kernel.contacts import NormalizedEmail
from shared_kernel.fields import AnnotatedFields, TextValueField

from app.contexts.links.domain.link import PublicCode


@dataclass(frozen=True, slots=True)
class SubscribeLinkCommand:
    short_code: Annotated[str, PublicCode()]
    email: Annotated[NormalizedEmail, TextValueField(NormalizedEmail)]
    language: str = "en"

    def __post_init__(self) -> None:
        AnnotatedFields.normalize(self)
