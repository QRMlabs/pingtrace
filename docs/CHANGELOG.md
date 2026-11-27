# Changelog

All notable changes to PingTrace are recorded here, newest first.

Each entry lists:
- **Date:** when the change was committed (local time with UTC offset).
- **Branch:** the branch it was made on.
- **Commit:** the short commit ID. Run `git show <id>` to see the full change.
- **Author:** who made the change, and any AI assistant that helped.

A commit can't contain its own ID, so changelog updates are committed separately, right after the changes they describe.

---

## 2026-11-27 14:19:00 -0500: Track hops by router; route-change markers and highlighted IPs

- **Branch:** `20261127-cleanups`
- **Commit:** `pending`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Fixed
- **Moved documentation into the `docs` folder** Because that's where they should be.
  - **made `Initial Design and Issues.md`** file to hold all the info I documented before having a `CHANGELOG.md` file.
  - **cleaned up my diatribe** moved "the story of my life" into `just-why.md` because nobody will care.
  - **`README.md` is now something someone MIGHT actually read and get help from.** There's a site that takes online recipes, removes the 18 page story about where it came from, all the fluff and pictures, and gives you an ingredient list and short, concise instructions. I still haven't done that, but at least `README.md` is less like a story from long ago senility and a general push toward making this work, even though I strongly suggest nobody try to use this. Ever.


---

## 2026-11-27 13:14:19 -0500: Track hops by router; route-change markers and highlighted IPs

- **Branch:** `20261127-router-identity` (built on `20261127-health-favicon`)
- **Commit:** `d219ffe`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Fixed
- **Graphs could show the wrong router when the path changed.** Hops were identified by position, so when a router appeared or disappeared partway along the route, everything after it shifted. Graphs, stats, and checkmarks then briefly picked up a neighboring router's data. Every hop is now identified by router, which is option B in `docs/hop-identity.md`:
  - **Row and series keys:** table rows and graph series are keyed `dest`, `ip:<router>`, or `pos:<n>` (for hops that have never answered).
  - **Selections:** Selectable checkmarks and graphs follow a router when the route moves it. A router that leaves the path keeps its graph, titled "no longer in the path (pinned)".
  - **Unanswered probes:** counted against the router last seen at that position, so rows no longer flicker to `???` and per-router loss stays visible.
  - **Stats and graph series:** grouped by router. `/summary` rows include their `key`. `/history?by=ip` returns `series` keyed the same way, plus each key's current position.

### Added
- **Route-change tracking:** every time a different router answers at a hop position, it's recorded.
  - **Tables:** the IP of any hop whose router has changed since the target was added is shown in a distinct blue-violet (new per-theme `--route-changed` color) in Selectable, Trace View, and NOC. Hovering shows the number of changes, when the last one was, and the routers seen there.
  - **Graphs:** thin vertical markers where the route changed at or before that hop on the path, with a "┃ route change" legend. Destination graphs show every change.
  - **Storage:** `route_changes` holds each event and is kept as long as ping history (90 days); it drives the graph markers. `hop_route_stats` holds the per-position lifetime totals and never expires; it drives the table colors.
  - **API:** `/summary` and `/api/states` rows include `route_changes`, `last_route_change`, and `routers_seen`. `/history` includes `route_changes` markers.

### Changed
- The 1-minute rollup is rebuilt automatically to include the router IP (in the background; long ranges are just slower until it finishes).
- **One-time backfill:** at startup, route changes are derived from existing history. Tested on an old-style database: the rollup was rebuilt and past route changes were found.

### Docs
- `docs/hop-identity.md` marked done. Option D (grouping routers that take turns at one position) is noted as the possible next step.
- README: the known issue moved to "Implemented changes / fixes", plus a new wish-list entry for route-change tracking.

### Notes
- Data recorded before this change stored unanswered probes as `???`, so older history shows less loss for individual routers.
- On paths where traffic alternates between parallel links, the hops involved will show as changed, and graphs will have frequent markers. That's accurate, but it can be busy.

---

## 2026-11-27 13:00:44 -0500: Health warnings for single targets; favicon

- **Branch:** `20261127-health-favicon`
- **Commit:** `9a7dd26`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Changed
- **One bad target no longer marks the container `unhealthy`.** `/health` returns 503 "degraded" only for app-wide problems:
  - No target is collecting data at all.
  - The supervisor loop has stalled.
  - Leftover (zombie) processes are piling up.

  A single target with no recent data (e.g. a typo'd hostname, or a host that's down) now goes in a new `warnings` list, with status `"warning"` and HTTP 200. Tested: one good and one bad target gives 200 "warning"; only the bad target gives 503 "degraded".

