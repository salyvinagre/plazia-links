"""Verified identity facts and the deliberately small Links authorization policy."""

from dataclasses import dataclass
from typing import Annotated, Literal

from shared_identity import ApplicationId, OrganizationId, UserId
from shared_kernel.fields import AnnotatedFields, CanonicalIdField, Text

Permission = Literal[
    Literal["links:read", "links:create", "links:update", "links:delete"],
    Literal["pools:read", "pools:create", "pools:update", "pools:delete"],
    Literal["pixels:read", "pixels:create", "pixels:delete", "statistics:read"],
]


class InvalidCredentialsError(Exception):
    """Untrusted or expired authentication evidence."""


class AccessUnavailableError(Exception):
    """A required authentication dependency is unavailable; fail closed."""


class AccessDeniedError(Exception):
    """Valid identity without the required local authority."""


@dataclass(frozen=True, slots=True)
class Principal:
    issuer: Annotated[str, Text()]
    subject: ApplicationId | UserId
    client_id: Annotated[str, Text()]
    organization_id: Annotated[OrganizationId, CanonicalIdField(OrganizationId)]
    scopes: frozenset[str]
    expires_at: int
    confirmation_jkt: str | None = None

    def __post_init__(self) -> None:
        AnnotatedFields.normalize(self)
        if type(self.subject) not in (UserId, ApplicationId):
            raise InvalidCredentialsError

    def require(self, permission: Permission) -> None:
        if permission not in self.scopes:
            raise AccessDeniedError(permission)


@dataclass(frozen=True, slots=True)
class BrowserSession:
    principal: Principal
    csrf_token: str
    expires_at: int
