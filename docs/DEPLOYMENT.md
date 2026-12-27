# Configuration and deployment

Start with the generated [environment example](../.env.example). Native
settings resolve explicit constructor input, guarded process secrets, process
overrides, the resolved TOML file, local `.env` and mounted secret files in
that order. Shared releases merge the declared TOML layers and pass the result
through `PLZK_CONFIG_FILE`. The configuration sections are `[app]`,
`[identity]` and `[worker]`. Keep credentials out of TOML and source control.
[Environment registry](../tools/environment.py)

| Consumer | Secret selectors |
| --- | --- |
| API | `PLZK_DATABASE_URL`, `PLZK_REDIS_URL`, `PLZK_OPENFGA_STORE_ID`, `PLZK_OPENFGA_MODEL_ID`, `PLZK_IDENTITY_CLIENT_SECRET` |
| Scheduled jobs and Delivery reader | `PLZK_WORKER_DATABASE_URL`, `PLZK_WORKER_DELIVERY_CLIENT_SECRET`, `PLZK_WORKER_DELIVERY_DPOP_PRIVATE_JWK` |
| Owner CLI and schema prepare/finish | `PLZK_SCHEMA_DATABASE_URL` |
| Flyway | `PLZK_FLYWAY_USER_TOML` |

Each secret accepts a `_FILE` binding. The PostgreSQL `links` claim issues
separate owner, API and worker credentials for the retained database.
Identity enrollment secrets are scoped to that database. The API role uses
tenant RLS and cannot read subscription addresses or mail jobs. The worker
uses its own Delivery OAuth client and DPoP key.

## Schema and V7 cutover

Select the admitted PostgreSQL 18 database using the owner DSN and its
provider-generated Flyway document. `make migrate` runs admission, migration,
Flyway validation and a catalog check. `make schema-check` only verifies.
Startup verifies the full packaged history, grants, security functions and
deletion cascades. Add a forward migration for changes to applied SQL.

V8 adds human-readable codes and the subscriber language. Apply V9 to a
verified upstream schema through V8. Use a fresh database for previews that
already installed the earlier Delivery-only V8. Stop prior
Links writers and Printer workers. Configure extra trusted issuer origins in
`[identity].machine_issuers`, use `--private-client` to configure the privacy
policy and configure Printer through its `[[access.credentials]]` block.
Keep the registered client IDs and secret contents. V7 adopts
`private_clients` and `client_private` vocabulary and migrates live receipt
fingerprints and snapshots atomically. Unrecognized live fingerprints abort the
upgrade. Codes, ownership, receipt keys and the original seven-day replay expiry
are retained. V9 adds the activation intent, Delivery receipt projection and
reader inbox. Restart both owners on matching revisions after verification.

```sh
make migrate
make schema-check
uv run --locked plazia-links bind-organization 0199a112-3456-7000-8000-000000000001 --name "Example organization"
```

The owner CLI also needs `PLZK_IDENTITY_ISSUER`. Its
`disable-organization` action denies future management requests for that
binding while public destinations remain available. A schema rollback restores
the prior database snapshot with its matching binary. Verify the restored
history and smoke-test the retained target before resuming writers.
[Owner command help](../help/migrate.txt)

## Release topology

