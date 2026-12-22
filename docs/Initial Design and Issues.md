
### Known Issues
#### sticky pins vs. DNS that only hands out part of the list
Hostname targets get "pinned" to one IP now (see below), and the pin only moves when DNS stops returning it. Problem: some big services have a pool of like 30 addresses and only hand you a random 8 of them on each lookup. So a perfectly good pinned IP can just... not show up in one answer, and we'll re-pin anyway. You'd see extra yellow "endpoint change" ticks for no real reason. Fix would be something like "only move after it's missing 2 checks in a row" or "remember everything seen in the last hour." Not doing it yet. The CDN that started all this returns the same handful every time, so it's fine there.

### Wishlist - Things I want to do
#### Sessions
Right now this is great for ad-hoc, because I can build it, use it, and destory it when I'm done. Mission accomplished. But what if I put this on an internal server and my friend Bob wants to monitor the yahoo stocks page? well if he adds it, I see it also. I might not want to. Seems like this is a good case for sessionizing things.

#### Authentication
OK I don't really want to do this at all, but SOMEONE is going to put this somewhere it really shouldn't be and then someone else is gonna pop something... and it also seems like a good way to use session-based iterations of it. It also serves as a form of "control" so that Bob doesn't tell 500 of my other friends to "go check out this server" and then if 500 people add 2 targets my poor engine container is pinging over 1000 hosts or worse. So, yeah, as much as I hate the idea of tackling authentication in a meaningful and best-practice way, it seems like we need a control point and way to separate user spaces. 

#### somehow plan and implement the CLI front end
because that's what got my brain re-interested in doing this. Do I want it to interface with an already running instance? do I want it rolled into a portable bundle of something? idk yet. input?

#### SECURRRRRRITY
since we're using nginx, is there a way I can roll a TLS cert so we can use https://hostname-port-whatever to get to the front end, having nginx present the secure side? IDK maybe there's a module for that I can just use that already exists. Seems useful. Most browsers hate http:// links now because people at large are inherently prone to not knowing what they're doing so instead of teaching, the IETF and Google are bent on TLS for everything by default, and if you don't things don't work. and OH you have a cert that's 30 days old? FOR SHAME. anyway maybe making the frontend compliant with this BS is a good idea for when the internet gets even more dumb.

#### graphs for multiple targets in Trace View
In Trace View, let me check boxes on hops across *any* of the displayed targets and have those graphs show in a lower pane, like Selectable does for one target. Example: with 3 targets, check the first and last hop of each to get six graphs at once. Right now clicking a hop in Trace View jumps to Selectable with just that one hop.
- Probably reuses Selectable's graph pane: the draggable divider, auto-scale, and pop-out buttons.
- Each graph's title needs to say which target it belongs to.
- Should follow routers like Selectable does (pinned by router, not hop position), and remember the checked hops per target.

#### track every address a hostname resolves to
Right now a hostname with 4 A records gets pinned to one of them. What I'd actually like for CDN / load balanced stuff is the option to trace *all* of them, grouped under the hostname, so I can tell if it's one box being dumb or the whole thing. Costs N times the pinging, and the set of addresses changes over time, so there's some thinking to do about adding/retiring addresses. Later.

### Implemented changes / fixes
Things that used to be on the lists above and are now done, newest first. Each one has a commit ID (`git show <id>` to see it). The [CHANGELOG](CHANGELOG.md) has the full details.

#### from the wish list
- **Route-change ticks instead of lines**: the full-height blue line for every route change was distracting, so now it's a little 5px tick mark just below the graph's bottom edge. It never touches the latency line or loss bars, and it stays visible no matter how small the graph gets (1% of the graph height worked out to about a pixel, which is basically invisible). There's a checkbox next to "route change" in the graph legend to turn them on and off for all graphs, and it remembers your choice. (`7727228`)
- **Route-change tracking**: the IP of any hop whose router has changed since the target was added is shown in a distinct blue-violet in Selectable, Trace View, and NOC. Hovering shows how many changes, the last one, and which routers were seen. Graphs get a small tick just under the time axis wherever the route changed at or before that hop.
- **Favicon**: the ◉ logo as the browser tab icon. It turns red while polling is stopped.
- **Configurable Postgres host port**: optional, off by default, set from `.env`. See "connecting to the database from the host" below. (`ee6f9f8`)
- **Kill switch**: click the ◉ logo dot to stop or resume all polling. It survives restarts. See "stopping all polling" below. (`c83a09c`)
- **Longer and custom time ranges**:
  - 2, 5, and 7-day presets.
  - Custom "last N minutes to years".
  - Absolute start/end ranges, shown static.
  - A pop-out button on every graph.
  - History kept for 90 days by default (`PINGTRACE_RETENTION_DAYS`), with older data compressed.

  (`60ebe58`)
- **UI improvements**:
  - New Overview view (one big graph per target).
  - Views renamed to Selectable / Trace View / NOC View.
  - A "time to update" countdown.
  - A draggable divider between table and graphs, and an auto-scale graphs option.

  (`459fd47`)
- **Uniform, compact line spacing** in every view, with the ASCII tree lines connecting. (`7706194`)
- **Control over the containers**: DB user, password, and name, web port and bind address, max hops, `mtr` timeout, pool size, and container name prefix are all set in `.env`. See "configure" below. (`2d9e521`)

