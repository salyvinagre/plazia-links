from dataclasses import dataclass
from typing import Annotated

from shared_kernel.fields import (
    AnnotatedFields,
    CanonicalIdField,
)
from shared_links import LinkId

from app.contexts.access.contracts import Principal


@dataclass(frozen=True, slots=True)
class DeleteLinkCommand:
    actor: Principal
    link_id: Annotated[LinkId, CanonicalIdField(LinkId)]

    def __post_init__(self) -> None:
        AnnotatedFields.normalize(self)
