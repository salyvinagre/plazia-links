"""Map shared verified OAuth claims to Links-owned principals."""

from typing import cast

from plazia_authlib.authn.contracts import (
    SharedIdentityRejectedError,
    VerifiedSharedMachineCredential,
)
from plazia_authlib.authn.verifier import DiscoveryBackedSharedIdentityVerifier
from shared_http.httpx import HttpxTextClient
from shared_identity import ApplicationId, OrganizationId, UserId

from app.contexts.access.domain.principal import (
    AccessUnavailableError,
    InvalidCredentialsError,
    Principal,
)


class IdentityTokenVerifier:
    def __init__(self, issuer: str, audience: str, machine_issuers: tuple[str, ...] = ()) -> None:
        self.issuer = issuer
        self.audience = audience
        self._issuers = tuple(dict.fromkeys((issuer, *machine_issuers)))
        self._http_client = HttpxTextClient(follow_redirects=False)
        self._verifier = DiscoveryBackedSharedIdentityVerifier(
            http_client=self._http_client,
            openid_configuration_urls=tuple(
                value.rstrip("/") + "/.well-known/openid-configuration" for value in self._issuers
            ),
            human_audience=audience,
            timeout_seconds=5,
        )

    async def close(self) -> None:
        await self._http_client.aclose()

    async def access_token(self, token: str) -> Principal:
        try:
            credential = await self._verifier.verify_resource_access_token(
                token=token, audience=self.audience
            )
            if (
                not credential.client_id
                or credential.expires_at is None
                or credential.issuer not in self._issuers
            ):
                raise InvalidCredentialsError
            subject: ApplicationId | UserId
            if isinstance(credential, VerifiedSharedMachineCredential):
                if (
                    credential.actor_type != "application"
                    or credential.actor_id != credential.principal_id
                ):
                    raise InvalidCredentialsError
                subject = ApplicationId(credential.principal_id)
            elif credential.issuer == self.issuer:
                subject = UserId(credential.principal_id)
            else:
                raise InvalidCredentialsError
            return Principal(
                credential.issuer,
                subject,
                credential.client_id,
                OrganizationId(credential.organization_id),
                frozenset(credential.scopes),
                int(credential.expires_at.timestamp()),
                credential.dpop_jkt,
            )
        except SharedIdentityRejectedError as error:
            if error.code == "shared_identity_document_unavailable":
                raise AccessUnavailableError from error
            raise InvalidCredentialsError from error
        except ValueError as error:
            raise InvalidCredentialsError from error

    async def id_token(
        self, token: str, client_id: str, nonce: str, access_token: str, principal: Principal
    ) -> int:
        try:
            if principal.issuer != self.issuer or not isinstance(principal.subject, UserId):
                raise InvalidCredentialsError
            claims = await self._verifier.verify_id_token(
                token=token,
                client_id=client_id,
                nonce=nonce,
                access_token=access_token,
                subject=principal.subject.v1_key,
            )
            if claims["iss"] != self.issuer:
                raise InvalidCredentialsError
            return cast(int, claims["exp"])
        except SharedIdentityRejectedError as error:
            if error.code == "shared_identity_document_unavailable":
                raise AccessUnavailableError from error
            raise InvalidCredentialsError from error
