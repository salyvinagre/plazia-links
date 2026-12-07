# Review

## November 17–December 7, 2026

Reviewed ten commits from `af13fc1` through `5c509b9` on `dev` and the
local `id-8` configuration. Covered public validation, scheduled jobs,
authorization, CI inputs, preview bindings and the documentation.

| Finding | Resolution |
| --- | --- |
| The receipt-code repair duplicated field assignment in three CQRS intents. The pixel pattern trimmed whitespace and let a padded path resolve a real image. | Use the context's exact code rules through shared field annotations. Validate redirects and owner commands through their domain owners. Test short, medium and private codes and reject padded pixel paths. |
| Age-based cleanup could remove a recently delivered or dead subscription, including one delivered on its fifth attempt. | Use delivery or terminal retry time before considering subscription age. Keep one eligibility expression in the queue adapter. |
| Cancelling the worker at its batch deadline could roll back the claim while SMTP continued on a thread. | Stop admitting new attempts at the deadline and let the active attempt settle. |
| CI pinned Plazia before the application subject constructor and Links OpenFGA model. The CI token alias also obscured the configured secret. | Pin the matching shared revision and use `PLAZIA_GIT_TOKEN` directly before checkout. |
| Deployment help and specs described retired execution paths and disabled shared preview activation. | Document the declared preview and scheduled-job topology. Keep durable requirements, decisions and validation in this packet. |

The preview policy enables remote Compose. The local `id-8` override also
enables local Compose and retains the inherited remote destination. The
database-scoped enrollment and pinned Redis CA wiring were checked against
their owner contracts. Live enrollment and CA reachability require their
environment's own evidence.

Independent review confirmed the normalizer boundaries, generated API contract
and CI source pins. After Podman recovery, full local acceptance passed. The
first successful run exposed anonymous volume residue. Teardown now removes
the volumes with their disposable containers, and the rerun left no test
resources. [Validation](validation.md)
Earlier review cycles are recorded in Git history at `5c509b9`.
