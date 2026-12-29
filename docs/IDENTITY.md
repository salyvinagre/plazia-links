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

OAuth workloads need a signed application credential whose actor and subject
are the same UUIDv7, the resource scopes, a
verified organization and the `links_operator` relation from
`application:<app-id>` to `organization:<org-id>` in the admitted model.
[Links](../.plazia/identity-resources/links.json) approves Printer for
`pools:create`, `links:read`, `links:update` and `links:delete`. Identity
checks the TradeScale application, issuer and organization, initializes the
exact grant and projects the operator relation. Links initializes the private
client once. Repeat deployments verify both owners’ decisions without
restoring withdrawn access.
The `plazia-compliance-quotes` workload uses the same operator relation for its
default organization and only `links:create` and `links:delete`.
Bind its client ID as private in the Links organization. Each quote uses one
active high-entropy redirect with an opaque destination. Compliance owns expiry,
revocation and permission to accept. Its private outbox publishes and retires
redirects. Authorized merchants recover the encrypted URL through Compliance.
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
environment. The session defaults to the Identity owner. The management
bearer stays inside the release hook chain. The hook looks up the existing
Delivery API by its exact audience and requires one match per declared scope.
The dedicated Links application can provision its installation, submit and
read messages, and read events. Browser credentials remain separate. The
release does not rotate existing secrets or take ownership of Delivery policy.
[Consumer document](../.plazia/identity-resources/links.json)

The dependency consumes Identity's published OpenFGA endpoint, store and
model. Organization authorization remains a separate owner operation.
[Release configuration](DEPLOYMENT.md)

## Testing

`make test` exercises the signed local issuer, application grants, local
binding and replay. `make acceptance` adds disposable OpenFGA, PostgreSQL,
Redis, Mailpit and Chromium. Deployed enrollment and workload grants require
evidence from the intended environment. [Validation](../.codex/specs/link-pools/validation.md)
