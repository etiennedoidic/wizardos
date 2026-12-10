# dev/ (ui-dev branch)

`ui-dev` is a long-lived branch of `main`. It carries dev tools that `main` does not need. Rebase it on `main` weekly:

    git fetch origin
    git checkout ui-dev
    git rebase origin/main
    git push --force-with-lease origin ui-dev

Never merge `ui-dev` into `main`. Feature work branches from `main`, not from here.

## demo.sh

    dev/demo.sh                # port 8733
    PORT=9000 dev/demo.sh      # another port
    WOS_DATA=/some/dir dev/demo.sh

- Needs `python3` 3.12 or newer. Nothing else is installed.
- If `core/server.py` exists, it runs that (it reads `WOS_PORT` and `WOS_DATA`), so `/api/` works.
- Otherwise it serves the repo as plain files on 127.0.0.1 with `python3 -m http.server`.
- It listens on 127.0.0.1 only. Data defaults to `$TMPDIR/wos-demo-data`, outside the repo.
- Open `/shell/` for the launcher and `/apps/pensieve/ui/intake.html` for the intake form.

Switch look with `<html data-profile="phone">` or `"eink"` (see shell/CSS.md).
