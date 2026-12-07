from dataclasses import dataclass
from typing import Annotated

from shared_kernel.fields import AnnotatedFields

from app.contexts.links.domain.link import PublicCode


@dataclass(frozen=True, slots=True)
class ResolveLinkQuery:
    short_code: Annotated[str, PublicCode()]

    def __post_init__(self) -> None:
        AnnotatedFields.normalize(self)
