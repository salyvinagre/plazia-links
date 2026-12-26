"""User-visible failure contracts at the shared dispatch boundary."""

from unittest.mock import AsyncMock

import pytest

from app.contexts.links.domain.link import LinkConflictError, PublicCode
from tests.identity_support import ORG_B, bearer


async def reserved(client, issuer):
    pool = await client.post("/api/v1/pools", headers=bearer(issuer), json={"size": 1})
    assert pool.status_code == 201, pool.text
    result = await client.get(
        "/api/v1/links", headers=bearer(issuer), params={"pool_id": pool.json()["id"]}
    )
    return pool.json(), result.json()["items"][0]


async def test_waiting_page_polls_the_public_url_without_resubscribing(
    application, identity_client, issuer, identity_db
):
    application.state.access.config.waiting_title_es = "Estamos preparando tu compra"
    _, link = await reserved(identity_client, issuer)
    path = "/" + link["short_code"]
    language = {"Accept-Language": "es-ES,es;q=0.9,en;q=0.5"}
    poll = {"HX-Trigger": "waiting-link"}
    waiting = await identity_client.get(path, headers=language)
    assert 'lang="es"' in waiting.text and "Estamos preparando tu compra" in waiting.text
    assert f'hx-get="{path}"' in waiting.text
    assert "hx-redirect" not in (await identity_client.get(path, headers=poll)).headers
    subscribed = await identity_client.post(
        path + "/subscriptions", headers=language, data={"email": "visitor@example.com"}
    )
    assert "Te avisaremos por correo" in subscribed.text
    assert f'hx-get="{path}"' in subscribed.text and "visitor@example.com" not in subscribed.text
    destination = "https://portal.example/verify/booking"
    await identity_client.patch(
        "/api/v1/links/" + link["id"],
        headers=bearer(issuer),
        json={"destination_url": destination},
    )
    for _ in range(2):
        ready = await identity_client.get(path, headers=poll)
        assert ready.status_code == 204 and ready.headers["hx-redirect"] == path
    assert (await identity_client.get(path)).headers["location"] == destination
    assert identity_db.language == "es"
    assert len(identity_db.subscriptions) == len(identity_db.jobs) == 1


async def test_waiting_ends_with_the_same_page_for_missing_and_disabled(identity_client, issuer):
    _, link = await reserved(identity_client, issuer)
    path = "/" + link["short_code"]
    await identity_client.patch(
        "/api/v1/links/" + link["id"], headers=bearer(issuer), json={"is_active": False}
    )
    for target in (path, "/K7MP3XN8", "/x"):
        end = await identity_client.get(
            target, headers={"Accept": "text/html", "Accept-Language": "es"}
        )
        assert end.status_code == 404 and "Este enlace no está disponible" in end.text
        assert "waiting-link" not in end.text and "/subscriptions" not in end.text
    poll = await identity_client.get(
        path, headers={"HX-Request": "true", "HX-Trigger": "waiting-link"}
    )
    assert poll.status_code == 204 and poll.headers["hx-redirect"] == path


async def test_failed_commit_never_acknowledges_or_leaves_pool_rows(
    identity_client, issuer, database, identity_db
):
    database.commit_failure = True
    result = await identity_client.post("/api/v1/pools", headers=bearer(issuer), json={"size": 3})
    assert result.status_code == 500
    assert identity_db.pool_rows == {} and identity_db.links == {} and identity_db.audits == []


async def test_authority_denial_precedes_all_repository_reads(
    identity_client, issuer, authority, database
):
    authority.allowed = False
    before = database.scope_count
    assert (await identity_client.get("/api/v1/links", headers=bearer(issuer))).status_code == 403
    assert database.scope_count == before


async def test_pool_ownership_cannot_be_selected_or_enumerated(identity_client, issuer):
    pool, link = await reserved(identity_client, issuer)
    assert (
        await identity_client.get(
            "/api/v1/links", headers=bearer(issuer, org=ORG_B), params={"pool_id": pool["id"]}
        )
    ).status_code == 404
    assert (
        await identity_client.post(
            "/api/v1/pools", headers=bearer(issuer), json={"size": 1, "organization_id": ORG_B}
        )
    ).status_code == 422
    assert (await identity_client.get("/api/v1/pools", headers=bearer(issuer))).json()["total"] == 1


@pytest.mark.parametrize("size", [0, 101, True, "2", 1.5])
async def test_pool_size_is_strict_and_bounded(identity_client, issuer, size):
    assert (
        await identity_client.post("/api/v1/pools", headers=bearer(issuer), json={"size": size})
    ).status_code == 422


async def test_activation_failure_rolls_back_destination_jobs_and_audit(
    identity_client, issuer, database, identity_db
):
    pool, link = await reserved(identity_client, issuer)
    await identity_client.post(
        "/" + link["short_code"] + "/subscriptions", data={"email": "one@example.com"}
    )
    count = len(identity_db.audits)
    database.commit_failure = True
    response = await identity_client.patch(
        "/api/v1/links/" + link["id"],
        headers=bearer(issuer),
        json={"destination_url": "https://example.com/ready"},
    )
    assert response.status_code == 500
    assert len(identity_db.audits) == count and not identity_db.jobs
    assert "coming soon" in (await identity_client.get("/" + link["short_code"])).text


