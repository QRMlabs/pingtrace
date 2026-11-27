# Hello There
Hi!

## Why did I make Robots build this?
Oof, let's find out.

### Background
Here's something that annoyed me in the early 2000's: 
Pete Ness wrote this AMAZING windows program called Pingplotter (Nessoft). 
I used it daily. I loved it. I **needed** it. 
But I wasnt "really" a windows user. I remember using wine and VMs to run it on non-microsoft platforms. 

OH JOY one year (2016) when Pingman Tools released a version for MacOS. and it was ... meh. 

Cool features got added over time. Stability improved. But I sat there REALLY waiting for a macOS version that was better, or even better yet - a *nix version. 

There was always mtr and a host of other tools, but PingPlotter "presented well" above my station at the time in reports of performance and monitoring, and as evidence. It was low-overhead, had a GUI interface, and others could manipulate it if needed. 

I tried other things (such as ghostping on a multi-access vm, etc) but everyone else always "found it too hard" and asked for PingPlotter. 

I'd move on to different things and left the need for having PingPlotter behind when I did. 

### Timewarp
The other day (10nov2026) another engineer friend of mine sent a screenshot of a Powershell script he had written to quickly monitor the down/up status of firewall clusters he'd orchestrated updates for. It looked a little like what you see in the Console View of this program. Simple red/green marks in the status and some basic information on status/timing. simple, fast, and an AI wrote it for them in a snap. 

Immediately I thought "didn't I see AI just rewrite a video game? I bet I could get AI to build a containerized platform-independent web-based app that does the things PingPlotter used to do, focusing on the things I really liked about it."

So I opened up Gemini (because maybe I had too much whiskey? idk) and in under an hour or so I had....something that did things. Huh. Could I be among those elite among the masses capable of pushing some AI-slop vibe-coded mess to github, taunting others out there with the prospect of trying to take this pile of putrid, cursed characters and arrange them into something that actually works? This is my attempt to find out. 

### Are you my Guinea Pig?
I hope so. Please enjoy the pain and suffering you're wilfully accepting in trying to do anything with this code. It was lovingly constructed specifically for this purpose.

## What the hell did I tell them to do?

### My initial design constraints. 
#### TL;DR: 
- Python
- mtr
- PostGreSQL
- js

#### because i type stories idk
I don't know how to program. Well, i mean I did a bunch of c++ back in the 1900s. I don't want to go there again right now. I'd taken a couple stabs at learning Python for Network Engineers (shout out to Kirk Byers' free classes! loved 'em!) so when it came to gluing things together, in a way that was something my brain was (recently) somewhat used to, Python sounded like a great place to start.

Describing this initially to Gemini, it said "hey, btw, this thing called 'mtr' can really be your "engine" and it's been around a while, which means it's something you won't have to build out of Python raw calls or something else. Maybe less re-inventing the wheel sounds attractive to you?" and I was like "ok." Besides, maybe this opens up a pathway for remote "workers" to send data to a reporting node in the future. who knows. Wanna build that out for me?

The next thing it asked was about how to store the data. I like postgresql. Why? because a long time ago roliver told me it was better than mysql, mariadb and a bunch of other stuff, and the design philosophy around it was better, and ... shoot a bunch of other reasons I forgot. Maybe I had too much whiskey that evening as well because I don't remember all the reasons.. But anyway roliver is a great dude and I trust him and Gemini was all "good choice" so we sent it.

I told Gemini that first and foremost, what we're building needs to default to a "dark mode" motif because, well, i'm not a psychopath, and even if I am you can't prove it. But also maybe css-based themese would be nice in the odd case that a psychopath does find this utility useful some day and would like a non-dark-mode motif. I told Gemini that everything after those constraints was frosting on the cake. Because I like cake. 

I wanted something like the per-line per-hop "small stat graphs" with range markers like the Nessus software used, but also that I wanted a couple different "switchable" views. A selectable-target "summary" view that showed the target but broke out the hops, another view that kinda showed all targets with a hierarchy of hop-based times, and another that was almost "purely CLI" because eventually I want to have a component that just runs as a CLI frontend. So I can leave it open in a terminal on my 2nd montior. Because that's just the way I am. I fed it some screenshots from Google Image search and a screenshot of my engineer friend's program running, and Gemini was all "hold my beer." 

It put something working (testing in the CLI with mtr parsed-output) in my terminal pretty quickly. Noice. Next step was getting that data into the database - which worked pretty quickly. After that it was leveraging the GUI in a basic one-page form to orchestrate targets and visualize reporting. T

