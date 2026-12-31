# Guestbook

A small guestbook for the web. Visitors with an invite code leave their name and a short
message, and everyone who has the page open sees it appear straight away. It is built to run on a
home K3s cluster.

![The guestbook page with a form and three messages](docs/screenshot.png)

## Run it

You need [uv](https://docs.astral.sh/uv/). It installs Python 3.12 for you if needed.

```bash
git clone https://github.com/leejianrong/guestbook
cd guestbook
INVITE_CODE=choose-a-code make dev
```

Open the address it prints. Press Ctrl+C to stop. If you leave out `INVITE_CODE`, you can read
messages but nobody can post.

`make` on its own lists the other targets: `test`, `lint` and `image` (which uses podman).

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

The `id` of each message is in `/api/messages`.

## Configure it

Everything is set with environment variables.

| Variable | What it does | Default |
| --- | --- | --- |
| `INVITE_CODE` | Code needed to post | none, so posting is off |
| `ADMIN_SECRET` | Secret needed to delete messages | none, so admin is off |
| `DB_PATH` | SQLite file | `data/guestbook.db` (`/data/guestbook.db` in the image) |
| `HOST` | Address to listen on | `127.0.0.1` (`0.0.0.0` in the image) |
| `PORT` | Public port | `8000` |
| `INTERNAL_PORT` | Port for metrics and admin | `8001` |
| `TRUSTED_PROXIES` | IPs or CIDRs whose forwarded headers are believed | none |
| `CLIENT_IP_HEADER` | Header that holds the visitor address | `x-forwarded-for` |
| `POSTS_PER_MINUTE` | Post attempts per visitor | `5` |
| `GLOBAL_POSTS_PER_MINUTE` | Messages accepted from everyone | `30` |
| `STREAMS_PER_CLIENT` | Open tabs per visitor | `50` |
| `DRAIN_SECONDS` | Time open tabs get to disconnect on shutdown | `3` |
| `POD_NAME`, `NODE_NAME` | Shown in the page footer | host name, `local` |

### Visitor addresses

Behind a proxy, every visitor seems to come from the proxy's address. Until you set
`TRUSTED_PROXIES`, all visitors therefore share one rate limit. That is safe but strict.

Behind Cloudflare Tunnel and Traefik, set `TRUSTED_PROXIES` to the pod network of your cluster
(`10.42.0.0/16` on a default K3s) and `CLIENT_IP_HEADER` to `cf-connecting-ip`. Only do this when
all public traffic comes through Cloudflare. Anyone who can reach Traefik directly, such as
someone on your home network, can send that header and pick their own address.

Both variables go in the `env` list in `deploy/base/deployment.yaml`.

## Deploy it on K3s

The image is built by GitHub Actions on each push to `main` and pushed to
`ghcr.io/leejianrong/guestbook`. Check the package settings on GitHub after the first push.
If the package is private, make it public, or the cluster cannot pull it.

1. Set your hostname in `deploy/overlays/home/kustomization.yaml`.
2. Apply the manifests.

   ```bash
   kubectl apply -k deploy/overlays/home
   ```

3. Create the secret. It is not stored in git. Put your own values in place of the examples.

   ```bash
   kubectl -n guestbook create secret generic guestbook-secrets \
     --from-literal=INVITE_CODE='<your invite code>' \
     --from-literal=ADMIN_SECRET="$(openssl rand -hex 32)"
   ```

4. Restart the app so it reads the secret.

   ```bash
   kubectl -n guestbook rollout restart deploy/guestbook
   ```

The app runs as one copy, because SQLite and the rate limits live in one process. An update
stops the old pod before it starts the new one, so the page is away for a few seconds. The
database is on a `local-path` volume, which is tied to one node and is not backed up.

### Reach admin and metrics

The Ingress only routes to the public port. The internal port has its own Service,
`guestbook-internal`, and a network policy lets only the `monitoring` namespace call it. From a
computer on your home network with access to the cluster:

```bash
kubectl -n guestbook port-forward deploy/guestbook 8001:8001
```

Then use the `curl` command above. Prometheus can scrape
`guestbook-internal.guestbook.svc:8001/metrics`. Metrics need no secret.

Never add an Ingress or tunnel route to `guestbook-internal`.

## How it is put together

`guestbook/storage.py` holds the database and `guestbook/service.py` holds the rules for
posting. Neither knows about the web. The page is built with
[indah](https://pypi.org/project/indah/) in `guestbook/ui.py`, which can be swapped for another
front end without touching the rest.

## Licence

MIT. See [LICENSE](LICENSE).
