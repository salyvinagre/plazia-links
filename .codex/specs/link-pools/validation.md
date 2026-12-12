# Validation evidence

## December 7, 2026 review

| Check | Evidence |
| --- | --- |
| Fast gates | `make check`, `make docs-check` and `make test TEST_SUITE=architecture` passed. `make test` passed 256 tests. `make coverage` measured 89.18% coverage. |
| Public flows | The padded pixel URL returned 200 before the fix. The focused run passed 40 tests after the fix, including all three generated link lengths. |
| Scheduled jobs | The controlled-clock test reproduced 16 attempts after crossing the deadline and now finishes the single admitted attempt. All 11 worker unit tests passed. A disposable PG17 fixture exercised the actual cleanup adapter and verified retention of a recent fifth-attempt delivery and a recent terminal failure, plus removal of expired and stale unactivated subscriptions. |
| Source pins | `uv lock --check --offline` and 35 focused deployment and Identity tests passed against Plazia `2518bc7` and Identity `b9ab9f7` extracted at the declared revisions. The pinned Plazia package exposes the application subject and `links_operator` model relation. |
| Authorization model | `fga model test` passed the published model fixtures at `2518bc7` locally. 20 scenarios, 325 checks and 27 list-object assertions passed. |
| OpenAPI | `make openapi` generated a schema equal to the pre-review `5c509b9` schema across seven paths. IBM OpenAPI Validator 1.32.0 with the shared ruleset reported zero errors and 201 style warnings when run natively after Podman failed. |
| Operator help | Plan, deploy, smoke and destroy help rendered. The owner CLI and worker help confirmed the documented arguments. `make env-example` regenerated the declared selectors. |
| Packaging | `make build` produced a wheel and source distribution. `make image-plan` resolved the pinned bases and the PKI helper. The helper passed `sh -n`. |
| Full acceptance | `CONTAINER_CONNECTION=plazia-root make acceptance` passed 60 tests with disposable PostgreSQL 18.6, Redis, OpenFGA, Mailpit and Chromium. Fresh install and populated upgrade reached Flyway V7. The harness removed its containers and network. A separate volume inventory found no new volumes after teardown. |

## Earlier scheduled-job evidence

On November 18, the retained Compose and native Kubernetes job runners
delivered through isolated SMTP with the API stopped. A 451 response caused the
persisted 30-second retry, and separate cleanup removed an aged subscription
while retaining a fresh one. First delivery arrived 5.30 seconds after activation
in Compose and 5.60 seconds in Kubernetes. These runs used fixture Identity,
fresh PG18 and disposable services. The original measurements and earlier
acceptance snapshots are recorded in Git history at `5c509b9`.

## Live gates

The selected release still needs environment-specific evidence of Identity
enrollment and workload grants, PKI/Redis reachability, retained-job execution,
restore, collector ingestion and delivery to a production inbox. A local
source checkout does not establish a successful Gitea runner invocation.
[Deployment](../../../docs/DEPLOYMENT.md)
