# Architecture

## Boundaries

HTTP and CLI adapters dispatch intents through the shared `CommandBus` and
`QueryBus`. The platform `Container` assembles handlers, ports, PostgreSQL
units of work and runtime providers. Domain and application code depend on the
kernel and published context contracts. Queries use read-only transactions.
The worker owns its own composition and database credential.

Domain normalizers validate exact link and pixel codes and redirect targets.
The same declarations govern drafts, patches and public command/query inputs
through `AnnotatedFields`. Transport schemas publish the wire shape and bounds.
Cross-field rules live on the owning domain object or command.

Links publishes lowercase hyphenated UUIDv7s for links, pools and pixels.
Subscription IDs remain internal UUIDs. Organization IDs come from
`shared_identity`. PostgreSQL stores UUIDs. Public codes are case-sensitive
lookup keys for URLs and stay stable across activation and edits.

## Authority and persistence

The access context requires the token capability, OpenFGA authority and an active
binding for the verified issuer and organization. PostgreSQL RLS uses the
transaction-local `plazia.organization_id` selector. Client-private resources
also bind to the verified client ID. [Identity contract](IDENTITY.md)

Protected mutations serialize on receipts scoped by issuer, organization,
subject, command and key. Fingerprints cover canonical inputs. Receipts,
resource changes, audit context and activation jobs commit together. Queries
return current read projections and use shared HAL pagination. Replays return
the original mutation snapshot after checking current authority.

Flyway owns the access, links and platform schemas. Startup verifies the
complete packaged history, ownership, grants, tenant policies and deletion
cascades. Public queries and commands use narrow security-definer functions with
fixed search paths and revoked PUBLIC execution. The API can count retained
subscriptions through their organization and link IDs. The worker alone reads
subscriber addresses and delivery jobs. [Deployment and migrations](DEPLOYMENT.md)

## Activation and public capture

Subscription and activation lock the same link row. A subscription that commits
first becomes a job in the activation transaction. A visitor who arrives after
activation sees that the link is ready. Unique keys guard normalized emails
per link and one activation job per subscription. Later destination edits
preserve the existing job history. Deleting a link or pool cascades to its
subscriptions, jobs and visit aggregates.

The release controller starts independent activation-email and cleanup jobs.
The activation queue commits a frozen Delivery intent before submitting it with
its stable idempotency key. The same job uses a separate scope to read Delivery
receipts and applies them through the durable inbox, even when the queue is
empty. Admission binds the message ID. Provider acceptance records the send
time, even when the event arrives before the submit response.
[Worker operations](DEPLOYMENT.md#worker-and-delivery)

Public resolution stays a pure query. The HTTP adapter dispatches a separate
anonymous recording command with a 250 ms budget. The repository verifies the
resolved ID and code before it increments the aggregate. Capture failures
leave the public response available. Link statistics include current retained
subscriptions. Pixel definitions and aggregate counts share a tenant-owned row.
HEAD on a pixel returns its metadata without recording a request. Sending
applications own recipient associations and HTML email construction.

Shared passive telemetry propagates bounded W3C context through the activation
handoff. Queue and settlement signals omit recipients and tenant dimensions.
[Telemetry settings](DEPLOYMENT.md#telemetry)
