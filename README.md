# repo-watch

A daily page per GitHub org showing what needs maintaining or was forgotten:
unreleased commits, conda-forge versions behind PyPI, failing CI, people
waiting on a reply, and open bugs. Built with
[pixi](https://pixi.sh).

## Run it

You need pixi, and a signed-in `gh` (or `GITHUB_TOKEN`).

| Command | What it does |
|---|---|
| `pixi run collect` | Fetch fresh data into `data/` (about 20 s) |
| `pixi run format` | Fix and format the code |
| `pixi run lint`, `test` | The checks |

`pixi run python scripts/collect.py --today 2027-01-12` collects as if on
that date, to see what the weeks before a release look like.