### Added
- **Favicon:** the ◉ logo as the browser tab icon (`frontend/icons/`).
  - An SVG version, plus a 32px PNG and a 180px home-screen icon for iOS.
  - `/favicon.ico` serves the PNG, which ends the 404 in the logs.
  - The tab icon switches to a red version while polling is stopped (kill switch), so a stopped instance is obvious even from a background tab.

### Docs
- README: implemented-list entries for both changes, and the kill-switch section mentions the red tab icon.

---

## 2026-11-27 10:26:57 -0500: README: implemented changes / fixes section

- **Branch:** `20261127-db-port`
- **Commit:** `3aab31d`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Docs
- New README section, **"Implemented changes / fixes"**, with three parts (wish list, problems fixed, docs added), newest first. Each entry has its commit ID and a pointer to this changelog.
- Known Issues:
  - "No control over the containers" removed, since it's done.
  - "Graphs can show the wrong router" notes that the destination part is fixed, while intermediate hops are still open.
- The pre-release "sampling time and graphing time" note is kept as written, with an "Update: fixed" line added.

---

## 2026-11-27 10:25:01 -0500: Optional, configurable database host port

- **Branch:** `20261127-db-port`
- **Commit:** `ee6f9f8`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Added
- **`compose.db-port.yml`**, an optional overlay that publishes the database on the host, for connecting with `psql` or a GUI client from outside Docker.
  - **Off by default:** the app doesn't need it, since it reaches the database inside Docker's own network.
  - **Turning it on:** add `COMPOSE_FILE=compose.yml:compose.db-port.yml` to `.env`. Plain `docker compose up -d` keeps working.
  - **`POSTGRES_HOST_PORT`** (default `5432`): set e.g. `5433` to avoid clashing with another Postgres on the same host.
  - **`POSTGRES_HOST_BIND`** (default `127.0.0.1`): this machine only, so the database isn't exposed to the network by accident.

### Docs
- `.env.example`: a commented-out `COMPOSE_FILE` line, plus `POSTGRES_HOST_PORT` and `POSTGRES_HOST_BIND`.
- README:
  - Settings table rows for the three new settings.
  - A new section, "connecting to the database from the host".
  - The to-do entry is removed.

### Notes
- If you previously added a `ports:` mapping to the `db` service in `compose.yml` by hand, remove it before pulling. Otherwise `git pull` may conflict and the two mappings will clash.
- On Windows, separate the files in `COMPOSE_FILE` with `;` instead of `:`.

---

## 2026-11-27 10:01:22 -0500: Kill switch to stop/resume all polling

- **Branch:** `20261127-kill-switch`
- **Commit:** `c83a09c`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Added
- **Kill switch:** click the ◉ logo dot next to PINGTRACE to stop all pinging and tracing at once, without deleting targets or stopping containers. Click again to resume.
  - **Running:** the dot slowly pulses between a darker and lighter shade of the accent color. It stays still if the system's "reduce motion" setting is on.
  - **Stopped:** the dot turns solid red, and "not polling" appears under the name in a blocky pixel font. The countdown shows "— polling stopped".
- **The stop is real, not just visual:** every worker is stopped immediately, killing any running `mtr`, and nothing new starts while stopped. Tested: 0 `mtr` processes and 0 probes sent within 2 seconds.
- **It sticks:** the state is saved in a new `app_settings` table, so it survives page reloads and container restarts (startup logs a warning if polling is stopped).
- **Every browser stays in sync:** each change is pushed over the live connection to all open browsers.
- **API:** `GET /api/polling` and `POST /api/polling` with `{"paused": true|false}`.
- **Font:** Press Start 2P (SIL Open Font License), bundled in `frontend/fonts/` with its license so it works offline. The actual Minecraft font is proprietary, so this is the closest free equivalent.

### Changed
- `/health` reports `"status": "paused"` (HTTP 200) while polling is stopped, instead of flagging every target as stale, so the container doesn't go `unhealthy`. New field: `polling_paused`.
- README: the kill switch moved from "Things I want to do" to a usage section.

### Notes
- The label sits under the name rather than beside it, so showing it never shifts the toolbar. Beside it, the label made the toolbar wrap onto a second row at common window widths.

---

## 2026-11-27 09:34:42 -0500: Time ranges, pop-out graphs, 90-day retention

