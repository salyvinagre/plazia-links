# Plazia Links

Reserve organization-owned short links, share them before a destination exists, and notify subscribers when the owner activates them. Create independent tracking pixels for emails sent by your applications.

Requires Python 3.14, uv 0.12.21, PostgreSQL 18, Redis, an Identity OAuth client and the portfolio OpenFGA organization model. Shared Python packages are consumed from the sibling plazia/packages checkout. Review the generated .env.example and supply process-owned secrets and provider bindings; all application selectors start with PLZK_.

```sh
uv tool run --from uv==0.12.21 uv sync --locked
make check
make test
make coverage
make acceptance
```

`make` or `make help` shows the grouped target index without requiring uv,
Python or service configuration. `make <target> help` shows guidance without
running that target; for example, `make check help CHECK_TOOL=normalizers`.

`make check` defaults to the offline `fast` lane: lint, formatting, types,
normalizers, environment declarations, Actions and Make-help policy, and Markdown links. Select a shared tool with
`make check CHECK_TOOL=links CHECK_FLAGS='README.md'`, or use `CHECK_TOOL=all`
for the broader diagnostics, including freshly generated OpenAPI validation.
Checks and suites are declared in `.plazia/quality.yaml`. `make test` accepts
`TEST_SUITE=fast|unit|architecture|integration|acceptance|all` and forwards
pytest arguments with `TEST_FLAGS='-k pagination'`. Flags apply to direct pytest
steps; the acceptance harness runs its fixed suite. The integration suite
requires configured test services; acceptance provisions its own disposable services.
`make preflight` runs the fast checks and one fast test pass within 285 seconds.
`make hardening-checks` collects coverage once, then runs the broader diagnostics;
CRAP is currently deferred from this combined gate. Coverage supports the `fast` suite and writes the ignored
`coverage.crap.json` report; `CHECK_TOOL=crap` reads that report without running tests.

The acceptance lane creates isolated local PostgreSQL, Redis, OpenFGA and Mailpit containers, migrates with pinned Flyway, exercises real Chromium and removes its test resources. It uses a local signed OAuth fixture. It does not establish live Identity provisioning or production inbox delivery.

Start the API with uv run uvicorn app.main:app --port 8000 and the persistent worker with uv run python -m worker.run. /login opens the organization management interface. Reserve 1–100 links, share a public URL, then use Activate to assign a valid HTTP(S) destination. Visitors receive one activation email for that link.

Use the pool navigation pages to reach all reserved pools. Choose a pool to inspect
its links. The three-dot “Pool actions” menu offers “Rename pool”, “Delete links”
and “Delete pool”. “Delete links” reveals checkboxes: select individual links or
“Select all links”, then confirm “Delete selected”. Selecting all covers every
page in the current pool, or the entire organization in All links. Clear that
choice to select individual links on the visible page. “Cancel selection” clears the
selection and hides the controls. “Link actions” offers the same selection mode
in All links. Deletion also removes subscriptions and queued notifications;
other pools and unselected links remain.

