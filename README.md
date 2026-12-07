# Intro

## What Is This?

Pingtrace!  Think of it as a really really overbuilt abomination "interface" with `mtr` underneath. 

Feed it some targets and it graphs them:
![Summary View](docs/images/screenshots/summary-view.png)

It has a Summary View (above), a Selectable view where you can check some targets, and even check a box to "auto-scale" the graph pane, which is sizeable:
![Selectable View](docs/images/screenshots/selectable-view.png)

It has a Trace View which shows collabsible trees of targets and their hops. 

It also has a "NOC View" which is a more stylized graphical representation of what mtr is doing underneath. (I want to make this a CLI interface later on..)

It has Themes!  Claude wrote me four, but you can add more (CSS). 
![Summary View - Light](docs/images/screenshots/summary-view-light.png)

## How do I make it work?

### 1. clone
clone the repo

### 2. configure (optional, but please at least change the password)
Settings live in a `.env` file next to `compose.yml`. Start from the example:

```sh
cp .env.example .env
```

Then edit `.env`. If you skip this, everything falls back to the defaults below.

| Variable | Default | What it does |
|---|---|---|
| `POSTGRES_USER` | `pingtrace` | database user |
| `POSTGRES_PASSWORD` | `pingtrace_secret_password` | database password. change it |
| `POSTGRES_DB` | `pingtrace` | database name |
| `COMPOSE_FILE` | *(unset)* | set to `compose.yml:compose.db-port.yml` to publish the database on the host (see below) |
| `POSTGRES_HOST_PORT` | `5432` | host port for the database, when published |
| `POSTGRES_HOST_BIND` | `127.0.0.1` | host address for the database, when published (`127.0.0.1` = this machine only) |
| `PINGTRACE_BIND` | `0.0.0.0` | host address the web UI listens on (`127.0.0.1` = this machine only) |
| `PINGTRACE_PORT` | `8080` | host port the web UI listens on |
| `PINGTRACE_MAX_HOPS` | `30` | max hops (TTL) mtr will probe |
| `PINGTRACE_MTR_TIMEOUT` | `10` | seconds before a stuck mtr run gets killed |
| `PINGTRACE_DB_POOL_SIZE` | `10` | max database connections the app opens |
| `PINGTRACE_RETENTION_DAYS` | `90` | days of ping history to keep (minimum 7). Data older than a day is compressed automatically |
| `COMPOSE_PROJECT_NAME` | `pingtrace` | prefix for container names (`pingtrace-db`, `pingtrace-app`) |

**Heads up:** the `POSTGRES_*` values only take effect the *first* time the database volume gets created. If you change them later, either change them inside Postgres yourself or wipe the data with `docker compose down -v` (this deletes all your ping history).

`.env` is in `.gitignore`, so your password won't get committed.

#### connecting to the database from the host (optional)
The database isn't published on the host by default. The app talks to it inside Docker's own network, so it doesn't need a port mapping. If you want to reach it from outside Docker, e.g. with `psql` or a GUI client, turn on the optional `compose.db-port.yml` overlay in `.env`:

```sh
COMPOSE_FILE=compose.yml:compose.db-port.yml
POSTGRES_HOST_PORT=5433        # any free port; 5433 avoids clashing with another Postgres on 5432
POSTGRES_HOST_BIND=127.0.0.1   # this machine only (0.0.0.0 = your whole network)
```

Then run `docker compose up -d` and connect with e.g. `psql -h 127.0.0.1 -p 5433 -U pingtrace pingtrace`. On Windows, separate the files in `COMPOSE_FILE` with `;` instead of `:`.

If you previously added a `ports:` mapping to the `db` service in `compose.yml` by hand, remove it, or `git pull` may conflict and the two mappings will clash.

### 3. build / start
docker compose up -d

## How do I use it?

### 1. go browsing
use your browser! http://127.0.0.1:8080 if you're running it locally on a docker (or whatever `PINGTRACE_PORT` you set). If you put this somewhere else, edit the URL to suit your needs.


### 2. updating
To update to the latest version:

```sh
git pull
docker compose up -d --build     # rebuild the image / recreate containers if anything about them changed
docker restart pingtrace-app     # make sure the app is running the new code
```

