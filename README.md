# Plazia Links

Reserve organization-owned short links, share them before their destinations
exist and notify subscribers when the owner activates them. Sending
applications can create independent email tracking pixels.

## Development

Requires Python 3.14, uv 0.12.21 and the sibling `plazia/packages` checkout.
The runtime uses PostgreSQL 18, Redis and an Identity OAuth client with the
portfolio OpenFGA organization model.
[Environment example](.env.example) · [Local configuration](docs/DEPLOYMENT.md)

```sh
make bootstrap
make check
make test
make acceptance
```

`make` lists targets. `make check help CHECK_TOOL=normalizers` describes a
specific lane. `make check CHECK_TOOL=all` adds generated OpenAPI and broader
diagnostics. `make test` defaults to the fast suite. Select another with
`TEST_SUITE`, or filter pytest with `TEST_FLAGS`. `make acceptance` runs a
fixed suite against disposable PostgreSQL, Redis, OpenFGA, Mailpit and
Chromium with a signed Identity fixture. `make coverage` writes
`coverage.crap.json` for the CRAP diagnostic. [Quality lanes](.plazia/quality.yaml)

Start the API with `uv run --locked uvicorn app.main:app --port 8000 --no-proxy-headers`. Open
`/login` to reserve links. Share a public URL and use **Activate** to assign its
destination. The pool menu lets owners rename or delete the pool, or select
links for deletion. **Select all links** covers every page in the current pool
or across the organization in **All links**.

The UI uses Jinja, HTMX, Tailwind and daisyUI. Run `make frontend` after
editing templates or styles. The build reuses pinned tools in `.cache/ui` and
writes the static assets shipped with the application.
[Asset provenance](app/static/brand/README.md)

## Management API

Generated `/openapi.json` owns the typed contract. Requests require the
corresponding scope, an active organization binding and OpenFGA permission.
The verified token selects the organization. [Identity contract](docs/IDENTITY.md)

| Resource under `/api/v1` | Operations and scopes |
| --- | --- |
| `/pools`, `/pools/{pool_id}` | GET `pools:read`, POST `pools:create`, PATCH `pools:update`, DELETE `pools:delete` |
| `/links`, `/links/{link_id}` | GET `links:read`, POST `links:create`, PATCH `links:update`, DELETE `links:delete` |
| `/pixels`, `/pixels/{pixel_id}` | GET `pixels:read`, POST `pixels:create`, DELETE `pixels:delete` |
| `/statistics` | GET `statistics:read` |

Every protected write takes an `Idempotency-Key` of 1–128 ASCII letters,
digits or `-_.:`. Retry with the same key and payload to get the original
result with `Idempotency-Replayed: true`. Changed payloads return 409.
Collections take `limit` (1–100) and an opaque `token`. Follow their HAL
`self`, `first` and `next` links. Concurrent writes can move page contents.

POST `/api/v1/pools` with `{"size":12,"name":"Upcoming launch"}` reserves 12
links and returns the pool ID and canonical `Location`. GET
`/api/v1/links?pool_id=<pool_id>` lists its links. PATCH a link with
`{"destination_url":"https://example.com/launch"}` to activate it and enqueue
prior subscriptions. PATCH a pool with `{"name":null}` to clear its name.

DELETE `/api/v1/links` accepts 1–100 distinct `ids` query values or
`all=true`, with an optional `pool_id` restriction. A bad selection returns
422. Missing or foreign explicit IDs and pool mismatches return 404 without
partial deletion. Success returns 204. Bulk link deletion keeps the pools.

## Public links and statistics

An active `/{code}` redirects with 307. A reserved link serves the waiting page
and accepts a form email at `POST /{code}/subscriptions`. Disabled links return
410 and unknown valid codes return 404. Generated codes have 8, 20 or 32
characters. Lookup preserves case and rejects surrounding whitespace.

Management reads project redirects, waiting views, retained subscribers and
UTC timestamps per link, pool or organization. Public GET requests are counted
with a 250 ms budget. Repeats and bots count. Capture failures can leave gaps.
Links stores aggregate counts without visitor identifiers. Deletion removes the
associated statistics and subscriptions. An unavailable statistics read returns
503 with `statistics_unavailable`.

## Email pixels

POST `/api/v1/pixels` with an optional `reference` of up to 200 characters.
Use an opaque delivery reference and keep the returned pixel UUIDv7 with the
message. Embed the returned `image_url` in the email's HTML part.

```html
<img src="https://links.liberalia.net/pixels/PUBLIC_CODE.gif" width="1" height="1" alt="">
```

The route serves a transparent GIF with `Cache-Control: no-store`. HEAD and
malformed codes do not count. Read the total requests and first/last request
times through the API or the Pixels dashboard. In the dashboard, expand
**Embed code** to copy the snippet. An image fetch records a request. Human
readership is outside that measurement.

## Release and operations

[Deployment and scheduled jobs](docs/DEPLOYMENT.md) covers schema upgrades,
trust bindings and Delivery. [Architecture](docs/ARCHITECTURE.md) covers CQRS and
storage. [Requirements](.codex/specs/link-pools/spec.md) and
[validation](.codex/specs/link-pools/validation.md) record acceptance scope.
Routine CI runs on Gitea and reports back to the exact GitHub commit.
[CI owner](https://git.home.arpa/salyvinagre/plazia-metal/src/branch/main/gitea-sync)
