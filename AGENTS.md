# Guestbook

Invite-only guestbook (FastAPI, PostgreSQL, plain HTML and JavaScript). Public repo, meant to
face the public internet from a home K3s cluster, three replicas.

## Commands

- `make lint` and `make test` must pass before a commit. `make test` needs podman.
- `make image` uses podman. Docker is not installed.
- `uv.lock` is committed. Change dependencies with `uv add`.

## Rules

- `storage.py` and `service.py` import no web code. Every posting rule lives in `service.py`.
- Any number of replicas run at once. State that must be shared (messages, rate limits) goes in
  PostgreSQL, not in process memory.
- The app is configured only by `DATABASE_URL` or `PG*`, so the database can be replaced.
- Schema changes run under the advisory lock in `storage.py` and must work while old and new
  replicas are both running.
- Admin and metrics belong on the internal app only. Never add them to the public app, and never
  route an Ingress or tunnel to the internal port.
- Trust no forwarded header by default. Keep uvicorn's `proxy_headers=False`.
- Never log the invite code, the admin secret, the database password or query strings.
- The page sets message text with `textContent` only, loads nothing from other origins, and must
  never lose what the visitor typed when a request fails.
- The Postgres image digest is in three files; a test checks they match.
- Secrets never go in git. Do not `kubectl apply` to a cluster unless asked.
- No AI co-author trailers in commits and no "generated with" lines in PR text.

## Writing

README and UI text use plain simple English, sentence case headings and no em-dashes.
- Images are built from `v*` tags only, and manifests pin a version, never `latest`. See "Release a new version" in the README.
