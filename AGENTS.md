# Guestbook

Invite-only guestbook (FastAPI, SQLite, indah UI). Public repo, meant to face the public
internet from a home K3s cluster.

## Commands

- `make lint` and `make test` must pass before a commit. Tests need no network.
- `make image` uses podman. Docker is not installed.
- `uv.lock` is committed. Change dependencies with `uv add`.

## Rules

- `storage.py` and `service.py` import no web or UI code. Every posting rule lives in
  `service.py`, so the page and the API cannot differ.
- Only `ui.py` imports indah, so the page stays a one-module swap. If indah has a bug, work
  around it here and report it upstream. Do not patch indah.
- Admin and metrics belong on the internal app only. Never add them to the public app, and
  never route an Ingress or tunnel to the internal port.
- Trust no forwarded header by default. Keep uvicorn's `proxy_headers=False`.
- Never log the invite code, the admin secret or query strings.
- Do not run `uvicorn` on the apps directly. `server.py` must drain the event streams before
  uvicorn starts shutting down, or SIGTERM hangs while a tab is open.
- One replica only: SQLite and the rate limits are per process.
- Secrets never go in git. Do not `kubectl apply` to a cluster unless asked.
- No AI co-author trailers in commits and no "generated with" lines in PR text.

## Writing

README and UI text use plain simple English, sentence case headings and no em-dashes.