From Root, run `plazia-tools deploy --repo-root ../plazia-links --release-env NAME`.
Use the isolated preview name, for example `mvp`. All fresh previews use the
standard remote target. Reconciliation keeps the existing deployment directory
when the selected controller has a matching retained admission.
No consumer environment file, client secret, model ID or grant ID is needed.
See the [preview procedure](../../plazia/docs/runbooks/promotion/deploy-preview.md#deploy-links-on-an-isolated-preview).

The shared build uses the locked source allowlist and catalog base images.
`make image-plan` inspects them. `make image` builds locally and
`make image-smoke` checks the resulting runtime. Uvicorn serves
`app.main:app` as UID 10001. [Containerfile](../ops/containers/Containerfile)

Native development uses loopback. Retained releases use the Compose release
overlay, the admitted PostgreSQL and shared-services networks, and ingress
for the API. Check `GET /readyz` directly on each private API authority to
verify database and required rate limiter admission. `GET /healthz` only checks
the process. The public host serves customer short codes at both paths.
Release smoke verifies the home redirect to `/dashboard/links`. The public origin is
`https://links-<environment>.liberalia.net` for preview and
`https://links.liberalia.net` for production. The API uses that origin plus
`/api/v1` for its audience. Production operations enter through the Plazia
root aggregate. Select a destination enabled by the
[release declaration](../.plazia/delivery.yaml).

The preview sessions dependency supplies the restricted Redis URL, CA endpoint,
root fingerprint and network bindings. The API uses the pinned root for TLS
Redis connections. Delivery workers fetch the same root over the PKI network
and use the shared egress network for HTTPS calls to Identity and Delivery.
Only the API joins ingress. Production supplies Redis and CA bindings through the root
release. The Identity dependency supplies the OpenFGA endpoint, store
and published model. Identity's hooks enroll the Links browser client, API
resource and Delivery client before startup. A missing retained credential
blocks deployment so the operator can recover its original custody.
[Identity ownership](IDENTITY.md#deployment-ownership)

Use `make plan help` to inspect release selectors. Plan and smoke are
read-only owner operations. Deploy may reconcile the client, database schema
and workload. Destroy removes the selected runtime through the shared release
owner. Confirm the retained environment and its release ID before mutating it.
Schema, Identity and scheduled-job admission have separate evidence.
[Validation](../.codex/specs/link-pools/validation.md)

## Worker and Delivery

The full preview release and its `runtime` unit both admit
`links-activation-email` every two minutes and `links-subscription-cleanup`
daily. The existing [release controller](../../plazia/ops/compose/nats/README.md)
binds both to the admission. Check the active plan for both operation names and
the current release ID. A missing controller binding blocks the deployment.

The passive Delivery dependency provides the transport and OAuth audience.
Root selects the sender and trusted issuers. Links never deploys Delivery or
reads its credentials. Keep these inputs out of the application environment file. A private endpoint can
have an independently registered audience. Identity resolves the exact resource
and scopes before startup. Check provider readiness separately.

Compose uses the retained image and the zero-replica
`activation-email` service. Kubernetes uses native Jobs. A native delivery
invocation is `uv run --locked python -m worker.run`. Use `--cleanup`
for a separate retention invocation. Delivery starts up to 16 attempts and
stops claiming new work after 90 seconds. An in-flight attempt can finish and
commit after that window.

The private `delivery-reader` service runs `python -m worker.run --read-events`.
It applies Delivery receipts to the admitted beneficiary partition and resumes
from the durable inbox checkpoint. The release selects the transport origin,
registered OAuth audience and sender. Identity supplies the dedicated client
credentials, beneficiary and DPoP key. The reader requests an installation for
`links.activation` using a stable key and partitions the inbox by the returned
consumer and beneficiary. It retries temporary outages with backoff. Check
for an active email agent with the configured sender before testing delivery.
A rejected grant or a different returned route requires owner investigation.
The worker replays the frozen activation intent and idempotency key after
an uncertain response. Remote admission and provider acceptance are separate.

Investigate queue age, due work and terminal failures using worker authority
without reading subscriber addresses. Fix transport configuration before any
targeted dead-letter replay. Cleanup removes delivered or dead subscriptions
after 30 days and stale subscriptions without eligible work after 365 days.
Deleting links removes their queued work.

## CI and telemetry

Gitea CI checks out the pinned shared Plazia and Identity sources alongside
Links. `PLAZIA_GIT_TOKEN` needs read access to all three repositories.
The workflow checks the credential before checkout and runs the same Make
lanes as local development. [CI declaration](../.github/workflows/check.yml)

Set `PLZK_TRUSTED_PROXY_IPS` to a JSON array containing the exact addresses of
immediate trusted proxies. Each must overwrite `X-Forwarded-For` or append its
observed client on the right. Keep ASGI proxy rewriting disabled.

### Telemetry

The API uses `PLZK_TELEMETRY_EXPORT_DRIVER`. Jobs use
`PLZK_WORKER_TELEMETRY_EXPORT_DRIVER`. The default is `noop`. Select `otel`
and configure the corresponding `*_TELEMETRY_OTLP_ENDPOINT` for the
collector. Both report `service.name=plazia-links` with distinct API and
worker instrumentation scopes. Telemetry failures are passive. Queue
gauges cover due work, terminal failures, oldest eligible age and leases.