async def test_activation_retries_and_later_edits_queue_only_once(
    identity_client, issuer, identity_db
):
    pool, link = await reserved(identity_client, issuer)
    for email in ("One@EXAMPLE.com", "One@example.com", "two@example.com"):
        assert (
            await identity_client.post(
                "/" + link["short_code"] + "/subscriptions", data={"email": email}
            )
        ).status_code == 200
    for target in ("ready", "edit"):
        result = await identity_client.patch(
            "/api/v1/links/" + link["id"],
            headers=bearer(issuer),
            json={"destination_url": "https://example.com/" + target},
        )
        assert result.status_code == 200, result.text
    assert len(identity_db.jobs) == 2
    late = await identity_client.post(
        "/" + link["short_code"] + "/subscriptions", data={"email": "late@example.com"}
    )
    assert "This link is ready" in late.text and len(identity_db.subscriptions) == 2


async def test_disabled_link_requires_enabling_before_activation(identity_client, issuer):
    pool, link = await reserved(identity_client, issuer)
    path = "/api/v1/links/" + link["id"]
    assert (
        await identity_client.patch(path, headers=bearer(issuer), json={"is_active": False})
    ).status_code == 200
    assert (await identity_client.get("/" + link["short_code"])).status_code == 410
    assert (
        await identity_client.post(
            "/" + link["short_code"] + "/subscriptions", data={"email": "one@example.com"}
        )
    ).status_code == 410
    assert (
        await identity_client.patch(
            path, headers=bearer(issuer), json={"destination_url": "https://example.com/ready"}
        )
    ).status_code == 422
    assert (
        await identity_client.patch(
            path,
            headers=bearer(issuer),
            json={"destination_url": "https://example.com/ready", "is_active": True},
        )
    ).status_code == 200


async def test_delete_cancels_subscriptions_and_jobs(identity_client, issuer, identity_db):
    pool, link = await reserved(identity_client, issuer)
    await identity_client.post(
        "/" + link["short_code"] + "/subscriptions", data={"email": "one@example.com"}
    )
    await identity_client.patch(
        "/api/v1/links/" + link["id"],
        headers=bearer(issuer),
        json={"destination_url": "https://example.com/ready"},
    )
    assert (
        await identity_client.delete("/api/v1/links/" + link["id"], headers=bearer(issuer))
    ).status_code == 204
    assert not identity_db.jobs and not identity_db.subscriptions
    assert (await identity_client.get("/" + link["short_code"])).status_code == 404


async def test_anonymous_origin_email_and_host_validation(identity_client, issuer):
    _, link = await reserved(identity_client, issuer)
    path = "/" + link["short_code"] + "/subscriptions"
    assert (await identity_client.post(path, data={"email": "bad"})).status_code == 422
    assert (
        await identity_client.post(
            path, data={"email": "one@example.com"}, headers={"Origin": "https://evil.test"}
        )
    ).status_code == 403
    assert (
        await identity_client.get("/" + link["short_code"], headers={"Host": "foreign.test"})
    ).status_code == 404


async def test_generated_code_retry_is_bounded_and_atomic(
    identity_client, issuer, identity_db, monkeypatch
):
    monkeypatch.setattr(PublicCode, "generate", lambda *_: "collision")
    identity_db.reserve = reserve = AsyncMock(side_effect=LinkConflictError)
    result = await identity_client.post("/api/v1/pools", headers=bearer(issuer), json={"size": 1})
    assert result.status_code == 409 and reserve.await_count == 5
    assert not identity_db.pool_rows


async def test_create_code_retry_and_exhaustion(identity_client, issuer, identity_db):
    create = identity_db.create
    identity_db.create = create_mock = AsyncMock(side_effect=[LinkConflictError, LinkConflictError])
    result = await identity_client.post(
        "/api/v1/links",
        headers=bearer(issuer),
        json={"destination_url": "https://example.com", "short_code": "custom"},
    )
    assert result.status_code == 409 and create_mock.await_count == 1
    identity_db.create = create_mock = AsyncMock(side_effect=LinkConflictError)
    result = await identity_client.post(
        "/api/v1/links", headers=bearer(issuer), json={"destination_url": "https://example.com"}
    )
    assert result.status_code == 409 and create_mock.await_count == 5
    identity_db.create = create


@pytest.mark.parametrize("code", ["healthz", "readyz", "ReadyZ"])
async def test_issued_probe_names_remain_public_short_codes(
    identity_client, issuer, identity_db, code
):
    from dataclasses import replace

    _, link = await reserved(identity_client, issuer)
    key, row = next(iter(identity_db.links.items()))
    destination = "https://destination.example/active"
    identity_db.links[key] = replace(row, short_code=code, destination_url=destination)
    reply = await identity_client.get("/" + code)
    assert reply.headers["location"] == destination
    home = await identity_client.get("/")
    assert home.status_code == 303 and home.headers["location"] == "/dashboard/links"