- **Branch:** `20261127-time-ranges` (built on `20261127-loss-accuracy`)
- **Commit:** `60ebe58`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Added
- **More presets:** the range picker gains Last 2 days, 5 days, and 7 days.
- **Custom…:** "last N" minutes, hours, days, weeks, months (30 days), or years (365 days), as a live range. It warns when the range reaches further back than the data is kept. Once applied, it shows in the picker as its own entry (e.g. "Last 3 weeks").
- **Absolute…:** start and end as `YYYY/MM/DD HH:MM:SS` in local time, prefilled with the last hour. Impossible dates and backwards ranges are rejected. Graphs, tables, and NOC View show that range and **stop live-updating**; the countdown shows "— fixed range, not live".
- **Pop-out graphs:** a ⧉ button on every graph opens just that graph in its own window. Live ranges keep updating; absolute ranges stay fixed. The graph fills the window and refits when resized.
- **Configurable retention:** `PINGTRACE_RETENTION_DAYS` (default **90**, minimum 7) in `.env`, `compose.yml`, and the README settings table.

### Changed
- **Data retention went from 30 to 90 days.** At startup (safe to repeat) the app also:
  - Switches to 1-day storage chunks.
  - Compresses data older than 1 day, typically to a tenth of the size or less.
  - Creates a 1-minute rollup (`ping_samples_1m`) that TimescaleDB keeps up to date, including the newest minutes. Existing history is backfilled into it in the background.
- **Long ranges read from the rollup:** graphs with data points of a minute or more, and table stats over an hour or more. A 7-day graph reads about 10,000 rows per hop instead of about 600,000.
- **API:** `/summary` and `/history` accept `window_minutes` (now fractional) or `start` and `end` (epoch seconds). `/history` returns `range_start` and `range_end`, which the graphs use for their time axis. New `/api/config` endpoint returns `retention_days`.
- **Time axis:** tick spacing and labels work for spans from minutes to years, aligned to local time, so day ticks land on midnight.

### Notes
- After deploying, the first startup sets up compression and starts the rollup backfill. On a big database the backfill can take a few minutes; graphs work meanwhile, just slower for long ranges.
- No image rebuild is needed. `docker compose up -d` recreates the app container with the new setting.
- Absolute ranges show historical stats next to the current path; the hop list itself is the current one.

---

## 2026-11-27 09:27:58 -0500: Accurate destination loss and honest loss bars

- **Branch:** `20261127-loss-accuracy`
- **Commit:** `2dee601`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Fixed
- **Outages were invisible on the destination graph.** mtr stops reporting at the first unanswered hop after the last one that replied. During a blip it might report hops 1–2 plus `3:???` for a 14-hop path, so the destination got no sample at all for that sweep, not even a drop. In local data, 1.1.1.1 showed 0.0% loss despite real outages. The missing hops, up to the known destination, are now recorded as drops.
- **Overview sometimes graphed the wrong router ("temporary red").** Overview treated whatever was currently the last hop as the destination. After a truncated sweep, or when the route changed length, it briefly graphed an intermediate router instead. Those routers drop 7–12% of probes from rate-limiting, so the graph flashed red for a cycle or two. Now:
  - Each sweep's destination sample is flagged when it's recorded (`ping_samples.is_dest`, added automatically at startup), and Overview reads the destination by that flag.
  - The destination series stays one series even when the route moves the destination between hop numbers.
  - The path is only treated as shorter when the destination actually answers at a lower hop.
- **Loss bars exaggerated loss.** Each bar was drawn at least 2px wide, so on 30–60 minute windows (1-second data points) a single dropped probe looked like a solid wall of loss. The server now sizes data points to the graph's pixel width (`max_points`, snapped to round bucket sizes) and reports the bucket size. Each loss bar is exactly one bucket wide, with height equal to the share of probes lost in it.

### Docs
- `docs/hop-identity.md`: status updated. The destination is handled; intermediate hops and Selectable's per-hop graphs are still grouped by position.

### Notes
- Data recorded before this change has no destination flag and no filled-in drops. Overview falls back to the old behavior for those rows, so older history keeps its quirks.

---

## 2026-11-15 22:41:18 -0500: Fix process leak that stopped data collection

- **Branch:** `20261115-process-leak-fix`
- **Commit:** `b1ba853`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Fixed
- **Data collection stopped after less than an hour.** Each `mtr` run left a forked child behind that was handed to the container's process #1 (the Python web server), which never cleaned them up. They piled up as zombie processes, about one per run (124 in 60 seconds with two targets), until the container hit its process limit. Then `mtr` failed with "Unable to start net module", and even `docker exec` couldn't start a shell. The image now runs `tini` as process #1, which cleans them up; zombies stay at 0.
- A timed-out `mtr` now gets its whole process group killed, helpers included.
- The supervisor's database query has a 10-second timeout so it can't hang.

