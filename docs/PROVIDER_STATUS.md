# Provider Status (owner-only)

Stage 3 of the staged plan. Shows the owner the configuration state of every social platform.

## Who can see it
- `GET /api/platform-owner/providers` requires a signed-in user whose email is in `PLATFORM_OWNER_EMAILS`.
  Everyone else gets `403 FORBIDDEN`. Anonymous callers get `401`.
- The web app shows the "Provider Setup" tab only after the server accepts the user. The tab is hidden
  from customers. The server decides, not the browser.

## Configuration
| Variable | Purpose |
|---|---|
| `PLATFORM_OWNER_EMAILS` | Comma-separated owner emails. Empty means nobody. Case-insensitive. |
| `PROVIDER_REVIEW_STATUS` | Optional JSON map of platform to review state, declared by the owner. Invalid values stop startup. |

Allowed review states: `AWAITING_APPROVAL`, `DEVELOPMENT_ONLY`, `READY_FOR_TESTING`,
`READY_FOR_PRODUCTION`, `TEMPORARILY_UNAVAILABLE`.

Declaring a state records what you checked in the provider's own console. It does not make a provider
live, and it does not change publishing.

## States shown
| State | Meaning |
|---|---|
| `NOT_IMPLEMENTED` | No PostWave connector exists for this platform. |
| `NOT_CONFIGURED` | Developer credentials are not set in the environment. |
| `NOT_REGISTERED` | Credentials are set, but no connector is registered (startup problem). |
| `UNVERIFIED` | Credentials are set and a connector is registered, but no review state is declared. |
| Declared states | The owner declared the state in `PROVIDER_REVIEW_STATUS`. |

## Fields in the response
- `credentials_configured`: true or false only. Secret values are never returned.
- `callback_url`: the public redirect URL to register with the provider. Public, not secret.
- `required_permissions`: the scopes or permissions the code requests.
- `restrictions`: known limits written by hand for each platform.
- `connection_test`, `last_verified_at`: always `null`. Connection tests and verification timestamps are
  not implemented, so the page says "Not measured" instead of showing a result.

## Limits
- Review states are declared by hand. The system does not query provider consoles.
- No live provider call is made to build this page.
- Mock tests: `backend/tests/test_owner_status.py` and `frontend/src/lib/providerStatus.test.ts`.
  They use no network and no real provider.
