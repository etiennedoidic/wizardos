# WizardOS

Not an operating system. A layout and later a PWA on top of
[friendly-hosting](friendly-hosting/README.md).

## First-time owner

On the Mac that will host (or on a laptop while you develop):

```
./wizard-init.sh
```

It asks whether pages should be private (Tailscale only), public, or both.
Then it:

1. Writes `~/wizard/{app,data,seeds,blobs,config}` and puts the Wall in
   the existing public tree (`~/www/wall`).
2. Calls friendly-hosting `owner-init.sh` (users, Tailscale, Serve).
3. If you chose public or both, calls `enable-public-www.sh`.

It refuses to create a second owner instance if another macOS user on this
Mac already has `~/wizard/config/instance.json` with `"role": "owner"`.

`wizard-init.sh` does not itself run `sysadminctl`, `tailscale up`, ACL
writes, Funnel, cloudflared, or `pmset`. Those stay in friendly-hosting.

## Layout only

If the unix user already exists (a renter with SSH, or you re-running):

```
./scripts/wizard-layout.sh --role owner
./scripts/wizard-layout.sh --role renter
```

## Horlogium

The year sheet, the week lanes, and the daily list are
`apps/horlogium/ui/`. There is no separate Task Wizard app; these views
are Horlogium. Today stays at `today.html` (`day.html` redirects there).
`GET /api/today` and the append-only oplog at
`$WOS_DATA/horlogium/oplog.jsonl` still serve the daily checklist.

Moving, reordering, and crossing off a plan item uses Peon #3's
`GET /api/plan/items` and `PATCH /api/plan/items/{id}`. Horlogium does
not register those routes. If that API is missing, the pages use
`fixtures/plan.json`, `fixtures/plan.tsv`, and `fixtures/items.json`,
and say the edits are not saved.

The Grimoire note loop is `apps/horlogium/ui/grimoire.html`. It reads
Peon #3's `GET /api/grimoire/tree` (`{user, categories, directories,
notes}`), `GET /api/grimoire/notes/{id}`, `GET /api/scarab/proposals`,
and `GET /api/scarab/thread`. Horlogium does not register those
routes. A missing route uses the fixtures in that folder and the page
shows Sample data. `WOS_AI=off` still leaves browsing, Scarab filing
lines, undo, and proposals available. If a Scarab route is missing or
returns 503, Run Scarab now and thread send say AI is off.

The shell profile is `<html data-profile="phone|eink">`, stored at
`localStorage` key `wos.profile`. `?profile=` overrides it and is saved.
The old `?mode=eink` is a legacy alias for `data-profile="eink"`.
Print, desktop, and mobile are a separate attribute,
`data-layout="print|desktop|mobile"`. Links between views keep the
layout and not the profile. See `apps/horlogium/ui/README.md`.

## Hosting without WizardOS

Use `friendly-hosting/` on its own. Defaults there are `~/srv` (private)
and `~/www` (public). No Wall, no seeds.
