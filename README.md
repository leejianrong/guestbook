# Guestbook

A small guestbook for the web. Visitors with an invite code leave their name and a short
message, and everyone who has the page open sees it within a few seconds. It runs as three copies
on a home K3s cluster, with PostgreSQL behind them.

![The guestbook page with a form and three messages](docs/screenshot.png)

## Run it

You need [uv](https://docs.astral.sh/uv/) and [podman](https://podman.io/).

```bash
git clone https://github.com/leejianrong/guestbook
cd guestbook
INVITE_CODE=choose-a-code make dev
```

Open the address it prints. Press Ctrl+C to stop. `make dev` starts a PostgreSQL container for
you and removes it, with its messages, when you stop. To keep messages, set `DATABASE_URL` to your
own database. If you leave out `INVITE_CODE`, you can read messages but nobody can post.

`make` on its own lists the other targets: `test`, `lint` and `image`. Plain `uv run pytest` runs
only the tests that need no database.

## Use the API

```bash
curl http://127.0.0.1:8000/api/messages

curl http://127.0.0.1:8000/api/messages \
  -H 'content-type: application/json' \
  -d '{"name": "Ada", "message": "Hello", "invite_code": "choose-a-code"}'
```

## Delete a message

Admin and metrics are on a second port, 8001 by default. `make dev` prints it. It is off the
public port completely. To switch on admin, set `ADMIN_SECRET` (at least 16 characters).

```bash
curl -X DELETE http://127.0.0.1:8001/admin/messages/3 \
  -H "Authorization: Bearer $ADMIN_SECRET"
```

The `id` of each message is in `/api/messages`. To post safely from a script that retries, send
your own `request_id` (8 to 64 letters, digits or dashes). The same `request_id` posts only once.

## Configure it

Everything is set with environment variables.

| Variable | What it does | Default |
| --- | --- | --- |
| `INVITE_CODE` | Code needed to post | none, so posting is off |
| `ADMIN_SECRET` | Secret needed to delete messages | none, so admin is off |
| `DATABASE_URL` | PostgreSQL connection string | none, so the `PG*` variables are used |
| `PGHOST`, `PGDATABASE`, `PGUSER`, `PGPASSWORD` | The usual PostgreSQL variables | libpq defaults |
| `HOST` | Address to listen on | `127.0.0.1` (`0.0.0.0` in the image) |
| `PORT` | Public port | `8000` |
| `INTERNAL_PORT` | Port for metrics and admin | `8001` |
| `TRUSTED_PROXIES` | IPs or CIDRs whose forwarded headers are believed | none |
| `CLIENT_IP_HEADER` | Header that holds the visitor address | `x-forwarded-for` |
| `POSTS_PER_MINUTE` | Post attempts per visitor | `5` |
| `GLOBAL_POSTS_PER_MINUTE` | Messages accepted from everyone | `30` |
| `POD_NAME`, `NODE_NAME` | Shown in the page footer | host name, `local` |

### Visitor addresses

The limits are kept in the database, so they are the same whichever copy answers. Behind a
proxy, every visitor seems to come from the proxy's address. Until you set
`TRUSTED_PROXIES`, all visitors therefore share one rate limit. That is safe but strict.

Behind Cloudflare Tunnel and Traefik, set `TRUSTED_PROXIES` to the pod network of your cluster
(`10.42.0.0/16` on a default K3s) and `CLIENT_IP_HEADER` to `cf-connecting-ip`. Only do this when
all public traffic comes through Cloudflare. Anyone who can reach Traefik directly, such as
someone on your home network, can send that header and pick their own address.

Both variables go in the `env` list in `deploy/base/deployment.yaml`.

## Release a new version

Versions follow [semantic versioning](https://semver.org). A published version is never overwritten.

1. Set the version in `pyproject.toml` and `deploy/base/kustomization.yaml`, run `uv lock`, and add
   an entry to `CHANGELOG.md`. A test checks that the two versions match.
2. Commit and push to `main`. This runs the tests and publishes nothing.
3. Tag the commit and push the tag. This builds the image.

   ```bash
   git tag -a v1.2.3 -m v1.2.3
   git push origin v1.2.3
   ```

## Deploy it on K3s

GitHub Actions builds the image when you push a version tag, and pushes it to
`ghcr.io/leejianrong/guestbook` under that version. The package must be public, or the cluster cannot pull it.

1. Set your hostname in `deploy/overlays/home/kustomization.yaml`. That overlay keeps the data in
   [CloudNativePG](https://cloudnative-pg.io/), so install its operator first, or remove
   `database.yaml` and the patches after the hostname to use the single PostgreSQL in the base.
2. Create the namespace and the two secrets. They are not stored in git. Skip any you already
   have.

   ```bash
   kubectl create namespace guestbook

   kubectl -n guestbook create secret generic guestbook-secrets \
     --from-literal=INVITE_CODE='<your invite code>' \
     --from-literal=ADMIN_SECRET="$(openssl rand -hex 32)"

   openssl rand -hex 32 | tr -d '\n' | kubectl -n guestbook create secret generic guestbook-db \
     --from-file=password=/dev/stdin
   ```

3. Apply the manifests and wait.

   ```bash
   kubectl apply -k deploy/overlays/home
   kubectl -n guestbook rollout status deploy/guestbook
   ```

Later updates: see "Release a new version", then run `kubectl apply -k deploy/overlays/home`.
New copies start and pass their readiness check before old ones stop. To go back, set `newTag` in
`deploy/base/kustomization.yaml` to the earlier version and apply again.

With the `home` overlay, CloudNativePG makes its own password and `guestbook-db` is not used.
The PostgreSQL in the base reads the password in `guestbook-db` only when it first creates its data. Changing the
secret later does not change the database password.

### What can still go down

With the `home` overlay there are three copies of the app and two of PostgreSQL. If the node with
the main database goes down, the other copy takes over, and the site can be unreachable while it
does. Both keep their data on `local-path` volumes, which are tied to a node and are not backed up.
To take a copy:

```bash
kubectl -n guestbook exec "$(kubectl -n guestbook get pods -o name \
  -l cnpg.io/cluster=guestbook-pg,cnpg.io/instanceRole=primary)" -c postgres -- \
  pg_dump guestbook > ~/guestbook-backup.sql
```

### Upgrading from the SQLite version

Messages are not moved across. The old volume stays until you delete it, which cannot be undone:

```bash
kubectl -n guestbook delete pvc guestbook-data
```

### Reach admin and metrics

The Ingress only routes to the public port. The internal port has its own Service,
`guestbook-internal`, and a network policy lets only the `monitoring` namespace call it. From a
computer on your home network with access to the cluster:

```bash
kubectl -n guestbook port-forward deploy/guestbook 8001:8001
```

Then use the `curl` command above. Metrics need no secret. Have Prometheus scrape each pod, not
the Service, or each scrape reads a different copy. The counters are per copy, so add them up.
`guestbook_messages` comes from the database and is the same on every copy, so do not add it up.

Never add an Ingress or tunnel route to `guestbook-internal`.

## How it is put together

`guestbook/storage.py` holds the database and `guestbook/service.py` holds the rules for posting.
Neither knows about the web. The page is one HTML file, one style sheet and one script in
`guestbook/static/`, with no build step and nothing loaded from elsewhere. It asks the API for news
every few seconds while it is in view.

## Licence

MIT. See [LICENSE](LICENSE).
