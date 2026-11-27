# Hop identity: why graphs can show the wrong router when a path changes

Status: **done.** Option B below is implemented for every hop, plus route-change tracking. This note records what was observed, why it happened, and the options considered.

**Done (2026-11-27, branch `20261127-router-identity`): option B for every hop.**
- **Identity:** answering hops are identified by router IP; hops that have never answered are identified by position (`pos:<n>`); the destination is `dest`. Table rows and graph series use these keys, so Selectable checkmarks and graphs follow a router when the route moves it. A router that leaves the path keeps its graph, titled "no longer in the path (pinned)".
- **Unanswered probes:** counted against the router last seen at that position, so per-router loss stays visible and the table keeps showing the IP (with `DROP`) instead of `???`.
- **Stats and history:** grouped by router (`/summary`, and `/history?by=ip`). The 1-minute rollup was rebuilt to include the router IP.
- **Route changes:** every change of router at a position is recorded (`route_changes`, kept as long as ping history, and drawn as markers on graphs). There's also a lifetime per-position summary (`hop_route_stats`: number of changes, the last one, routers seen) that drives the colored IPs in the tables. History recorded before this is backfilled once at startup.
- Option C's useful part is included: positions are still recorded and used for hops that never answer and for attributing drops.

**Done (2026-11-27, branch `20261127-loss-accuracy`):**
- Each sweep's destination sample is flagged (`ping_samples.is_dest`) when it's recorded. Overview reads the destination series by that flag, so it follows the destination when the route changes length.
- Truncated mtr reports are filled in. When mtr stops early (e.g. during an outage it reports hops 1–2 plus `3:???`), the missing hops up to the known destination are recorded as drops. The path is only treated as shorter when the destination actually answers at a lower hop. Before this, outages left the destination with no samples at all, so they didn't show as loss, and Overview briefly graphed an intermediate router as if it were the destination.

**Not done:** option D (grouping routers that take turns at one position into a single "logical hop"). If parallel links make some rows noisy, that's the next step.

## What was observed

A target with a 15-hop path had hops 13, 14 and 15 (the destination) checked for graphing in the Selectable view. For a few updates a new router appeared partway along the path, making it 16 hops long. The checked rows briefly covered the routers that are normally at positions 12, 13 and 14. The destination was left unchecked. Then the path went back to 15 hops and everything looked normal again.

## Why it happens

Every hop is identified only by its **position in the path** (`hop_number`):

- `ping_samples` stores each sample under `(target_id, hop_number)`. The router's IP is recorded, but nothing groups by it.
- `hop_states` keeps one row per position. When the path gets shorter, the rows past the new end are deleted.
- The `/summary` stats and `/history` graph series are grouped by `hop_number`.
- The frontend saves graph selections as position numbers.

When a router is inserted (or removed) partway along the path, every hop after it changes position, but the selections and the data series don't move with it.

### What was recorded and shown during the event

| You had checked | What was actually at that position for those updates |
|---|---|
| hop 13 | the router normally at hop 12 |
| hop 14 | the router normally at hop 13 |
| hop 15 (destination) | the router normally at hop 14 |
| (unchecked) | the destination, now at hop 16 |

- Each checked graph got a few data points from the router one position earlier. On the destination graph this looks like a short dip in latency, but those points are the router before it, not the destination.
- The destination's real samples were saved under hop 16, which wasn't graphed.
- When the path went back to 15 hops, the hop-16 row was deleted from `hop_states`. The mixed-up samples stay in `ping_samples` under positions 13–15.
- The UP/DOWN tracking is also per position, so a path change can briefly apply one router's failure counts to another.

### A second problem: unanswered probes have no IP

When a router doesn't reply to a probe, mtr reports the host as `???`, and that's what gets stored. That sample can't be linked to any router. Any switch to grouping data by router has to deal with this, or packet loss on individual routers will quietly disappear from the graphs.

## Options considered

### A. Pin selections by IP only (frontend only)
Save checked rows by IP address and map them back to whatever position each IP is at now.
- ✅ Small change. The checkmarks follow the routers.
- ❌ Doesn't fix the data. Graphs and stats are still grouped by position, so they still pick up points from whichever router held that position.
- **Verdict:** not enough on its own.

### B. IP as the hop's identity, position kept as a recorded detail (recommended)
- **Selections:** each checked row is saved by its IP. The destination is saved as "the destination", wherever it ends up. Hops that never reply (`???`) have no IP, so they stay pinned by position.
- **Stats and graphs:** grouped by `ip_address`. A router's graph only contains that router's samples, and the destination's graph only the destination's.
- **Unanswered probes:** an unanswered probe at position N is counted as a drop for the router last seen at position N, so per-router loss is still visible. Side effect: the table keeps showing the router's IP with `DROP` instead of flickering to `???`.
- **Position:** still stored with every sample, so you can still tell where a router sat in the path.
- ✅ Fixes both the selections and the mixed-up data, and works across path changes.
- ⚠️ If two routers take turns at the same position (traffic split across parallel links), each gets its own series. The table row shows whichever replied last.
- ⚠️ Data recorded before this change keeps `???` for drops, so older history will show less loss for individual routers.
- **Scope:** `db.record_hop_sweep` (drop attribution, and no longer overwriting the IP with `???`), the `/summary` and `/history` queries, Overview's destination lookup, and the frontend's selection model.

### C. A combined position + IP key as the identity
Treat `(hop_number, ip_address)` together as the unique key.
- ✅ Keeps hops apart in two rare cases: a routing loop or certain carrier networks (MPLS) where the same IP replies at two positions in one trace, and routers that never reply (they would key on position).
- ❌ Doesn't help with the actual problem. When the path shifts, the same router gets a new key, so its graph splits into two series and its pin is lost unless it's matched by IP anyway.
- **Verdict:** as the primary key it makes things worse. The useful parts are already in **B**: position is the fallback for `???` hops and is how drops get attributed. The duplicate-IP case can be handled within B by grouping on `(ip, how many times that IP has appeared so far in the sweep)`.

### D. Generated "logical hop" IDs
Cluster the IPs that take turns at the same position into one "hop line" with a generated ID, and graph that.
- ✅ Gives one tidy row per hop when traffic is split across parallel links.
- ❌ Needs clustering rules (how long, how often), persistent IDs, and a way to handle clusters merging or splitting. Much more complex.
- **Verdict:** maybe later, on top of B, if parallel-link paths turn out to be common in practice.

## Recommendation

Do **B**. Use position (the useful part of C) only for routers that never reply, for attributing drops, and as a recorded detail. Revisit **D** if the parallel-link behavior turns out to be noisy.

## Related: per-hop polling rate

Also considered: running a fast endpoint-only prober plus a slower full trace, and filling in the hop data from the slower one. It isn't needed for speed now. A full `mtr` trace finishes in about 0.2s plus its grace time, and the grace time is now scaled to the interval. It could still be worth doing later for distant targets at sub-second intervals, for running many targets, or to reduce how much routers rate-limit their replies.
