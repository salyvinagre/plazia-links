# Decisions

- Keep one container runtime and one Flyway history. Retire inherited ORM,
  workspace routes and the former Vercel deployment. Preserve applied SQL and
  upgrade with forward versions. V7 converts privacy vocabulary and live
  fingerprints together and retains the original replay expiry and responses.
  [Schema cutover](../../../docs/DEPLOYMENT.md#schema-and-v7-cutover)
- Use the shared field normalizer substrate with context-owned rules for short
  codes, pixel codes and redirect destinations. Keep textual values intact so
  URLs, stored codes and receipt fingerprints use the same representation.
- Use the verified issuer, organization and OAuth client ID for private
  resource ownership. Authorize workload subjects as `application` in OpenFGA.
  Scope retained browser enrollment secrets to the admitted database and use
  the provider-issued model selected for that target.
- Keep changing counters in read projections. Store one aggregate per link or
  pixel and count retained subscription rows through restricted columns.
  Link deletion cascades to dependent rows.
- Use release-controller jobs and retained worker credentials for activation
  email and cleanup. Admit jobs separately from HTTP readiness and retain
  PostgreSQL settlement and retry timing across invocations.

Earlier decisions, SLOC budgets and independent reviews are available in Git
history at `5c509b9`.
