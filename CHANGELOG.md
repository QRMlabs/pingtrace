# Changelog

All notable changes to PingTrace are recorded here, newest first.

Each entry lists:
- **Date:** when the change was committed (local time with UTC offset).
- **Branch:** the branch it was made on.
- **Commit:** the short commit ID. Run `git show <id>` to see the full change.
- **Author:** who made the change, and any AI assistant that helped.

A commit can't contain its own ID, so changelog updates are committed separately, right after the changes they describe.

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
