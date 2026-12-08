# Usage limits and analytics status (Stage 7, part 1)

## Status
- **Implemented:** usage limits (owner-configured), the usage view, and the analytics status view.
- **Not implemented: automation rules.** No rule model exists yet. Defining what a rule does (for example, auto-queueing,
  recurring drafts, or auto-retry) needs an owner decision first. No automation screen or endpoint claims otherwise.
- **Plan model:** no plan is hardcoded. The owner sets limits through `USAGE_LIMITS`. Pricing and plan names are not in the code.

## Setting limits
`USAGE_LIMITS` is a JSON object in the backend environment. Empty means no limit. Invalid values stop startup.
```
USAGE_LIMITS={"posts_per_month": 500, "connected_accounts": 10, "uploads_per_month": 200}
```

## What is counted
| Metric | Counts | Period |
|---|---|---|
| `posts_per_month` | posts created in the workspace, including drafts. Editing does not count. | calendar month, UTC |
| `connected_accounts` | accounts in the workspace that are not disconnected right now | current |
| `uploads_per_month` | library files uploaded to the workspace, including files later deleted | calendar month, UTC |

## What happens at the limit
- Creating a post, starting a connection, or uploading a file is refused with HTTP **402** and code `USAGE_LIMIT_REACHED`.
  The details carry `metric`, `limit`, and `used`.
- Nothing already saved is changed. Monthly counts restart at the next UTC month.
- With no limit configured, nothing is refused. The usage view reports the limit as `null` ("not configured"), never as zero.

## Endpoints
- `GET /api/workspaces/{id}/usage`: `configured`, `period_start`, and one row per metric with `used` and `limit`.
  Any workspace member may read it.
- `GET /api/workspaces/{id}/analytics/status`: one row per platform with `state`, its supported metrics,
  `connected_accounts`, and `latest_collected_at`.

## Analytics status states
| State | Meaning |
|---|---|
| `NOT_IMPLEMENTED` | no verified metric source is wired for this platform |
| `NO_CONNECTED_ACCOUNT` | a source exists, but no account is connected |
| `NOT_COLLECTED` | an account is connected, but no metrics have been collected yet |
| `COLLECTED` | at least one snapshot exists. Values come only from the provider's own response. |

Only Facebook Page counts have a source (`followers`, `page_likes`). That source is unverified against live Meta.
No number is ever shown for a metric the provider did not return.

## Tests
`backend/tests/test_usage_limits.py`: 20 mock tests. They use a settings stub, not real plan values.
