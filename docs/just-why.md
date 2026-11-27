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

It put something working (testing in the CLI with mtr parsed-output) in my terminal pretty quickly. Noice. Next step was getting that data into the database - which worked pretty quickly. After that it was leveraging the GUI in a basic one-page form to orchestrate targets and visualize reporting. 