### Added
- `/health` reports:
  - Per target: seconds since its last successful sweep, and its last error.
  - Total and zombie process counts, and database pool usage.
- `/health` returns 503 "degraded" when any target has no data for 30s or 5× its interval (whichever is longer), the supervisor stalls, or zombies exceed 50.
- A `compose.yml` healthcheck that marks the container `unhealthy` in `docker ps` when `/health` reports a problem. Docker doesn't restart unhealthy containers on its own.
- Timestamped logs, including workers starting and stopping.

### Notes
- Deploying this needs an image rebuild: `docker compose up -d --build`.

---

## 2026-11-15 00:13:09 -0500: README: running behind nginx

- **Branch:** `20261115-readme-todos`
- **Commit:** `3a9b5bf`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Docs
- New README section, "running it behind nginx (or another reverse proxy)". Live updates use a WebSocket at `/ws/live`, and reverse proxies that don't pass WebSockets through leave the page stuck on `time to update: ◴ reconnecting`. The section covers:
  - The nginx `location /ws/` block, with what each line does.
  - The Docker catch: `127.0.0.1` inside an nginx container is the container itself.
  - Checking the config and reloading nginx.
  - A `curl` test to tell a proxy problem from an app problem.

---

## 2026-11-15 00:02:08 -0500: README to-dos: Postgres host port, kill switch

- **Branch:** `20261115-readme-todos`
- **Commit:** `fb17239`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Docs
- README "Things I want to do": a configurable Postgres host port in `.env` (e.g. `5433:5432` to avoid clashing with another Postgres container). The note suggests making the mapping optional and binding it to `127.0.0.1` by default.
- README "Things I want to do": a kill switch to pause all polling. Clicking the logo dot toggles it. When stopped, the dot turns red with a "not polling" label in a Minecraft-style font; when running, the dot pulses. It must stop the backend workers too, not just the UI.

---

## 2026-11-14 23:34:34 -0500: Overview view, update countdown, real polling intervals

- **Branch:** `20261114-ui-improvements`
- **Commit:** `459fd47`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Added
- **Overview** view, just left of Selectable: one large graph per target, destination hop only, with no hop tables. Click a graph to open that target in Selectable. The history API gets a `dest_only` option for it.
- **"time to update" indicator**, shown after the "show all" checkbox in NOC View and in a thin bar above the table header in the other views.
  - It follows the target selected in the dropdown, and names that target in views that show several.
  - At 1s or faster it shows a spinning `◴ ◷ ◶ ◵`.
  - Above 1s it counts down once per second, holding at `1s` if an update is a few milliseconds late.
- **Draggable divider** between the hop table and the graphs in Selectable. Your size is remembered; double-click resets it.
- **Auto-scale graphs** checkbox (Selectable and Overview) that sizes the graphs so they all fit without scrolling. Your choice is remembered.
- `docs/hop-identity.md`: write-up of the path-shift problem below and the fixes considered. Also a new README known-issue entry.

### Changed
- Views renamed: Split View → **Selectable**, Row View → **Trace View**, Terminal / NOC → **NOC View**.
- Graph selections are now remembered per target. The first time you view a target, only its destination is selected.
- Graphs only move when their target delivers new data. Each graph's time axis ends at the moment its data arrived, so redraws (resize, theme, divider drag) don't shift it. The 2-second redraw timer is removed. In Overview, each graph refreshes on its own target's schedule.
- NOC View: IPs use the normal text color and target names the accent color. Only Status is green or red, and Time and Since are plain. The font is 13px to match the other views.
- `mtr` is now started at a fixed rate (one run every interval) instead of "run, then sleep for the interval".

### Fixed
- **Polling intervals weren't real.** With one round of probes per run (`-c 1`), every `mtr` run waited its default 5-second grace time for late replies, so every target actually updated about every 5.2s whatever its interval. The grace time (`-G`) now scales to the interval (interval − 0.3s, between 0.2s and 5s). Measured gaps between updates: 0.45–0.55s at 0.5s, 0.95–1.05s at 1s, 1.96–2.03s at 2s, 4.96–5.05s at 5s. Trade-off: a reply slower than the grace time now counts as a drop for that sample.
- Graphs drew wider than their cards, by the card padding.

### Known issue (documented, not fixed)
- When a path gains or loses a hop partway along, graph selections and data series follow the hop's position instead of the router. Graphs can briefly show a neighboring router's data. See `docs/hop-identity.md`.

