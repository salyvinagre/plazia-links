from dataclasses import dataclass
from typing import Annotated

from shared_kernel.fields import AnnotatedFields

from app.contexts.links.domain.pixel import PixelCode


@dataclass(frozen=True, slots=True)
class ResolvePixelQuery:
    code: Annotated[str, PixelCode()]

    def __post_init__(self) -> None:
        AnnotatedFields.normalize(self)
