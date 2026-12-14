from dataclasses import dataclass

from app.contexts.access.contracts import Principal
from app.contexts.links.domain.link import Entropy, InvalidLinkError, LinkDraft, Visibility


@dataclass(frozen=True, slots=True)
class CreateLinkCommand:
    actor: Principal
    draft: LinkDraft

    def __post_init__(self) -> None:
        if self.draft.entropy is Entropy.human:
            raise InvalidLinkError("Human-readable codes are issued through reservations")
        if self.draft.short_code and (
            self.draft.entropy is not None or self.draft.visibility is Visibility.client_private
        ):
            raise InvalidLinkError("Custom short_code and generated entropy are mutually exclusive")
