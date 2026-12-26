from dataclasses import dataclass
from typing import Annotated

from shared_kernel.fields import AnnotatedFields, CanonicalIdField, ClosedText
from shared_links import LinkId

from app.contexts.links.application.dto.statistics import VisitOutcome
from app.contexts.links.domain.link import PublicCode


@dataclass(frozen=True, slots=True)
class RecordVisitCommand:
    link_id: Annotated[LinkId, CanonicalIdField(LinkId)]
    code: Annotated[str, PublicCode()]
    outcome: Annotated[VisitOutcome, ClosedText(("redirect", "waiting"))]

    def __post_init__(self) -> None:
        AnnotatedFields.normalize(self)
