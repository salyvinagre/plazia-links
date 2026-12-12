# Organization link pools

## Requirements

- Authorized owners reserve 1–100 unique short links atomically in one pool.
  They can rename or delete the pool, activate its links and delete links
  individually or across the whole selection. Explicit stale or foreign
  selections fail atomically.
- An active link redirects with 307. A reserved link serves the waiting page
  and accepts one subscription per normalized email. Disabled links return
  410. Unknown valid codes return 404.
- Public resolution, subscription and visit capture accept the same exact,
  case-sensitive codes. Generated profiles produce 8, 20 and 32 characters.
  An email pixel has an exact 32-character code. A malformed pixel URL
  returns 404.
- First activation commits the destination and pending mail together.
  Independent scheduled jobs deliver and retry mail and apply retention.
  Delivery is at least once.
- Protected reads and writes require the verified issuer and organization,
  a local active binding, scope and OpenFGA permission. Client-private data
  stays scoped to the verified OAuth client. Mutations replay their original
  results under the same key and payload after rechecking authority.
- Reads project current statistics without changing receipts. Public GET
  requests may increment aggregate counters under a bounded capture budget.
  Pixel HEAD requests leave counts unchanged. Deletion removes retained
  statistics and queued work.

The generated `/openapi.json` owns the management wire contract. The
[architecture](../../../docs/ARCHITECTURE.md) and
[Identity contract](../../../docs/IDENTITY.md) describe ownership.

## Acceptance

The [pool feature](../../../tests/acceptance/features/link_pools.feature) covers
reserve, subscribe and activate. The Make lanes exercise access, transaction and
browser behavior with disposable fixtures. See the current
[review](review.md) and [validation evidence](validation.md).