#### Problems fixed
- **The destination kept changing on hostnames with multiple A records**: A site I was testing has 4 addresses (all the same CDN), and `mtr` looked the name up fresh on every single run, so the "destination" was a different box from one sweep to the next. Its stats were a blend of all 4, the swaps got counted as route changes, and every sweep was a DNS lookup (~170k a day per target at 1s, all for nothing). Now hostnames get **sticky pinned**: resolved once when added, traced by IP, and re-checked every 5 minutes. The pin only moves if DNS stops returning that IP, and when it does, that's logged as an *endpoint change* (yellow tick on the destination graph, with its own checkbox) instead of a route change. IPv4 gets pinned unless the name only has IPv6. The dropdown shows what's actually being traced, like `example.com → 203.0.113.10 (1 of 4)`, and the destination row gets a little `pinned` tag (hover it for the full list), so a screenshot answers "wait, what are we actually pinging?" on its own. If DNS breaks, it keeps tracing the pinned IP and `/health` shows a warning. (`04b613d`)
- **The ✕ button didn't actually delete a target**: pick a target, hit ✕, and it just... kept pinging. Forever. Deleting a target also deleted all of its history in one go, and with weeks of 1-second samples that took longer than the database's 15-second limit, so the whole delete got rolled back and the UI didn't bother telling anyone. Now ✕ removes the target right away (polling stops within a second) and the history gets cleaned up in the background. If the app restarts mid-cleanup it picks up where it left off. Adding the same host back while it's still being cleaned up tells you to wait a minute. (`6a55d0f`)
- **Typo'd hostnames got added and then did nothing**: I added a `.com` that turned out to be a `.ca`, and it just sat there saying "waiting for data." Now hostnames get looked up before they're added, and if it doesn't resolve you get red **NXDOMAIN** text next to the input instead of a target that never does anything. IP addresses skip the check. Fun side note: Docker + Tailscale's DNS can take ~8 seconds to say "nope" for some names, so give it a sec. (`0141520`)
- **Graphs could show the wrong router when the path changed**: hops were tracked by position, so when a router appeared or disappeared partway along the route, graphs and selections picked up a neighboring router's data. Hops are now tracked by router, so checkmarks and graphs follow it. Unanswered probes count against the router last seen at that position, so rows no longer flicker to `???`. Details: [docs/hop-identity.md](docs/hop-identity.md).
- **One bad target made the whole container `unhealthy`**: e.g. a typo'd hostname or a host that's down. Now `/health` lists it under `warnings` with status `"warning"` (still HTTP 200). It only returns 503 for app-wide problems: nothing collecting at all, the supervisor stalled, or leftover processes piling up.
- **Wrong loss on destination graphs**:
  - Outages didn't show as loss at all.
  - Overview briefly graphed an intermediate router as the destination (the "lots of red, then it goes away" effect).
  - Single dropped probes looked like solid walls of loss on 30–60 minute views.

  (`2dee601`)
- **Data collection stopped after less than an hour**: leftover `mtr` processes piled up until the container couldn't start new ones. Fixed by running `tini` as the container's init process. `/health` now reports per-target freshness, and the container shows `unhealthy` when collection is stuck. (`b1ba853`)
- **Polling intervals weren't real**: every target updated about every 5 seconds regardless of its interval. 0.5s and 1s now update at 0.5s and 1s. (`459fd47`)
- **The UI froze after a while**: the browser piled up requests until the server couldn't keep up. Fixed by limiting each view to one request at a time, plus timeouts and automatic reconnects. (`2d9e521`)
- **Fresh installs never pinged anything**: a missing database column. (`2d9e521`)


### Issues encountered prior to the first release and some notes
#### sampling time and graphing time
The very first thing I had an issue with was that I wanted sub-second polling options. Not like "pingflood tool" level but .5s (at least for now). MTR could do that, but the graph wasn't updating. We tweaked lots of things, including MTR and it putting data into the db, and finally we have something close to real-time at the .5s polling rate. Right now anything less than that with a ton of hops takes "longer than .5s to complete, store, and iterate on" so the visualizer graphs kinda don't show the data right away, but that's something we can fix later. 1s seems nice. 5s and later are EXACTLY what I wanted to be able to point this tool at a group of targets and see if there is loss over an hour or five. 

**Update:** fixed. It turned out every target was really updating about every 5 seconds whatever its interval, because each `mtr` run waited out a 5-second grace period. 0.5s and 1s now really update at 0.5s and 1s. See "Implemented changes / fixes" below.

#### all hops weren't being traced
This seems to happen on my mac using podman, but not under linux/docker. so it's probably one of those things that when I ask someone else about all they can say is "well there's your problem - macs suck." so. I guess that's that, eh?  Seriously I did end up changing how mtr polls and made some permissions changes in the container to facilitate it, but I guess there are real limitations depending on the platform you deploy on, so be aware of that, or help me fix it some time. :) In any case, I have noticed that sometimes it works alright on the mac, sometimes it does not. I don't see that under linux. neat. 


#### Docs added
- **Running behind nginx**: the WebSocket proxy settings needed for live updates. (`3a9b5bf`)
- **CHANGELOG.md**: it seemed like the right thing to do. (`tbd`)
