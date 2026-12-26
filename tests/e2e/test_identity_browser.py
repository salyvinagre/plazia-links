"""Real Chromium, PostgreSQL 18, Redis, OpenFGA and SMTP capture; local OAuth issuer."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx2
import pytest

from tests.identity_support import ORG_A, LinksIssuer

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        os.getenv("IDENTITY_E2E") != "1", reason="Dedicated acceptance infrastructure required"
    ),
]


@pytest.fixture(scope="module")
def live_application():
    from playwright.sync_api import sync_playwright

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    issuer = LinksIssuer(public_base=base)
    env = {
        **os.environ,
        "PLZK_ENVIRONMENT": "test",
        "PLZK_DATABASE_URL": os.environ["POSTGRES_TEST_URL"],
        "PLZK_IDENTITY_ISSUER": issuer.url,
        "PLZK_IDENTITY_AUDIENCE": "https://links.example.test/api/v1",
        "PLZK_IDENTITY_CLIENT_ID": issuer.identity.client.client_id,
        "PLZK_IDENTITY_CLIENT_SECRET": issuer.identity.client.client_secret,
        "PLZK_IDENTITY_PUBLIC_BASE_URL": base,
        "PLZK_IDENTITY_ALLOW_INSECURE_LOOPBACK": "true",
        "PLZK_RATE_LIMIT_ENABLED": "false",
    }
    root = Path(__file__).resolve().parents[2]
    subprocess.run(
        [sys.executable, "-m", "app.cli", "bind-organization", ORG_A, "--name", "Browser tenant"],
        cwd=root,
        env=env | {"PLZK_SCHEMA_DATABASE_URL": os.environ["POSTGRES_OWNER_TEST_URL"]},
        check=True,
        capture_output=True,
    )
    fga = os.environ["PLZK_OPENFGA_URL"]
    store = os.environ["PLZK_OPENFGA_STORE_ID"]
    tuple_key = {
        "user": "user:0199a112-3456-7000-8000-000000000003",
        "relation": "owner",
        "object": f"organization:{ORG_A}",
    }
    httpx2.post(
        fga + f"/stores/{store}/write",
        json={
            "writes": {"tuple_keys": [tuple_key]},
            "authorization_model_id": os.environ["PLZK_OPENFGA_MODEL_ID"],
        },
    ).raise_for_status()
    output = root / "output" / "playwright"
    output.mkdir(parents=True, exist_ok=True)
    with (output / "server-container.log").open("w+") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-access-log",
            ],
            cwd=root,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            for _ in range(150):
                if process.poll() is not None:
                    raise AssertionError((output / "server-container.log").read_text())
                try:
                    if (
                        httpx2.get(
                            base + "/readyz",
                            headers={"Host": "localhost"},
                            follow_redirects=False,
                            timeout=1.5,
                        ).status_code
                        == 200
                    ):
                        break
                except httpx2.HTTPError:
                    pass
                time.sleep(0.1)
            else:
                raise AssertionError("Server did not become ready")
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    yield base, issuer, browser
                finally:
                    browser.close()
        finally:
            process.terminate()
            process.wait(timeout=10)
            issuer.close()
            httpx2.post(
                fga + f"/stores/{store}/write",
                json={
                    "deletes": {"tuple_keys": [tuple_key]},
                    "authorization_model_id": os.environ["PLZK_OPENFGA_MODEL_ID"],
                },
            ).raise_for_status()


def _capture_mail(recipient, subject, text, html=None):
    """The disposable Mailpit fixture stands in for provider execution."""
    from email.message import EmailMessage
    from smtplib import SMTP

    message = EmailMessage()
    message["From"] = "links@example.com"
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(text)
    if html is not None:
        message.add_alternative(html, subtype="html")
    with SMTP("127.0.0.1", int(os.environ["SMTP_TEST_PORT"]), timeout=5) as client:
        client.send_message(message)


def test_reserve_subscribe_activate_and_delivery(live_application):
    import asyncio
    from datetime import UTC, datetime

    from playwright.sync_api import expect
    from shared_delivery.channels import BeneficiaryRequest
    from shared_delivery.messages import MessageReceiptResponse
    from shared_identity import BusinessId

    from app.contexts.links.adapters.repositories.sql.notifications import PostgresDeliveryQueue
    from app.contexts.links.application.workflows.notifications import ActivationEmailsWorkflow

    base, issuer, browser = live_application
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    page.goto(base + "/login")
    page.wait_for_url(base + "/dashboard/links")
    page.get_by_label("Pool name").fill("Early access")
    page.get_by_label("Number of links").fill("2")
    page.get_by_role("button", name="Reserve links").click()
    rows = page.get_by_role("row").filter(has_text="Awaiting destination")
    expect(rows).to_have_count(2)
    code = rows.first.locator("td").first.get_by_role("link").inner_text().strip("/")
    link = rows.first.get_by_role("link", name="Activate")
    screenshot = Path("output/playwright")
    page.screenshot(path=str(screenshot / "pool-container-desktop.png"), full_page=True)
    visitor_context = browser.new_context(viewport={"width": 390, "height": 844})
    visitor = visitor_context.new_page()
    visitor.route("https://example.com/ready", lambda route: route.fulfill(body="Ready"))
    visitor.goto(base + "/" + code)
    expect(visitor.get_by_role("heading", name="This link is coming soon")).to_be_visible()
    visitor.screenshot(path=str(screenshot / "waiting-container-mobile.png"), full_page=True)
    visitor.get_by_label("Email address").fill("subscriber@example.com")
    visitor.get_by_role("button", name="Notify me").click()
    expect(visitor.get_by_role("heading", name="You’re on the list")).to_be_visible()
    rows.first.locator("summary[aria-label]").click()
    link.click()
    page.get_by_label("Destination URL").fill("https://example.com/ready")
    for width in (320, 390, 768):
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.screenshot(path=str(screenshot / f"activation-container-{width}.png"), full_page=True)
    page.set_viewport_size({"width": 1280, "height": 900})
    with visitor.expect_request("https://example.com/ready", timeout=25000) as navigation:
        page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_role("heading", name="Links", exact=True)).to_be_visible()
    assert navigation.value.is_navigation_request()
    redirect = navigation.value.redirected_from
    assert redirect and redirect.url == base + "/" + code
    response = redirect.response()
    assert (
        response and response.status == 307 and response.headers["location"] == navigation.value.url
    )
    queue = PostgresDeliveryQueue(
        os.environ["POSTGRES_WORKER_TEST_URL"],
        beneficiary=BeneficiaryRequest(business_id=str(BusinessId.new())),
        sender="links@example.com",
        origin=base,
    )

    class FixtureDelivery:
        async def submit_delivery(self, request, *, idempotency_key):
            assert idempotency_key == request.request_ref
            await asyncio.to_thread(
                _capture_mail, request.recipient, request.subject, request.text_body
            )
            return MessageReceiptResponse(
                message_id="01900000-0000-7000-8000-000000000001",
                request_ref=request.request_ref,
                created_at=datetime.now(UTC),
                expires_at=request.expires_at,
                estimated_arrival_ms=0,
                retry_after_ms=0,
            )

    workflow = ActivationEmailsWorkflow(queue, FixtureDelivery())

    async def deliver():
        while await workflow.run_once():
            pass

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(asyncio.run, deliver()).result(timeout=30)
    messages = httpx2.get(os.environ["MAILPIT_TEST_URL"] + "/api/v1/messages").json()["messages"]
    matching = [
        message
        for message in messages
        if message["Subject"] == "Your link is ready"
        and any(recipient["Address"] == "subscriber@example.com" for recipient in message["To"])
    ]
    assert matching
    assert any(
        f"{base}/{code}"
        in httpx2.get(os.environ["MAILPIT_TEST_URL"] + f"/api/v1/message/{message['ID']}").json()[
            "Text"
        ]
        for message in matching
    )
    for width in (320, 390, 768):
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(base + "/dashboard/links")
        visited = page.get_by_role("row").filter(
            has=page.get_by_role("link", name="/" + code, exact=True)
        )
        counts = visited.locator("dl")
        expect(counts).not_to_be_visible()
        visited.locator("summary").first.click()
        visited.get_by_text("Statistics", exact=True).click()
        expect(counts).to_be_visible()
        assert counts.locator("dd").all_text_contents()[:3] == ["1", "1", "1"]
        page.keyboard.press("Escape")
        assert (
            visited.locator("[data-status]:visible").bounding_box()["y"]
            < (visited.get_by_role("link", name="/" + code, exact=True).bounding_box()["y"])
        )
        page.screenshot(path=str(screenshot / f"pool-container-{width}.png"), full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        for name in ("Sign out", "Reserve links"):
            bounds = page.get_by_role("button", name=name, exact=True).bounding_box()
            assert bounds and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width
    assert visitor.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert context.request.get(base + "/api/v1/links").status == 401
    page.get_by_role("button", name="Sign out").click()
    expect(page.get_by_role("heading", name="Signed out of Plazia Links")).to_be_visible()
    visitor_context.close()
    context.close()


def test_oauth_application_requires_the_links_operator_grant(live_application):
    base, issuer, _ = live_application
    subject = issuer.identity.machine.id
    token = issuer.authority.issue_machine_credential(
        issuer.identity.machine, issuer.identity.client, scopes=("links:read",)
    )
    headers = {"Authorization": "Bearer " + token}
    links = base + "/api/v1/links"
    assert httpx2.get(links, headers=headers).status_code == 403

    fga = os.environ["PLZK_OPENFGA_URL"]
    store = os.environ["PLZK_OPENFGA_STORE_ID"]
    model = os.environ["PLZK_OPENFGA_MODEL_ID"]
    endpoint = f"{fga}/stores/{store}/write"
    grant = {
        "user": f"application:{subject}",
        "relation": "links_operator",
        "object": f"organization:{ORG_A}",
    }
    httpx2.post(
        endpoint, json={"writes": {"tuple_keys": [grant]}, "authorization_model_id": model}
    ).raise_for_status()
    try:
        assert httpx2.get(links, headers=headers).status_code == 200
    finally:
        httpx2.post(
            endpoint, json={"deletes": {"tuple_keys": [grant]}, "authorization_model_id": model}
        ).raise_for_status()
    assert httpx2.get(links, headers=headers).status_code == 403


@pytest.mark.parametrize("width", [1280, 390])
def test_manage_pools_and_delete_a_selection(live_application, width):
    from playwright.sync_api import TimeoutError as BrowserTimeoutError
    from playwright.sync_api import expect

    base, _, browser = live_application
    context = browser.new_context(viewport={"width": width, "height": 900})
    page = context.new_page()
    page.goto(base + "/login")
    page.wait_for_url(base + "/dashboard/links")
    keep = f"Keep-container-{width}"
    page.get_by_label("Pool name").fill(keep)
    page.get_by_label("Number of links").fill("1")
    page.get_by_role("button", name="Reserve links").click()
    expect(page.get_by_role("heading", name=keep, exact=True)).to_be_visible()
    name = f"Manage-container-{width}"
    page.get_by_label("Pool name").fill(name)
    page.get_by_label("Number of links").fill("4")
    page.get_by_role("button", name="Reserve links").click()
    expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible()
    pool_url = page.url
    actions = page.get_by_label("Pool actions", exact=True)
    assert actions.evaluate(
        "element => [element.offsetWidth, element.offsetHeight]"
    ) == page.locator("tbody summary").first.evaluate(
        "element => [element.offsetWidth, element.offsetHeight]"
    )
    items = page.locator("[data-select-link]")
    expect(items).to_have_count(4)
    for item in items.all():
        expect(item).to_be_hidden()
    expect(page.get_by_label("Rename pool")).to_be_hidden()
    expect(page.locator("#delete-selection")).to_be_hidden()
    page.screenshot(
        path=f"output/playwright/pool-actions-container-{width}.png",
        full_page=True,
        animations="disabled",
    )
    actions.focus()
    actions.press("Enter")
    expect(page.get_by_role("button", name="Delete links", exact=True)).to_be_visible()
    actions.press("Escape")
    expect(actions).to_be_focused()
    expect(page.get_by_role("button", name="Delete links", exact=True)).to_be_hidden()
    actions.click()
    page.screenshot(
        path=f"output/playwright/pool-menu-container-{width}.png",
        full_page=True,
        animations="disabled",
    )
    actions.press("Tab")
    expect(page.get_by_role("button", name="Rename pool", exact=True)).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_label("Rename pool")).to_be_focused()
    page.get_by_label("Rename pool").fill("Cancelled name")
    page.get_by_role("link", name="Cancel", exact=True).click()
    expect(page.get_by_label("Rename pool")).to_be_hidden()
    expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible()
    actions.click()
    page.get_by_role("button", name="Rename pool", exact=True).click()
    page.get_by_label("Rename pool").fill(name + "-renamed")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_role("heading", name=name + "-renamed", exact=True)).to_be_visible()
    assert page.url == pool_url
    expect(page.get_by_label("Rename pool")).to_be_hidden()
    actions.click()
    page.get_by_role("button", name="Delete links", exact=True).click()
    expect(items.first).to_be_focused()
    deleting = page.get_by_role("button", name="Delete selected")
    expect(deleting).to_be_disabled()
    page.get_by_label("Select all links", exact=True).check()
    expect(page.get_by_text("All 4 selected", exact=True)).to_be_visible()
    expect(items.first).to_be_disabled()
    page.get_by_label("Select all links", exact=True).uncheck()
    items.nth(0).check()
    items.nth(1).check()
    expect(page.get_by_text("2 selected", exact=True)).to_be_visible()
    assert page.get_by_label("Select all links", exact=True).evaluate(
        "element => element.indeterminate"
    )
    page.get_by_role("button", name="Cancel selection", exact=True).click()
    expect(actions).to_be_focused()
    expect(page.locator("#delete-selection")).to_be_hidden()
    for item in items.all():
        expect(item).to_be_hidden()
        expect(item).not_to_be_checked()
    actions.click()
    page.get_by_role("button", name="Delete links", exact=True).click()
    expect(deleting).to_be_disabled()
    items.nth(0).check()
    items.nth(1).check()
    selected = [items.nth(i).input_value() for i in (0, 1)]
    remaining = [items.nth(i).input_value() for i in (2, 3)]
    page.screenshot(
        path=f"output/playwright/pool-management-container-{width}.png",
        full_page=True,
        animations="disabled",
    )
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.once("dialog", lambda dialog: dialog.dismiss())
    with pytest.raises(BrowserTimeoutError):
        with page.expect_request(
            lambda request: request.method == "POST" and "/dashboard/links/delete" in request.url,
            timeout=500,
        ):
            deleting.click()
    expect(items).to_have_count(4)
    expect(page.get_by_text("2 selected", exact=True)).to_be_visible()
    page.once("dialog", lambda dialog: dialog.accept())
    deleting.click()
    expect(items).to_have_count(2)
    assert page.url == pool_url
    assert [item.input_value() for item in items.all()] == remaining
    assert not set(selected) & set(remaining)
    expect(page.get_by_text("2 links in this pool", exact=True)).to_be_visible()
    expect(page.locator("#delete-selection")).to_be_hidden()
    expect(items.first).to_be_hidden()
    row = page.locator("tbody tr").first
    row.locator("summary").first.click()
    page.once("dialog", lambda dialog: dialog.dismiss())
    row.get_by_role("button", name="Delete", exact=True).click()
    expect(items).to_have_count(2)
    page.once("dialog", lambda dialog: dialog.accept())
    row.get_by_role("button", name="Delete", exact=True).click()
    expect(items).to_have_count(1)
    actions.click()
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="Delete pool", exact=True).click()
    page.wait_for_url(base + "/dashboard/links")
    expect(page.get_by_role("link", name=name + "-renamed")).to_have_count(0)
    page.get_by_label("Link actions", exact=True).click()
    page.get_by_role("button", name="Delete links", exact=True).click()
    expect(page.locator("[data-select-link]").first).to_be_visible()
    page.get_by_role("button", name="Cancel selection", exact=True).click()
    expect(page.get_by_label("Link actions", exact=True)).to_be_focused()
    expect(page.locator("[data-select-link]").first).to_be_hidden()
    page.get_by_role("link", name=keep + " 1", exact=True).click()
    expect(page.locator("[data-select-link]")).to_have_count(1)
    # Newer pools push the surviving pool beyond the first navigation page.
    import psycopg
    from shared_identity import OrganizationId

    from app.kernel.ids import PoolId

    ids = [PoolId.new().uuid for _ in range(100)]
    with psycopg.connect(os.environ["POSTGRES_OWNER_TEST_URL"]) as connection:
        connection.cursor().executemany(
            "INSERT INTO links.pools (id, organization_id, name) VALUES (%s, %s, %s)",
            [(id, OrganizationId(ORG_A).uuid, f"Navigation {i}") for i, id in enumerate(ids)],
        )
    try:
        page.goto(base + "/dashboard/links")
        page.get_by_role("link", name="Next pools", exact=True).click()
        page.get_by_role("link", name=keep + " 1", exact=True).click()
        expect(page.get_by_role("heading", name=keep, exact=True)).to_be_visible()
        assert "pool_page=2" in page.url
        actions.click()
        page.get_by_role("button", name="Rename pool", exact=True).click()
        page.get_by_label("Rename pool").fill(keep + "-renamed")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_role("heading", name=keep + "-renamed", exact=True)).to_be_visible()
        assert "pool_page=2" in page.url
        expect(page.get_by_role("link", name="Previous pools", exact=True)).to_be_visible()
        expect(page.get_by_label("Rename pool")).to_be_hidden()
        page.screenshot(
            path=f"output/playwright/pool-navigation-container-{width}.png",
            full_page=True,
            animations="disabled",
        )
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        actions.click()
        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_role("button", name="Delete pool", exact=True).click()
        page.wait_for_url(base + "/dashboard/links?pool_page=2")
        expect(page.get_by_role("heading", name=keep + "-renamed", exact=True)).to_have_count(0)
        # All means the matching collection, including links beyond the visible page.
        across = f"Across-container-{width}"
        page.get_by_label("Pool name").fill(across)
        page.get_by_label("Number of links").fill("21")
        page.get_by_role("button", name="Reserve links").click()
        expect(page.get_by_role("heading", name=across, exact=True)).to_be_visible()
        expect(items).to_have_count(20)
        actions.click()
        page.get_by_role("button", name="Delete links", exact=True).click()
        for item in items.all():
            item.check()
        expect(page.get_by_text("20 selected", exact=True)).to_be_visible()
        expect(page.get_by_label("Select all links", exact=True)).not_to_be_checked()
        page.get_by_label("Select all links", exact=True).check()
        expect(page.get_by_text("All 21 selected", exact=True)).to_be_visible()
        expect(items.first).to_be_disabled()
        page.once("dialog", lambda dialog: dialog.accept())
        deleting.click()
        expect(
            page.get_by_role("heading", name="No links in this pool", exact=True)
        ).to_be_visible()
        expect(page.get_by_role("heading", name=across, exact=True)).to_be_visible()
        actions.click()
        expect(page.get_by_role("button", name="Delete links", exact=True)).to_have_count(0)
        page.get_by_label("Pool name").fill(f"Global-container-{width}")
        page.get_by_label("Number of links").fill("21")
        page.get_by_role("button", name="Reserve links").click()
        expect(
            page.get_by_role("heading", name=f"Global-container-{width}", exact=True)
        ).to_be_visible()
        page.get_by_role("link", name="All links", exact=True).click()
        expect(items).to_have_count(20)
        page.get_by_label("Link actions", exact=True).click()
        page.get_by_role("button", name="Delete links", exact=True).click()
        all_links = page.get_by_label("Select all links", exact=True)
        total = int(all_links.get_attribute("data-total"))
        assert total > 20
        all_links.check()
        expect(page.get_by_text(f"All {total} selected", exact=True)).to_be_visible()
        page.once("dialog", lambda dialog: dialog.accept())
        deleting.click()
        expect(page.get_by_role("heading", name="No links yet", exact=True)).to_be_visible()
    finally:
        with psycopg.connect(os.environ["POSTGRES_OWNER_TEST_URL"]) as connection:
            connection.execute("DELETE FROM links.pools WHERE id = ANY(%s)", (ids,))
        context.close()


def test_pixel_create_embed_capture_and_revoke(live_application):
    from playwright.sync_api import expect

    base, _, browser = live_application
    context = browser.new_context(
        viewport={"width": 1280, "height": 900}, permissions=["clipboard-read", "clipboard-write"]
    )
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base + "/login")
    page.wait_for_url(base + "/dashboard/links")
    page.get_by_role("link", name="Pixels", exact=True).click()
    expect(page.get_by_role("heading", name="Pixels", exact=True)).to_be_visible()
    assert page.evaluate("document.fonts.ready.then(() => document.fonts.check('600 14px Inter'))")
    page.get_by_label("Delivery reference").evaluate("element => element.maxLength = 300")
    page.get_by_label("Delivery reference").fill("x" * 201)
    page.get_by_role("button", name="Create pixel", exact=True).click()
    expect(page.get_by_role("alert").filter(has_text="Use a delivery reference")).to_be_visible()
    expect(page.get_by_label("Delivery reference")).to_be_focused()
    reference = "delivery-container"
    page.get_by_label("Delivery reference").fill(reference)
    page.get_by_role("button", name="Create pixel", exact=True).click()
    card = page.get_by_role("article").filter(
        has=page.get_by_role("heading", name=reference, exact=True)
    )
    expect(card).to_have_count(1)
    expect(card.locator("dd").first).to_have_text("0")
    embed = card.locator("textarea").input_value()
    image_url = embed.split('src="', 1)[1].split('"', 1)[0]
    assert image_url.startswith(base + "/pixels/")
    assert 'width="1" height="1" alt=""' in embed
    # Pixel coverage uses an external test sender in the disposable inbox.
    _capture_mail("recipient@example.com", reference, "Tracking fixture", embed)
    mail = os.environ["MAILPIT_TEST_URL"]
    messages = httpx2.get(mail + "/api/v1/messages").json()["messages"]
    captured = next(message for message in messages if message["Subject"] == reference)
    html = httpx2.get(mail + "/api/v1/message/" + captured["ID"]).json()["HTML"]
    assert embed in html
    # Dashboard HTML contains text only, so listing and copying never count as opens.
    assert page.locator('img[src*="/pixels/"]').count() == 0
    actions = card.locator("summary[aria-label]")
    card.get_by_text("Embed code", exact=True).click()
    card.get_by_role("button", name="Copy embed code").click()
    expect(card.get_by_role("status")).to_have_text("Copied")
    assert page.evaluate("navigator.clipboard.readText()") == embed
    page.evaluate(
        "() => { navigator.clipboard.writeText = () => Promise.reject(new Error('denied')); }"
    )
    card.get_by_role("button", name="Copy embed code").click()
    expect(card.get_by_role("status")).to_have_text("Select and copy the embed code.")
    expect(card.locator("textarea")).to_be_focused()
    assert card.locator("textarea").evaluate(
        "element => element.selectionEnd - element.selectionStart"
    ) == len(embed)
    assert context.request.head(image_url).status == 200
    page.reload()
    expect(card.locator("dd").first).to_have_text("0")
    # A real Chromium image decoder loads the same HTML that an external email embeds.
    viewer = context.new_page()
    viewer.set_content(html)
    image = viewer.locator("img")
    expect(image).to_have_js_property("naturalWidth", 1)
    expect(image).to_have_js_property("naturalHeight", 1)
    page.reload()
    expect(card.locator("dd").first).to_have_text("1")
    expect(card.locator("dd").nth(1)).not_to_have_text("—")
    expect(card.locator("dd").nth(2)).not_to_have_text("—")
    page.get_by_role("button", name="Create pixel", exact=True).click()
    unnamed = page.get_by_role("article").filter(has=page.get_by_role("heading", name="Pixel "))
    expect(unnamed).to_have_count(1)
    assert unnamed.get_by_role("heading").text_content() != "Tracking pixel"
    unnamed.locator("summary[aria-label]").click()
    page.once("dialog", lambda dialog: dialog.accept())
    unnamed.get_by_role("button", name="Delete pixel").click()
    expect(unnamed).to_have_count(0)
    for width in (1280, 320, 390, 768):
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        for button in (
            page.get_by_role("button", name="Sign out"),
            page.get_by_role("button", name="Create pixel"),
        ):
            bounds = button.bounding_box()
            assert bounds and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width
        page.screenshot(path=f"output/playwright/pixels-container-{width}.png", full_page=True)
        if width >= 640:
            field = page.get_by_label("Delivery reference").bounding_box()
            action = page.get_by_role("button", name="Create pixel", exact=True).bounding_box()
            assert field and action and abs(field["y"] - action["y"]) < 1
        card.get_by_text("Embed code", exact=True).click()
        page.screenshot(path=f"output/playwright/pixel-embed-container-{width}.png", full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        card.get_by_text("Embed code", exact=True).click()
        actions.click()
        expect(card.get_by_role("button", name="Delete pixel")).to_be_visible()
        page.screenshot(path=f"output/playwright/pixel-menu-container-{width}.png", full_page=True)
        page.keyboard.press("Escape")
        expect(actions).to_be_focused()
    import psycopg
    from shared_identity import OrganizationId

    from app.contexts.links.domain.pixel import PixelCode

    codes = [PixelCode.generate() for _ in range(20)]
    with psycopg.connect(os.environ["POSTGRES_OWNER_TEST_URL"]) as connection:
        connection.cursor().executemany(
            "INSERT INTO links.pixels (organization_id,code,reference) VALUES (%s,%s,%s)",
            [(OrganizationId(ORG_A).uuid, code, "Pagination fixture") for code in codes],
        )
    try:
        page.reload()
        page.get_by_role("link", name="Next", exact=True).click()
        expect(card).to_have_count(1)
        expect(page.get_by_text("Page 2", exact=True)).to_be_visible()
        actions.click()
        page.once("dialog", lambda dialog: dialog.dismiss())
        card.get_by_role("button", name="Delete pixel").click()
        expect(card).to_have_count(1)
        page.once("dialog", lambda dialog: dialog.accept())
        card.get_by_role("button", name="Delete pixel").click()
        expect(card).to_have_count(0)
        page.wait_for_url(base + "/dashboard/pixels")
        expect(page.get_by_role("article")).to_have_count(20)
        assert context.request.get(image_url).status == 404
        assert errors == []
    finally:
        with psycopg.connect(os.environ["POSTGRES_OWNER_TEST_URL"]) as connection:
            connection.execute("DELETE FROM links.pixels WHERE code = ANY(%s)", (codes,))
        context.close()
