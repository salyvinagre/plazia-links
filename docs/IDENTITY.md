# Identity and organization authority
Configure PLZK_IDENTITY_ISSUER, _AUDIENCE, _CLIENT_ID, _CLIENT_SECRET (or _CLIENT_SECRET_FILE), _PUBLIC_BASE_URL and optionally _SESSION_TTL. Issuer and public base are HTTPS origins. HTTP loopback is allowed only outside production with PLZK_IDENTITY_ALLOW_INSECURE_LOOPBACK=true. Resource audience is the canonical HTTPS /api/v1 base, distinct from the browser client ID. Local acceptance uses an explicitly synthetic HTTPS audience with a loopback transport origin.

Register a confidential authorization-code client with callback {public_base}/auth/callback and scopes openid links:read links:create links:update links:delete pools:read pools:create pools:update pools:delete pixels:read pixels:create pixels:delete statistics:read. Browser sessions are opaque handles stored in Redis; access/id tokens never reach browser storage. PKCE, browser-bound one-use state, nonce, ID/access subject match and optional at_hash are verified.

API credentials follow Identity's signed RS256 RFC9068 profile: typ at+jwt, matching iss/aud, canonical org UUIDv7, sub, client_id, scope, exp/iat and jti. Tokens with cnf.jkt must use DPoP and provide a valid proof for the configured public origin/path and HTTP method. Proof replay uses atomic Redis NX. Cookies never authorize the API. The protocol owner is `plazia_authlib.authn`: its OAuth client supplies the resource during the PKCE exchange, and its JWT reader validates access and ID token profiles. Links maps verified claims to its canonical principals, pins the credential destination, and owns browser sessions and the Redis replay store.

The portfolio OpenFGA organization model must support Links read and management
permissions. Users and machine principals use canonical `usr_` and `mch_` IDs.
An `app_` subject from the primary issuer remains an application and needs a
`links_operator` relation on the verified organization. It does not get user
or machine membership. Scopes and an active local binding still apply. Checks
use the configured immutable model ID and higher consistency, fail closed on
invalid or unavailable decisions, and precede database reads. Links never
writes membership tuples.

The API also checks an active local issuer+org binding. The operator binds the canonical organization directly; no local user, workspace, role or synthetic tenant is created at login. Existing management sessions lose access when authority or binding is revoked.

For a machine token issued by another Identity business, configure its exact HTTPS
issuer in `[identity].machine_issuers` in the mounted TOML (at most 16). The
browser issuer and login endpoints stay unchanged. Additional issuers admit only
machine access tokens for the Links audience; the verified `iss` remains the
organization binding and part of private-pool ownership. Audience grants alone
do not add issuer trust. Bind the organization and require private links for the
client with the existing owner command using
`bind-organization <org> --issuer <machine-issuer> --name <name> --private-client <client>`;
`disable-organization <org> --issuer <machine-issuer>` revokes that binding. The
issuer must be configured, and the owner credential remains required. Printer
uses `pools:create`, `links:read`, `links:update` and `links:delete` on this audience.

`private_clients` records clients required to use high-entropy `client_private`
links. It is a privacy policy, not an authorization allowlist. Private ownership
is the verified issuer, organization and client ID; a machine subject does not
replace that ownership key. Scopes, active binding and OpenFGA checks still apply
to first execution and replay. The previous configuration/CLI/visibility names
have no aliases. See the [V7 cutover](DEPLOYMENT.md) before upgrading.

The shared action registry maps `links.read` to organization `reader` and `links.create`, `links.update`, and `links.delete` to organization `manager`. Links consumes that registry and the shared OpenFGA adapter with its own audit source. The existing organization graph and tuple ownership are preserved; product capability and active-binding guards remain in Links.


## Deployment ownership

Use the existing Plazia Identity business for the first Links deployment, with
its own Links API resource and confidential browser client. The
[consumer document](../.plazia/identity-resources/links.json) declares callback,
logout and login paths relative to the retained public origin, API scopes for
links, pools and pixels, and the browser client's grants. Identity's existing
`identity-session` and `identity-resources` hooks reconcile it before the
`runtime` unit starts. The session selects business `Plazia` and environment
`Default` within the selected Identity deployment; `PLZK_IDENTITY_OWNER_EMAIL`
must identify that business's owner. Links introduces no Identity provisioning
implementation, organization or membership tuples.

The declared Identity dependency has `lifecycle: false`: it consumes an
already-ready provider and its OpenFGA outputs. Issuer, API audience, client ID and secret
are generated by the resource hook and retained through shared private output
storage. Do not supply these generated selectors as release operator overrides.
The client-secret output uses `rotate_once` recovery if a retained secret is
missing; an existing retained secret is reused. The management bearer is
transient between hooks and is never mounted into the API or worker.
The API audience remains distinct from the browser client ID. Sharing the
provider business does not merge organization-owned pools or bypass membership
checks. A separate business becomes an explicit ownership decision when Links
needs its own operators, billing or security policy.

Bind an authorized Identity organization with the owner CLI after installation:
`PLZK_SCHEMA_DATABASE_URL` is the owner credential; `PLZK_DATABASE_URL` is always
the API credential. Native development may supply explicit Identity bindings
without running the release hooks. Root selects the shared release for the
isolated `id-5` preview. Its scope includes the declared Identity issuer,
the session provider's restricted Redis credential and the separate Delivery client binding.
Provider enrollment and production acceptance have separate evidence gates.

## Local testing

`tests/fixtures/identity.toml` declares the synthetic user and confidential
browser client. `plazia_authlib.testing.LocalIssuer` serves discovery, JWKS,
PKCE, and token exchange through the same signed-token authority used by direct
fixtures and Compliance's client-credentials tests. Links retains its content
fixture, settings, Redis state-store tests, and authorization graph locally.

`make test TEST_SUITE=fast` exercises the product authentication boundary.
`make acceptance` adds disposable PostgreSQL, Redis, OpenFGA, Mailpit, and
browser proof. These use fixture Identity tokens; actual Identity enrollment
and deployed acceptance remain separate evidence.
