"""Link input invariants. No HTTP schemas, storage or environment dependencies."""

import ipaddress
import re
import secrets
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, ClassVar
from urllib.parse import urlsplit

from shared_kernel.fields import (
    AnnotatedFields,
    BoolValue,
    CanonicalIdField,
    FieldNormalizer,
    Length,
    StringValue,
)

from app.kernel.ids import PoolId


class InvalidLinkError(ValueError):
    """A command violates the link contract."""


class LinkNotFoundError(Exception):
    """No link is visible in the caller's organization."""


class LinkConflictError(Exception):
    """The requested public code is already allocated."""


class LinkDisabledError(Exception):
    """The public link has been disabled by its owner."""


class Entropy(StrEnum):
    low = "low"
    medium = "medium"
    high = "high"
    human = "human"


class Visibility(StrEnum):
    organization = "organization"
    client_private = "client_private"


@dataclass(frozen=True, slots=True)
class LinkPolicy:
    entropy: Entropy
    visibility: Visibility

    @classmethod
    def select(
        cls, entropy: Entropy | None, visibility: Visibility | None, *, private_required: bool
    ) -> LinkPolicy:
        selected = visibility or (
            Visibility.client_private if private_required else Visibility.organization
        )
        if private_required and selected is not Visibility.client_private:
            raise InvalidLinkError("Client links must remain private")
        required = private_required or selected is Visibility.client_private
        level = entropy or (Entropy.high if required else Entropy.low)
        if level is Entropy.human and not private_required:
            raise InvalidLinkError("Human-readable pools require a private client")
        if required and level not in (Entropy.high, Entropy.human):
            raise InvalidLinkError("Client-private links require high entropy")
        return cls(level, selected)


class Destination(FieldNormalizer):
    """Validate a public redirect target without rewriting it."""

    def normalize(self, value: object, field_name: str) -> str:
        if (
            not isinstance(value, str)
            or not 1 <= len(value) <= 8192
            or any(c.isspace() or ord(c) < 33 or ord(c) == 127 for c in value)
            or "\\" in value
        ):
            raise InvalidLinkError(f"{field_name} must be an HTTP(S) URL without whitespace")
        try:
            parsed = urlsplit(value)
            _ = parsed.port
        except ValueError as exc:
            raise InvalidLinkError("Invalid destination URL") from exc
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise InvalidLinkError("Destination must be an absolute HTTP(S) URL without user info")
        host = parsed.hostname.rstrip(".").lower()
        if host == "localhost" or host.endswith(".localhost") or "%" in host:
            raise InvalidLinkError("Private destination is not allowed")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            # Non-canonical numeric IPv4 spellings are ambiguous to browsers.
            if re.fullmatch(
                r"(?:0[xX][0-9a-fA-F]+|[0-9]+)(?:\.(?:0[xX][0-9a-fA-F]+|[0-9]+))*", host
            ):
                raise InvalidLinkError("Ambiguous IP destination is not allowed") from None
        else:
            documentation = any(
                address in ipaddress.ip_network(net)
                for net in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
            )
            if not documentation and (not address.is_global or address.is_multicast):
                raise InvalidLinkError("Private destination is not allowed")
        # Only lexical checks: registration never fetches the destination or resolves its DNS.
        return value


class PublicCode(FieldNormalizer):
    RESERVED: ClassVar[frozenset[str]] = frozenset(
        {
            "api",
            "auth",
            "login",
            "logout",
            "dashboard",
            "health",
            "static",
            "docs",
            "redoc",
            "register",
            "signed-out",
        }
    )

    def normalize(self, value: object, field_name: str) -> str:
        if (
            not isinstance(value, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{3,32}", value)
            or value.lower() in self.RESERVED
        ):
            raise InvalidLinkError(f"{field_name} is invalid or reserved")
        return value

    @classmethod
    def generate(cls, entropy: Entropy = Entropy.low) -> str:
        if entropy is Entropy.human:
            return "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(8))
        while True:
            candidate = secrets.token_urlsafe(
                {Entropy.low: 6, Entropy.medium: 15, Entropy.high: 24}[entropy]
            )
            if candidate.lower() not in cls.RESERVED:
                return candidate


@dataclass(frozen=True, slots=True)
class LinkDraft:
    destination_url: Annotated[str | None, Destination()]
    title: Annotated[str | None, StringValue(), Length(maximum=200)] = None
    short_code: Annotated[str | None, PublicCode()] = None
    notes: Annotated[str | None, StringValue(), Length(maximum=4000)] = None
    pool_id: Annotated[PoolId | None, CanonicalIdField(PoolId)] = None
    entropy: Entropy | None = None
    visibility: Visibility | None = None

    def __post_init__(self) -> None:
        AnnotatedFields.normalize(self)
        if self.destination_url is None and self.pool_id is None:
            raise InvalidLinkError("Reserved links must belong to a pool")


@dataclass(frozen=True, slots=True)
class LinkPatch:
    fields: frozenset[str]
    destination_url: Annotated[str | None, Destination()] = None
    title: Annotated[str | None, StringValue(), Length(maximum=200)] = None
    notes: Annotated[str | None, StringValue(), Length(maximum=4000)] = None
    is_active: Annotated[bool | None, BoolValue()] = None

    def __post_init__(self) -> None:
        AnnotatedFields.normalize(self)
        if not self.fields or not self.fields <= {"destination_url", "title", "notes", "is_active"}:
            raise InvalidLinkError("Only explicit, editable link fields may be patched")
        if "destination_url" in self.fields and self.destination_url is None:
            raise InvalidLinkError("Destination cannot be null")
        if "is_active" in self.fields and self.is_active is None:
            raise InvalidLinkError("Active state cannot be null")


class IdempotencyConflictError(Exception):
    """A creation key was already used for different input."""
