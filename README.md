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

## Grimoire inbox

`POST /api/inbox` keeps whatever arrives. It does not need a model (`WOS_AI=off` is fine).

* Text (`text/plain`, a JSON object `{"text": "..."}`, or a form field `text`) is stored as a human-authored grimoire note in the `inbox` chapter: `$WOS_DATA/grimoire/inbox/<id>.md`.
* Any other body — a raw file of any content type, or each part of a `multipart/form-data` upload — is stored as a blob in `$WOS_DATA/inbox/` plus a small note in that same chapter. The original filename, content type, size, sha256, id, and received time are kept.
* Empty bodies, odd encodings, and unknown types are kept. The only rejection is a body larger than `WOS_INBOX_MAX_BYTES` (default 50 MiB), which returns HTTP 413 and names that limit. The server will not read more than `WOS_MAX_BODY` (default 50 MiB) either.

`GET /api/inbox` lists items newest first. `limit` is optional. `GET /api/inbox/{id}` returns one item; a file downloads as the original bytes.

A client uses the host URL only (`ServerConfig.host_url`, or `WOS_URL`, or `http://127.0.0.1:$WOS_PORT`). It does not read the inbox files itself.

## Chapter tree

Paths are `chapter/subchapter/file.md` under `$WOS_DATA/grimoire/`. The inbox chapter is the `inbox/` folder in that tree. `{name}` on the router still captures one segment. `{path*}` captures the rest of a path (one or more segments) and is how `GET` and `PUT` address a file. Fixed routes are registered first, so existing routes such as `GET /api/grimoire/search` are unchanged.

* `GET /api/chapters` returns the whole tree. Folders and files have `name`, `path`, `version`, and `modified`. A file's `version` is the grimoire note version. A folder's `version` is null.
* `GET /api/chapters/<path>` reads one `.md` file and its version.
* `PUT /api/chapters/<path>` writes it. Send `base_version` and `author` (the actor). A stale `base_version` is HTTP 409. An agent editing a human-authored note is HTTP 403.
* `POST /api/chapters/folder` with `{"path": "lore/spells"}` creates folders.
* `POST /api/chapters/file` with `{"path": "lore/spells/fire.md", "body": "...", "author": "human"}` creates a file at version 1.
* `POST /api/chapters/move` with `{"from": "...", "to": "..."}` moves a file or a folder.

`..`, absolute paths, symlinks, and NUL are rejected. Only `.md` files can be created or read. This does not call a model (`WOS_AI=off` is fine). The client uses the host URL and does not open the grimoire directory.

## Hosting without WizardOS

Use `friendly-hosting/` on its own. Defaults there are `~/srv` (private)
and `~/www` (public). No Wall, no seeds.
