import re
from unittest.mock import Mock

import pytest
from shared_identity import OrganizationId
from shared_messaging.invocation import Invocation

from app.contexts.access.application.commands.bind_organization.command import (
    BindOrganizationCommand,
)
from app.contexts.access.application.commands.bind_organization.handler import (
    BindOrganizationHandler,
)
from app.contexts.links.domain.link import (
    Entropy,
    InvalidLinkError,
    LinkPolicy,
    PublicCode,
    Visibility,
)
from tests.support import MemoryRepository


@pytest.mark.parametrize(
    "level,length", [(Entropy.low, 8), (Entropy.medium, 20), (Entropy.high, 32)]
)
def test_generated_profile_has_exact_base64url_entropy(level, length):
    codes = {PublicCode.generate(level) for _ in range(100)}
    assert len(codes) == 100
    assert all(len(code) == length and re.fullmatch(r"[A-Za-z0-9_-]+", code) for code in codes)


def test_private_client_policy_defaults_private_and_rejects_downgrade():
    assert LinkPolicy.select(None, None, private_required=True) == LinkPolicy(
        Entropy.high, Visibility.client_private
    )
    assert LinkPolicy.select(None, None, private_required=False) == LinkPolicy(
        Entropy.low, Visibility.organization
    )
    for level in (Entropy.low, Entropy.medium):
        with pytest.raises(InvalidLinkError):
            LinkPolicy.select(level, Visibility.client_private, private_required=False)
    with pytest.raises(InvalidLinkError):
        LinkPolicy.select(Entropy.high, Visibility.organization, private_required=True)


def test_human_codes_require_a_private_pool():
    policy = LinkPolicy.select(Entropy.human, None, private_required=True)
    assert policy.visibility is Visibility.client_private
    with pytest.raises(InvalidLinkError):
        LinkPolicy.select(Entropy.human, None, private_required=False)
    assert all(
        re.fullmatch(r"[A-HJ-NP-Z2-9]{8}", PublicCode.generate(policy.entropy)) for _ in range(100)
    )


async def test_api_accepts_only_client_private_visibility(identity_client, issuer):
    from tests.identity_support import bearer

    for visibility, status in (("workload_private", 422), ("client_private", 201)):
        response = await identity_client.post(
            "/api/v1/pools",
            headers=bearer(issuer),
            json={"size": 1, "entropy": "high", "visibility": visibility},
        )
        assert response.status_code == status
        if status == 201:
            assert response.json()["visibility"] == "client_private"


async def test_initial_binding_never_restores_a_private_client_or_disabled_organization():
    issuer = "https://issuer.example.test"
    repository = MemoryRepository(issuer)
    handler = BindOrganizationHandler(repository)
    organization = OrganizationId.new()
    command = BindOrganizationCommand(issuer, organization, "Worker", ("private",), initial=True)
    context = Mock(spec=Invocation)
    for _ in range(2):
        await handler.execute(command, context=context)
        assert repository.bindings[organization].private_clients == ("private",)
    await repository.disable(issuer, organization)
    with pytest.raises(ValueError, match="disabled"):
        await handler.execute(command, context=context)
    assert not repository.bindings[organization].is_active
    await repository.bind(issuer, organization, "Other", ("other",))
    with pytest.raises(ValueError, match="changed"):
        await handler.execute(command, context=context)
    assert repository.bindings[organization].private_clients == ("other",)