### Notes
- Backend changes only take effect after restarting the app container (`docker restart pingtrace-app`). Only the frontend is picked up from the mounted code without a restart.
- Polling cost, measured on one 15-hop target: about 3 probes/s at 5s and 32 probes/s at 0.5s, roughly 3 KB/s of ICMP traffic at 0.5s. The rate drops back immediately when the interval is raised; the old polling loop and its `mtr` are stopped within about a second. Active targets are polled continuously while the containers run, whether or not a browser is open.

---

## 2026-11-14 16:08:39 -0500: Uniform, compact row spacing; `.env` docs

- **Branch:** `20261114-ui-and-longevity`
- **Commit:** `7706194`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Changed
- All three views (Split, Row, Terminal/NOC) now use the same row spacing as Terminal: no lines between rows, no extra padding, and a fixed line height. The spacing is set by CSS variables at the top of `frontend/themes.css`:
  - `--row-line-height`
  - `--row-pad-y`
  - `--row-pad-x`
  - `--group-gap`
- The line height is tuned so the box-drawing characters (`├─`, `└─`) touch from row to row and each tree reads as one continuous line. Going above about `1.25` lets small gaps show again.
- Tree branches now start directly under the target's marker (`◉` in Terminal, `▾` in Row View) instead of two characters in.
- Row View now has a small gap between target groups, matching Terminal.
- The latency-range mini-graph and the checkboxes are smaller so they fit the tighter rows.
- Added `SF Mono` and `Menlo` to the monospace font list so the tree characters line up on macOS.

### Fixed
- The `i:root` selector typo at the top of `themes.css` is now `:root`.

### Docs
- README: new "configure" section covering `.env.example` → `.env`, a table of every setting, and a warning that the DB credentials only apply when the database is first created.
- README: typo fix ("becaus" → "because").

---

## 2026-11-14 15:56:24 -0500: Fresh-install fix, UI stall fixes, configurable containers

- **Branch:** `20261114-ui-and-longevity`
- **Commit:** `2d9e521`
- **Author:** n8cn, with Claude Opus 5.5 (Claude Code)

### Fixed
- **Fresh installs never pinged anything.** The code reads a `targets.protocol` column that `db/init.sql` never created, so a clean `docker compose up` logged `column "protocol" does not exist` forever.
  - Added the column to `init.sql`.
  - Added a startup migration in `backend/db.py` that adds it to older databases.
- **The UI stopped showing live data after roughly 30 minutes.** Likely cause: every live update made the browser fire new API requests with no limit on how many could pile up. The Terminal/NOC view also re-downloaded the full 15-minute history of every target on every update. As data built up, the server couldn't keep up, and the backlog starved the ping worker of database connections.
  - Frontend (`frontend/app.js`):
    - Each view now has at most one request in flight; extra update calls merge into one follow-up.
    - Every request times out after 10 seconds.
    - Terminal sparklines request about 100 points per hop (`max_points=96`) instead of thousands.
    - If the WebSocket goes quiet for 30 seconds, it is closed and reopened.
    - The view refreshes on reconnect and when the tab becomes visible again.
    - Charts line their time axis up with the server's clock, so a skewed container clock (e.g. podman on Mac after sleep) can't push the data off the chart.
  - Backend:
    - A hung `mtr` is killed after the timeout instead of being left running.
    - Database queries and connection waits now have timeouts.
    - The WebSocket sends a heartbeat every 10 seconds when idle.
    - The history endpoint takes a `max_points` parameter and returns `server_time`.
  - This fix still needs a multi-hour run to confirm; the 30-minute stall wasn't reproduced directly.
- `backend/worker.py` had duplicate definitions of `start`, `stop`, and `_supervise_targets`. Python silently used the second copy. The duplicates are removed.
- Reverse-DNS lookups no longer start a duplicate lookup for an address that's already being resolved, and running lookups can't be garbage-collected partway through.
- The running ping worker now picks up warn/bad threshold changes without a restart.

### Added
- `.env` support in `compose.yml`, with `.env.example` as a template. Configurable settings:
  - `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`
  - `PINGTRACE_BIND`, `PINGTRACE_PORT`
  - `PINGTRACE_MAX_HOPS`, `PINGTRACE_MTR_TIMEOUT`, `PINGTRACE_DB_POOL_SIZE`
  - `COMPOSE_PROJECT_NAME`
- `.env` added to `.gitignore`.

### Changed
- The default max hops went from 15 (hardcoded) to 30, the usual traceroute default. Set `PINGTRACE_MAX_HOPS` to change it.

---

## 2026-11-14 15:44:10 -0500: README first draft

- **Branch:** `20261114-ui-and-longevity`
- **Commit:** `6ea7dfc`
- **Author:** n8cn