The restart matters. The app's code folders are mounted into the container, so your browser picks up the new web page right away. The Python server, though, only loads its code when it starts. `docker compose up -d` only restarts the container if its configuration changed, which a code-only update usually doesn't. Without the restart you get the new page talking to the old server, and things half-work in confusing ways: selections that select everything, graphs that don't appear, and so on.

If that happens, the page shows a warning banner across the top: **"The server's code was updated, but the app hasn't been restarted yet…"**. Restart the app container and reload the page.

Notes:
- If you changed `COMPOSE_PROJECT_NAME`, the container is called `<that name>-app` instead of `pingtrace-app`. `docker compose restart app` works with any name.
- The first start after an update may run one-time database upgrades in the background. Check `docker logs pingtrace-app` for progress, and see the [CHANGELOG](CHANGELOG.md) for what changed.

### 3. stopping all polling (kill switch)
Click the pulsing **◉** dot next to PINGTRACE in the top-left corner to stop all pinging and tracing at once. Your targets aren't deleted.
- **Stopped:** the dot turns solid red, "not polling" appears under the name, the countdown shows "polling stopped", and the browser tab icon turns red too.
- **Resuming:** click the dot again.
- **It sticks:** the setting is saved in the database, so it survives page reloads and container restarts, and every open browser shows the same state.
- **Health:** while stopped, `/health` reports `"status": "paused"` (still HTTP 200), so the container doesn't show as unhealthy.
- **From the command line:** `curl -X POST http://127.0.0.1:8080/api/polling -H 'content-type: application/json' -d '{"paused": true}'` (`false` to resume).

### 4. running it behind nginx (or another reverse proxy)
Live updates come through a WebSocket at `/ws/live`. Most reverse proxies don't pass WebSockets through unless you tell them to. If yours doesn't, the page loads fine but nothing refreshes, and the top of the page sits on **`time to update: ◴ reconnecting`**.

For nginx, add a `location /ws/` block inside the same `server { ... }` block that already proxies PingTrace:

```nginx
server {
    # ... your existing listen / server_name / ssl lines ...

    location / {
        proxy_pass http://YOUR-PINGTRACE-ADDRESS;   # whatever you already have
        # ... your existing settings ...
    }

    # Lets the live-update WebSocket through
    location /ws/ {
        proxy_pass http://YOUR-PINGTRACE-ADDRESS;   # same as location /
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_read_timeout 3600s;
    }
}
```

- `proxy_http_version 1.1`: nginx talks HTTP/1.0 to the app by default, and HTTP/1.0 can't carry WebSockets.
- `Upgrade` and `Connection`: nginx doesn't pass these through on its own, and they're what turn a normal request into a WebSocket.
- `proxy_read_timeout`: keeps nginx from closing a long-lived connection. The app sends a heartbeat every 10s, so nginx's default 60s timeout would also work; this just gives extra room.
- If nginx itself runs in a Docker container, `127.0.0.1` inside it means the nginx container, not your server. Copy the address your existing `location /` already uses.

Then check the config and reload nginx:

```sh
sudo nginx -t                  # check the config for errors
sudo systemctl reload nginx    # or: sudo nginx -s reload
# if nginx runs in Docker:
# docker exec <nginx-container> nginx -t && docker exec <nginx-container> nginx -s reload
```

Reload the PingTrace page. The indicator should switch from "reconnecting" to the countdown or spinner within a couple of seconds.

**Still stuck?** Test the WebSocket directly. Run this on the server against the app's own port, then again against the URL you use in the browser:

```sh
curl -i -N --max-time 3 \
  -H "Connection: Upgrade" -H "Upgrade: websocket" \
  -H "Sec-WebSocket-Version: 13" -H "Sec-WebSocket-Key: SGVsbG8sIHdvcmxkIQ==" \
  http://127.0.0.1:8080/ws/live
```

`HTTP/1.1 101 Switching Protocols` means that path works. If the app's own port works but the browser URL doesn't, it's the proxy config. If neither works, check `docker logs --tail 50 pingtrace-app`.

# PLEASE DO NOT USE THIS.
I asked robots to make this, and I have lots of bad ideas and this was just one. For some reason I made robots build it, they did, and even I don't understand it. Sorry. Don't use it. It might break your stuff.

