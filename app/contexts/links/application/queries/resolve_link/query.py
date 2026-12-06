from dataclasses import dataclass

from app.contexts.links.domain.link import PublicCode


@dataclass(frozen=True, slots=True)
class ResolveLinkQuery:
    short_code: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "short_code", PublicCode(self.short_code).value)
