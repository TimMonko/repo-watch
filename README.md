# repo-watch

A daily page per GitHub org showing what needs maintaining or was forgotten:
unreleased commits, conda-forge versions behind PyPI, failing CI, people
waiting on a reply, and open bugs. Built like
[napari-hub](https://github.com/TimMonko/napari-hub), with
[Astro](https://astro.build) and [pixi](https://pixi.sh).

## Run it

You need pixi, and a signed-in `gh` (or `GITHUB_TOKEN`).

| Command | What it does |
|---|---|
| `pixi run dev` | Live-reloading site on http://localhost:4321 |
| `pixi run collect` | Fetch fresh data into `data/` (about 20 s) |
| `pixi run preview` | Collect, build, then serve on http://localhost:8206 |
| `pixi run format` | Fix and format the code |
| `pixi run lint`, `check`, `test`, `build` | What CI runs |

`pixi run python scripts/collect.py --today 2027-01-12` collects as if on
that date, to see what the weeks before a release look like.

## Good to know

Only public data is read, and any failed request stops the run, so the last
good site stays up. GitHub pauses scheduled workflows in a public repository
after 60 days without activity: if "Updated" is old, re-enable it in the
Actions tab.
