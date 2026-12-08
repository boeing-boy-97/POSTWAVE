#!/usr/bin/env bash
# Post-deploy login smoke test. Read-only except for one sign-in when TEST_EMAIL/TEST_PASSWORD are set.
#
# Usage:
#   scripts/smoke_auth.sh https://postewave.vercel.app
#   TEST_EMAIL=you@example.com TEST_PASSWORD='...' scripts/smoke_auth.sh https://postewave.vercel.app
#
# It never prints the password or the token. Each step shows the HTTP status and content type, which
# tells you which hop answered:
#   - text/html 404 on /api/*         -> Vercel did not apply the /api rewrite (check vercel.json / Root Directory)
#   - application/json 404 NOT_FOUND  -> the host answered, but the FastAPI app has no such route
#   - 502/503 or HTML from the backend host -> Render is down, sleeping, or the hostname is wrong
set -u
BASE="${1:-}"
if [ -z "$BASE" ]; then
  echo "usage: $0 <base-url>   e.g. https://postewave.vercel.app" >&2
  exit 2
fi
BASE="${BASE%/}"
fail=0

step() { printf '\n== %s\n' "$1"; }

show() {  # show <label> <expected-status> <method> <url> [json-body] [extra-header]
  local label="$1" expect="$2" method="$3" url="$4" body="${5:-}" header="${6:-}"
  local tmp; tmp="$(mktemp)"
  local args=(-s -o "$tmp" -w '%{http_code} %{content_type}' -X "$method" "$url")
  [ -n "$body" ] && args+=(-H 'Content-Type: application/json' --data "$body")
  [ -n "$header" ] && args+=(-H "$header")
  local out; out="$(curl --max-time 40 "${args[@]}" 2>/dev/null || echo '000 none')"
  local code="${out%% *}"
  local snippet; snippet="$(head -c 160 "$tmp" | tr '\n' ' ')"
  if [ "$code" = "$expect" ]; then
    printf 'PASS  %-34s %s  %s\n' "$label" "$out" "$snippet"
  else
    printf 'FAIL  %-34s got %s, expected %s  %s\n' "$label" "$out" "$expect" "$snippet"
    fail=1
  fi
  rm -f "$tmp"
  LAST_CODE="$code"
}

step "1. Backend health (through the public URL)"
show "GET /api/health" 200 GET "$BASE/api/health"

step "2. Login route exists and rejects bad credentials"
show "POST /api/auth/signin (bad password)" 401 POST "$BASE/api/auth/signin" \
  '{"email":"smoke-nobody@example.com","password":"not-a-real-password"}'

show "POST /api/auth/signin (bad body)" 400 POST "$BASE/api/auth/signin" '{"email":"nope"}'

step "3. Unknown API paths are JSON 404, never the HTML app shell"
show "POST /api/auth/does-not-exist" 404 POST "$BASE/api/auth/does-not-exist" '{}'

step "4. Protected data needs a session"
show "GET /api/workspaces (no token)" 401 GET "$BASE/api/workspaces"

if [ -n "${TEST_EMAIL:-}" ] && [ -n "${TEST_PASSWORD:-}" ]; then
  step "5. Real account sign-in, session restore, protected access"
  payload=$(printf '{"email":"%s","password":"%s"}' "$TEST_EMAIL" "$TEST_PASSWORD")
  tmp="$(mktemp)"
  code=$(curl --max-time 40 -s -o "$tmp" -w '%{http_code}' -X POST "$BASE/api/auth/signin" \
    -H 'Content-Type: application/json' --data "$payload" 2>/dev/null || echo 000)
  if [ "$code" = "200" ]; then
    token=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["token"])' "$tmp" 2>/dev/null || echo "")
    echo "PASS  POST /api/auth/signin (valid account)   200  token length ${#token}"
    show "GET /api/auth/me (restored session)" 200 GET "$BASE/api/auth/me" "" "Authorization: Bearer $token"
    show "GET /api/workspaces (protected)" 200 GET "$BASE/api/workspaces" "" "Authorization: Bearer $token"
  else
    echo "FAIL  POST /api/auth/signin (valid account)   got $code  $(head -c 160 "$tmp" | tr '\n' ' ')"
    fail=1
  fi
  rm -f "$tmp"
else
  step "5. Skipped: set TEST_EMAIL and TEST_PASSWORD to test a real account"
fi

echo
if [ "$fail" = 0 ]; then echo "ALL CHECKS PASSED"; else echo "SOME CHECKS FAILED: see the status codes above"; fi
exit "$fail"
