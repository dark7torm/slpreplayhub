# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users
Any Super Smash Bros. Melee player who records games with Slippi and ends up with a pile of `.slp` replay files from netplay, locals and tournaments. They come to turn that pile into something organized and findable. (Confirmed: intended for any Melee player, not only the author.)

## Product Purpose
Slippi Replay Hub takes raw Slippi replays (single `.slp` files or whole tournament zips) and organizes them: grouping games into sets, attaching sets to events, filing them into folders, and making them easy to find and download again. Organizing replays is the primary job; stats and sharing build on top of a well-organized library. Success means a player can drop in a folder of replays and quickly end up with a clean, browsable library of their sets.

## Positioning
It works from the replay files themselves: it parses each `.slp` for characters, stage, tags, connect codes, stocks and dates, automatically groups games into sets, filters a tournament zip down to only the player's own sets (by tag or character), and links sets to start.gg events.

## Operating Context
Used after sessions or tournaments, with replay folders exported from a Slippi/Dolphin setup, stream PC or shared drive (often as zips). Players move between uploading, reviewing newly imported games, assigning them to sets and players, and browsing their library by character, opponent and event.

## Capabilities and Constraints
- Upload individual `.slp` files or a `.zip`; zip import keeps only the player's sets unless "Import every set" is ticked; duplicates are detected by file hash; unreadable replays are reported per file with a reason.
- "To review" queue (pipeline) for newly imported games; assign games to sets and players; mark which player is "me".
- Sets, events (with start.gg link lookup), folders, and a library organized by opponent character, opponent and event.
- Search and filters; download a game, set, folder or selection (zip).
- Share links for sets/folders.
- Data page: explorer, breakdowns (win rates, matchups, over time) and a predictor; read-only SQL explorer.
- Stack: FastAPI + Postgres backend run via Docker; frontend is plain HTML/JS pages in `backend/static/` (`index.html`, `data.html`).
- Undecided: accounts/sign-in for multiple users (currently a single shared library); hosting.

## Brand Commitments
None binding. Current name is "Slippi Replay Hub"; user said nothing in particular must be preserved.

## Evidence on Hand
- Melee character icons in `backend/static/characters/`.
- Sample replays in `testreplays/`.
- No testimonials, user counts or press; do not invent them.

## Product Principles
1. Organizing comes first: every screen should help turn loose replays into a clean library.
2. Let the replay data do the work: infer sets, players and events automatically, and ask the player only to confirm.
3. Never lose or silently drop a file: duplicates, failures and filtered-out sets are always reported clearly.
4. Speak the player's language: Melee terms (sets, ports, stocks, tags, connect codes, characters) as players use them.
