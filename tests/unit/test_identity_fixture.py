"""Product fixtures reach the same authentication boundary as deployed tokens."""

from pathlib import Path

import pytest
from plazia_authlib.authn.auth import JoseDpopKey
from plazia_authlib.testing import IdentityFixture
from shared_identity import ApplicationId, UserId

from app.contexts.access.adapters.identity_tokens import IdentityTokenVerifier
from app.contexts.access.domain.principal import InvalidCredentialsError
from app.platform.access import AccessRuntime
from tests.identity_support import ORG_A, ORG_B, LinksIssuer, MemoryState, bearer


async def test_admitted_issuers_accept_canonical_application_subjects():
    with LinksIssuer() as primary, LinksIssuer() as secondary:
        verifier = IdentityTokenVerifier(primary.url, primary.audience, (secondary.url,))
        key = JoseDpopKey.generate()
        try:
            subject = "0199a112-3456-7000-8000-000000000004"

            def token(issuer, sub, **claims):
                return issuer.authority.issue_machine_credential(
                    issuer.identity.machine,
                    issuer.identity.client,
                    scopes=("pools:create", "links:update"),
                    confirmation_jkt=key.thumbprint,
                    claim_overrides={"sub": sub, **claims},
                )

            principal = await verifier.access_token(token(primary, subject))
            assert principal.subject == ApplicationId(subject)
            assert principal.client_id == primary.identity.client.client_id
            assert principal.scopes == frozenset({"pools:create", "links:update"})
            assert principal.confirmation_jkt == key.thumbprint
            assert str(principal.organization_id) == ORG_A
            assert (
                await verifier.access_token(token(secondary, subject.upper()))
            ).subject == ApplicationId(subject)
            for value in (
                token(primary, "app_invalid"),
                token(secondary, "mch_0199a112345670008000000000000004"),
                token(primary, "app_0199a112345670008000000000000004"),
                token(
                    primary,
                    subject,
                    **{primary.authority.claim_namespace + "aty": "service_principal"},
                ),
                token(
                    primary,
                    subject,
                    **{
                        primary.authority.claim_namespace
                        + "aid": "0199a112-3456-7000-8000-000000000005"
                    },
                ),
            ):
                with pytest.raises(InvalidCredentialsError):
                    await verifier.access_token(value)
        finally:
            await verifier.close()


@pytest.mark.parametrize("custom", [False, True])
async def test_fixture_claims_reach_production_authentication(custom):
    text = Path(__file__).parents[1].joinpath("fixtures/identity.toml").read_text()
    if custom:
        text = text.replace("links-browser", "custom-browser").replace(ORG_A, ORG_B)
        text = text.replace(', "links:create", "links:update", "links:delete"', "")
        text = text.replace(
            "0199a112-3456-7000-8000-000000000003", "0199a112-3456-7000-8000-000000000009"
        )
    fixture = IdentityFixture.from_text(text)
    public_base = "http://127.0.0.1:8765"
    with LinksIssuer(public_base=public_base, identity=fixture if custom else None) as issuer:
        assert issuer.identity.client.redirect_uris == (public_base + "/auth/callback",)
        assert issuer.config(public_base).redirect_uri == public_base + "/auth/callback"
        verifier = IdentityTokenVerifier(issuer.url, issuer.audience)
        try:
            principal = await verifier.access_token(bearer(issuer)["Authorization"][7:])
            assert principal.issuer == issuer.url
            assert principal.client_id == fixture.client.client_id
            assert principal.subject == UserId(fixture.user.id)
            assert str(principal.organization_id) == fixture.user.organization_id
            assert principal.scopes == frozenset(fixture.user.scopes)
        finally:
            await verifier.close()


@pytest.mark.parametrize("trailing_slash", [False, True])
async def test_application_issuer_preserves_browser_authority_and_verified_tenant(trailing_slash):
    application = "0199a112-3456-7000-8000-000000000004"
    with LinksIssuer() as browser, LinksIssuer() as machine, LinksIssuer() as unknown:
        suffix = "/" if trailing_slash else ""
        config = type(browser.config())(
            **{
                **browser.config().model_dump(),
                "issuer": browser.url + suffix,
                "machine_issuers": (machine.url + suffix,),
            }
        )
        runtime = AccessRuntime.build(config, MemoryState())

        def credential(issuer, *, audience=None, **claims):
            return issuer.authority.issue_machine_credential(
                issuer.identity.machine,
                issuer.identity.client,
                audience=audience,
                claim_overrides={"sub": application, **claims},
            )

        try:
            principal = await runtime.tokens.access_token(credential(machine))
            assert principal.issuer == machine.url
            assert principal.subject == ApplicationId(application)
            assert principal.client_id == machine.identity.client.client_id
            assert str(principal.organization_id) == ORG_A
            human = await runtime.tokens.access_token(bearer(browser)["Authorization"][7:])
            assert human.issuer == browser.url
            assert config.authorization_endpoint == browser.url + "/oauth2/auth"
            for token in (
                bearer(machine)["Authorization"][7:],
                credential(unknown),
                credential(machine, audience="https://printer.example/api/v1"),
                credential(machine, iss=browser.url),
                credential(machine, sub=machine.identity.user.id),
            ):
                with pytest.raises(InvalidCredentialsError):
                    await runtime.tokens.access_token(token)
        finally:
            await runtime.tokens.close()


@pytest.mark.parametrize(
    "machine",
    ["http://remote.example", "https://user@remote.example", "https://remote.example/path"],
)
def test_machine_discovery_requires_an_admitted_origin(issuer, machine):
    config = issuer.config().model_copy(update={"machine_issuers": (machine,)})
    with pytest.raises(ValueError):
        config.validate_deployment(production=False)