The interface uses server-rendered Jinja templates, HTMX, Tailwind CSS and daisyUI.
Its assets follow the [daisyUI Django installation approach](https://daisyui.com/docs/install/django/):
the standalone Tailwind executable compiles local daisyUI bundles, without Node.js or npm.
Run `make frontend` after editing templates or `app/static/css/identity.source.css`.
The CSS entry point imports `theme.css` for brand tokens, `base.css` for typography
and shared helpers, and `links.css` for the responsive table. Use daisyUI components
and Tailwind utilities in templates for ordinary layout; keep custom CSS in these
focused files rather than overriding every component.
The build downloads pinned, checksum-verified assets into `.cache/ui`, reuses them on
subsequent builds, and writes the CSS and HTMX script under `app/static`. These compiled
files ship with the Python application. The Plazia theme and Links logo follow the
Company brand book, edition 1.3; see `app/static/brand/README.md` for asset provenance.

| API | Capability |
| --- | --- |
| POST /api/v1/pools | pools:create |
| GET /api/v1/pools | pools:read |
| GET /api/v1/pools/{pool_id} | pools:read |
| GET /api/v1/statistics | statistics:read |
| PATCH /api/v1/pools/{pool_id} | pools:update |
| DELETE /api/v1/pools/{pool_id} | pools:delete |
| GET /api/v1/links?pool_id=lpl_… | links:read |
| POST /api/v1/links | links:create |
| GET /api/v1/links/{link_id} | links:read |
| PATCH /api/v1/links/{link_id} | links:update |
| DELETE /api/v1/links/{link_id} | links:delete |
| DELETE /api/v1/links?ids=lnk_…&ids=lnk_… | links:delete |
| DELETE /api/v1/links?all=true[&pool_id=lpl_…] | links:delete |
| POST /api/v1/pixels | pixels:create |
| GET /api/v1/pixels | pixels:read |
| GET /api/v1/pixels/{pixel_id} | pixels:read |
| DELETE /api/v1/pixels/{pixel_id} | pixels:delete |

Each management request also requires OpenFGA organization authority and an active local binding. Pool ownership comes exclusively from the verified org claim. Pool creation returns its id, name and size; its Location header identifies the canonical pool read. List its links with the pool_id filter. PATCH destination_url activates a reserved link. POST /{code}/subscriptions accepts a form email. Disabled links return 410, unknown links 404, reserved links a waiting page, and active links 307.

Pool PATCH accepts only `{"name": "Upcoming launch"}`; `null` clears the name.
Bulk DELETE accepts either 1–100 distinct `ids` query values or `all=true`, with
an optional `pool_id` restriction. All selects matching links across every page
when the command executes, including standalone links in the organization view;
the pools remain. Combining IDs with all or omitting both is rejected. Any
missing, foreign or mismatched explicit link or pool produces 404 without
deleting other links. Successful deletion returns 204. Invalid
selections return 422; changed idempotency payloads return 409. Generated
`/openapi.json` is the authoritative typed request/response contract.

Every protected POST, PATCH and DELETE requires an `Idempotency-Key` of 1–128 ASCII letters, digits or `-_.:`. Retry the same operation with the same key and payload to receive its original result, with `Idempotency-Replayed: true`. A changed payload conflicts with 409. Receipts, state, audit and activation jobs commit together; failed commands leave no receipt. Authority and the active organization binding are checked again on replay. Browser forms carry their own hidden keys.

Collections accept `limit` (1–100), an opaque `token` and the optional link `pool_id` filter. Follow their shared HAL `self`, `first` and `next` links. Tokens bind the caller, organization, issuer, filter and limit. Navigation uses bounded offsets; concurrent inserts/deletes can move page contents. The OAuth resource audience is the canonical HTTPS `/api/v1` base.

Management GETs for links and pools include a `statistics` object. The new
`GET /api/v1/statistics` returns the organization's aggregate across all retained
links and all pages. Each object contains `redirects`, `waiting_views`, `subscribers`, nullable
`last_visited_at`, `tracked_from` and `as_of` (UTC timestamps). Pool totals cover
all its links; per-link totals appear on each listed or individually read link.
`subscribers` counts current retained subscriptions, including delivered subscribers
until the existing retention cleanup removes them. The dashboard presents these
figures in the Statistics menu.
Mutation and idempotency replay
responses keep their original representation without statistics.

These are successful public GET request counts: repeated and automated
requests count, while HEAD, missing/disabled links, subscription POSTs and
management reads do not. Redirects do not prove that the destination loaded.
Collection starts with Flyway V3; earlier traffic is unknown. Capture gets a
250 ms attempt and fails open, so counts may be incomplete. This statistics
model retains no IP address, user agent, referrer, visitor identifier or individual
visit record. Subscriber counts expose no recipient identities.
Deleting a link or pool deletes its aggregates and reduces the retained totals.
Unavailable statistics return 503 with `statistics_unavailable`, rather than
inventing zeros. Statistics reads require the same organization authority and
`statistics:read` scope; no caller-supplied tenant is accepted.

Email pixels have their own lifecycle under `/api/v1/pixels`. POST accepts an
optional `reference` of up to 200 characters and requires `Idempotency-Key`.
Create one per delivery and keep its canonical `lpx_` ID associated with the
message in the sending application. Use an opaque delivery reference instead of
a recipient address. Creation returns `id`, `reference`, `image_url` and
`created_at`; it replays the original result without changing statistics.
GET collection/item reads add `statistics.requests`, `first_requested_at`,
`last_requested_at` and `as_of`. Timestamps are UTC and request times are null
before any capture. Collection reads use the same `limit`, opaque `token` and
HAL navigation as links. DELETE requires a key and removes the pixel and its
aggregate; the public URL then returns 404. Authority uses the existing
`pixels:read/create/delete` capabilities and verified organization binding.

Embed the returned URL in the HTML part of an email:

```html
<img src="https://links.liberalia.net/pixels/PUBLIC_CODE.gif" width="1" height="1" alt="">
```

The public image route is a delivery surface alongside short URLs, outside the
versioned management API. It serves a transparent GIF with `no-store`, without
redirecting or setting cookies. HEAD resolves the image but does not count.
Capture is atomic and best effort, with a 250 ms budget; recording failures
preserve image delivery. Request counts include repeated or automated fetches.
Image fetching does not establish a human read: clients may prefetch or block
images, and forwarded emails keep their original pixel. Links stores no visitor
IP, user agent or recipient address in pixel data. Open the Pixels dashboard,
create a pixel, expand **Embed code** and choose **Copy embed code**. Its card
shows counts/timestamps without loading the image itself. The three-dot menu
deletes a pixel after confirmation. Activation notifications continue to use
their existing email flow.

This is a fresh-schema cutover from inherited storage; verified Flyway versions
upgrade through forward migrations. Removed inherited marketing/authentication/workspace routes have no compatibility mode. See [architecture](docs/ARCHITECTURE.md), [configuration and deployment](docs/DEPLOYMENT.md), [Identity contract](docs/IDENTITY.md), [implementation packet](.codex/specs/link-pools/spec.md), and [validation evidence](.codex/specs/link-pools/validation.md).

Configuration and releases use shared Plazia tooling. Shared activation remains pending Identity deployment and worker qualification; see
[deployment ownership and admission](docs/DEPLOYMENT.md). Owner commands require
`PLZK_SCHEMA_DATABASE_URL`; worker Delivery settings use `PLZK_WORKER_`. See the [deployment guide](docs/DEPLOYMENT.md#worker-and-delivery).

## Continuous integration

GitHub remains primary and `origin`. Ordinary CI is defined once in
`.github/workflows`, runs on Gitea after synchronized GitHub branch changes and
returns its result to the exact GitHub commit. Ordinary jobs are skipped on
GitHub. Source sync, credential activation, status reporting and recovery are
owned by [plazia-metal](https://git.home.arpa/salyvinagre/plazia-metal/src/branch/main/gitea-sync).
Publication, signing and deployment retain their existing gates. Native Make
commands remain available for local verification.
