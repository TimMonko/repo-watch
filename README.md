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

## How it's put together

```
orgs/<org>.toml          one org's settings
orgs/schema.json         what each setting means; editors with a TOML extension
                         (Even Better TOML) show it on hover and complete it
scripts/collect.py       fetches everything and decides what to flag
data/<org>.json          what it wrote (git-ignored)
src/content.config.ts    the fields of that file; a mismatch stops the build
src/lib/watch.ts         the sections of a page, their order, and ages
src/pages/index.astro    home: every org's Summary, then News
src/pages/[org]/         an org's page, and its data.json
src/components/          Summary, News, Attention (one section), RepoTable
```

## Use it for your repositories

1. Copy this repository ("Use this template" on GitHub).
2. Replace the files in `orgs/` with one for each GitHub org or personal
   account. This is enough:

   ```toml
   #:schema ./schema.json
   org = "your-org"

   [waiting]
   maintainers = ["you"]
   ```

3. In Settings > Pages, set the source to GitHub Actions, then run the
   "GitHub Pages" workflow. No tokens or secrets are needed.

Release and conda-forge flags are for packages on PyPI; the rest works for any
repository.

## Good to know

Only public data is read, and any failed request stops the run, so the last
good site stays up. GitHub pauses scheduled workflows in a public repository
after 60 days without activity: if "Updated" is old, re-enable it in the
Actions tab.
