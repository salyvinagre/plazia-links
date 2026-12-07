from dataclasses import dataclass
from typing import Annotated

from shared_kernel.fields import AnnotatedFields, CanonicalIdField

from app.contexts.links.domain.pixel import PixelCode
from app.kernel.ids import PixelId


@dataclass(frozen=True, slots=True)
class RecordPixelRequestCommand:
    id: Annotated[PixelId, CanonicalIdField(PixelId)]
    code: Annotated[str, PixelCode()]

    def __post_init__(self) -> None:
        AnnotatedFields.normalize(self)
