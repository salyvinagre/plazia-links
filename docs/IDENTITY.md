# Identity and organization authority

Links verifies signed access tokens for its canonical HTTPS `<origin>/api/v1`
audience. The verified issuer and `org` claim select the local organization
binding. Every protected operation also requires its OAuth scope and the
corresponding OpenFGA permission. Links maps reads to `can_read_links` and
mutations to `can_manage_links` through the shared action registry.

## Browser and API clients

The browser uses authorization code with PKCE and nonce, a server-side Redis
session and CSRF-protected forms. Native development configures
`PLZK_IDENTITY_ISSUER`, `PLZK_IDENTITY_AUDIENCE`, `PLZK_IDENTITY_CLIENT_ID`,
`PLZK_IDENTITY_CLIENT_SECRET` (or `_FILE`) and `PLZK_IDENTITY_PUBLIC_BASE_URL`.
`PLZK_IDENTITY_SESSION_TTL` defaults to 900 seconds. HTTP loopback requires
`PLZK_IDENTITY_ALLOW_INSECURE_LOOPBACK=true` outside production.

API callers use `Authorization: Bearer <token>`. For a bound token, use
`Authorization: DPoP <token>` and the `DPoP` proof header. The proof covers
the HTTP method, public origin and path, and token hash. Links uses Redis to
reject reused proof IDs for the signing key.
The audience identifies the API resource. The browser client ID identifies
the application registered to perform the OAuth exchange.

OAuth workloads need a canonical `app_` subject, the resource scopes, a
verified organization and the `links_operator` relation from
`application:<app-id>` to `organization:<org-id>` in the admitted model.
The OpenFGA owner writes that tuple. Printer uses `pools:create`, `links:read`,
`links:update` and `links:delete` on the Links audience.
Set extra trusted issuer origins in `[identity].machine_issuers` or
`PLZK_IDENTITY_MACHINE_ISSUERS` (a JSON array of up to 16 origins). Only OAuth
application subjects can use those issuers.

The owner may configure `private_clients` through `--private-client`. Listed
clients must create `client_private` resources. High entropy is the default.
Only a private pool may request `human` codes. These eight-character codes
can be assigned once to a destination. Deleting a link permanently retires
its human-readable code. Private access
requires the same verified issuer, organization and client ID at execution
and on replay. See the [schema cutover](DEPLOYMENT.md#schema-and-v7-cutover).

Public waiting pages follow the browser language in Spanish or English.
Set `PLZK_IDENTITY_WAITING_TITLE_ES` or `PLZK_IDENTITY_WAITING_TITLE_EN`
to customize the heading. The page checks the public address every ten
seconds, including after an email subscription. Activation emails contain
only the public address.

## Deployment ownership

The provider's `identity-session` and `identity-resources` hooks enroll the
browser client and API resource in the existing Plazia business and its Default
environment. `PLZK_IDENTITY_OWNER_EMAIL` selects that business owner. Identity
owns callback and grant reconciliation and returns generated bindings. The
management bearer stays inside the release hook chain. The same document enrolls
the dedicated Links Delivery app with message submission and event read grants.
[Consumer document](../.plazia/identity-resources/links.json)

The dependency consumes an already-ready Identity provider and its OpenFGA
endpoint and store. Apply the compatible authorization model through its
publisher, then give Links the immutable model ID. Bind each authorized
organization using the owner CLI and the owner database credential.
[Release configuration](DEPLOYMENT.md)

## Testing

`make test` exercises the signed local issuer, application grants, local
binding and replay. `make acceptance` adds disposable OpenFGA, PostgreSQL,
Redis, Mailpit and Chromium. Deployed enrollment and workload grants require
evidence from the intended environment. [Validation](../.codex/specs/link-pools/validation.md)