### Issues encountered prior to the first release and some notes
#### sampling time and graphing time
The very first thing I had an issue with was that I wanted sub-second polling options. Not like "pingflood tool" level but .5s (at least for now). MTR could do that, but the graph wasn't updating. We tweaked lots of things, including MTR and it putting data into the db, and finally we have something close to real-time at the .5s polling rate. Right now anything less than that with a ton of hops takes "longer than .5s to complete, store, and iterate on" so the visualizer graphs kinda don't show the data right away, but that's something we can fix later. 1s seems nice. 5s and later are EXACTLY what I wanted to be able to point this tool at a group of targets and see if there is loss over an hour or five. 

**Update:** fixed. It turned out every target was really updating about every 5 seconds whatever its interval, because each `mtr` run waited out a 5-second grace period. 0.5s and 1s now really update at 0.5s and 1s. See "Implemented changes / fixes" below.

#### all hops weren't being traced
This seems to happen on my mac using podman, but not under linux/docker. so it's probably one of those things that when I ask someone else about all they can say is "well there's your problem - macs suck." so. I guess that's that, eh?  Seriously I did end up changing how mtr polls and made some permissions changes in the container to facilitate it, but I guess there are real limitations depending on the platform you deploy on, so be aware of that, or help me fix it some time. :) In any case, I have noticed that sometimes it works alright on the mac, sometimes it does not. I don't see that under linux. neat. 

### Known Issues
#### the thing above where all hops might not get metrics graphed
as above.

### Things I want to do
#### Sessions
Right now this is great for ad-hoc, because I can build it, use it, and destory it when I'm done. Mission accomplished. But what if I put this on an internal server and my friend Bob wants to monitor the yahoo stocks page? well if he adds it, I see it also. I might not want to. Seems like this is a good case for sessionizing things.

#### Authentication
OK I don't really want to do this at all, but SOMEONE is going to put this somewhere it really shouldn't be and then someone else is gonna pop something... and it also seems like a good way to use session-based iterations of it. It also serves as a form of "control" so that Bob doesn't tell 500 of my other friends to "go check out this server" and then if 500 people add 2 targets my poor engine container is pinging over 1000 hosts or worse. So, yeah, as much as I hate the idea of tackling authentication in a meaningful and best-practice way, it seems like we need a control point and way to separate user spaces. 

#### somehow plan and implement the CLI front end
because that's what got my brain re-interested in doing this. Do I want it to interface with an already running instance? do I want it rolled into a portable bundle of something? idk yet. input?

#### SECURRRRRRITY
since we're using nginx, is there a way I can roll a TLS cert so we can use https://hostname-port-whatever to get to the front end, having nginx present the secure side? IDK maybe there's a module for that I can just use that already exists. Seems useful. Most browsers hate http:// links now because people at large are inherently prone to not knowing what they're doing so instead of teaching, the IETF and Google are bent on TLS for everything by default, and if you don't things don't work. and OH you have a cert that's 30 days old? FOR SHAME. anyway maybe making the frontend compliant with this BS is a good idea for when the internet gets even more dumb.

### Implemented changes / fixes
Things that used to be on the lists above and are now done, newest first. Each one has a commit ID (`git show <id>` to see it). The [CHANGELOG](CHANGELOG.md) has the full details.

#### Wish list
- **Route-change tracking**: the IP of any hop whose router has changed since the target was added is shown in a distinct blue-violet in Selectable, Trace View, and NOC. Hovering shows how many changes, the last one, and which routers were seen. Graphs get thin vertical markers wherever the route changed at or before that hop.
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

#### Docs added
- **Running behind nginx**: the WebSocket proxy settings needed for live updates. (`3a9b5bf`)

## how to use this mess (DRAFT - not yet complete)

### clone
clone the repo

### configure (optional, but please at least change the password)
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

### build
docker compose up -d

### use
use your browser! http://127.0.0.1:8080 if you're running it locally on a docker (or whatever `PINGTRACE_PORT` you set). If you put this somewhere else, edit the URL to suit your needs.

### stopping all polling (kill switch)
Click the pulsing **◉** dot next to PINGTRACE in the top-left corner to stop all pinging and tracing at once. Your targets aren't deleted.
- **Stopped:** the dot turns solid red, "not polling" appears under the name, the countdown shows "polling stopped", and the browser tab icon turns red too.
- **Resuming:** click the dot again.
- **It sticks:** the setting is saved in the database, so it survives page reloads and container restarts, and every open browser shows the same state.
- **Health:** while stopped, `/health` reports `"status": "paused"` (still HTTP 200), so the container doesn't show as unhealthy.
- **From the command line:** `curl -X POST http://127.0.0.1:8080/api/polling -H 'content-type: application/json' -d '{"paused": true}'` (`false` to resume).

### running it behind nginx (or another reverse proxy)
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