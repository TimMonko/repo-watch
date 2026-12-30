"""Collect the state of every repository in each GitHub org.

    python scripts/collect.py                      # every orgs/*.toml, into data/
    python scripts/collect.py orgs/napari.toml     # one org
    python scripts/collect.py --today 2027-01-12   # as if run on that date

Needs GITHUB_TOKEN, or a signed-in `gh`. Any failed request stops the run
before data/ is touched, so a half-filled page is never published.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import time
import tomllib
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from packaging.version import InvalidVersion, Version

ROOT = Path(__file__).resolve().parent.parent
# An org's settings, explained in orgs/schema.json.
DEFAULTS = {
    "org": "",
    "repos": [],
    "exclude": [],
    "pypi_names": {},
    "links": {},
}

REPO = """fragment Repo on Repository{name nameWithOwner url
issues(states:OPEN){totalCount} pullRequests(states:OPEN){totalCount}
merged:pullRequests(states:MERGED,first:20,
 orderBy:{field:UPDATED_AT,direction:DESC}){nodes{mergedAt}}
refs(refPrefix:"refs/tags/",first:50,
 orderBy:{field:TAG_COMMIT_DATE,direction:DESC}){nodes{name}}
pyproject:object(expression:"HEAD:pyproject.toml"){... on Blob{text}}
defaultBranchRef{name target{... on Commit{statusCheckRollup{state
 contexts(first:100){nodes{__typename
 ... on CheckRun{name conclusion detailsUrl}
 ... on StatusContext{context state targetUrl}}}}}}}}"""
ALL_REPOS = (
    """query($org:String!,$after:String){repositoryOwner(login:$org){repositories(
first:25,after:$after,privacy:PUBLIC,isArchived:false,isFork:false,
ownerAffiliations:OWNER){pageInfo{hasNextPage endCursor} nodes{...Repo}}}}"""
    + REPO
)
ONE_REPO = (
    "query($org:String!,$name:String!){repository(owner:$org,name:$name){...Repo}}"
    + REPO
)


# --- fetching ---------------------------------------------------------------


def token() -> str:
    if value := os.environ.get("GITHUB_TOKEN"):
        return value
    out = subprocess.run(
        ["gh", "auth", "token"], capture_output=True, text=True, check=True
    )
    return out.stdout.strip()


def request(url: str, *, auth: str = "", body: dict | None = None, raw: bool = False):
    """GET (or POST `body`); None on 404. Retries server errors and timeouts."""
    headers = {"User-Agent": "repo-watch"}
    if auth:
        headers["Authorization"] = f"Bearer {auth}"
    if raw:
        headers["Accept"] = "application/vnd.github.raw"
    data = json.dumps(body).encode() if body else None
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as response:
                text = response.read().decode()
                return text if raw else json.loads(text)
        except urllib.error.HTTPError as err:
            if err.code == 404:
                return None
            if err.code < 500 or attempt == 3:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 3:
                raise
        time.sleep(2**attempt)


class GitHub:
    def __init__(self) -> None:
        self.token = token()

    def rest(self, path: str, raw: bool = False):
        return request(f"https://api.github.com/{path}", auth=self.token, raw=raw)

    def graphql(self, query: str, **variables) -> dict:
        body = {"query": query, "variables": variables}
        reply = request("https://api.github.com/graphql", auth=self.token, body=body)
        if reply.get("errors"):
            raise RuntimeError(reply["errors"])
        return reply["data"]

    def repos(self, org: str, names: list[str]) -> list[dict]:
        """The named repositories, or every public one of `org`."""
        if names:
            nodes = []
            for name in names:
                owner, _, repo = name.rpartition("/")
                reply = self.graphql(ONE_REPO, org=owner or org, name=repo)
                nodes.append(reply["repository"])
            return nodes
        nodes, after = [], None
        while True:
            reply = self.graphql(ALL_REPOS, org=org, after=after)
            if not reply["repositoryOwner"]:
                raise RuntimeError(f"no GitHub org or account called {org}")
            page = reply["repositoryOwner"]["repositories"]
            nodes += page["nodes"]
            if not page["pageInfo"]["hasNextPage"]:
                return nodes
            after = page["pageInfo"]["endCursor"]


def pypi_info(name: str, repo_url: str | None) -> dict | None:
    """Newest stable release, if this PyPI project links to `repo_url` (if given)."""
    data = request(f"https://pypi.org/pypi/{name}/json")
    if not data:
        return None
    links = [
        data["info"].get("home_page"),
        *(data["info"]["project_urls"] or {}).values(),
    ]
    if repo_url:
        pattern = re.compile(re.escape(repo_url) + r"(\.git)?(?![\w.-])", re.I)
        if not any(pattern.match(link or "") for link in links):
            return None
    dates = {
        version: min(f["upload_time_iso_8601"] for f in files)
        for version, files in data["releases"].items()
        if files and not all(f["yanked"] for f in files)
    }
    version = newest(dates)
    if not version:
        return None
    return {
        "name": data["info"]["name"],
        "version": version,
        "date": dates[version][:10],
    }


# --- working things out -----------------------------------------------------


def parse(text: str) -> Version | None:
    try:
        return Version(text)
    except InvalidVersion:
        return None


def newest(versions) -> str | None:
    """The highest stable version among strings (tags such as v1.2 are fine)."""
    good = [v for v in versions if (p := parse(v)) and not p.is_prerelease]
    return max(good, key=Version, default=None)


def failing_checks(rollup: dict | None) -> list[dict]:
    if not rollup or rollup["state"] not in ("FAILURE", "ERROR"):
        return []
    bad = []
    for check in rollup["contexts"]["nodes"]:
        if check["__typename"] == "CheckRun":
            if check["conclusion"] in ("FAILURE", "TIMED_OUT", "STARTUP_FAILURE"):
                bad.append({"title": check["name"], "url": check["detailsUrl"]})
        elif check["state"] in ("FAILURE", "ERROR"):
            bad.append({"title": check["context"], "url": check["targetUrl"]})
    return bad


def ci_state(rollup: dict | None) -> str | None:
    """GitHub calls a run with only cancelled jobs a failure; say what it was."""
    if not rollup:
        return None
    state = rollup["state"].lower()
    if state in ("failure", "error") and not failing_checks(rollup):
        return "cancelled"
    return state


def settings(given: dict) -> dict:
    """`given` over the defaults; a setting that doesn't exist is an error."""
    config = {}
    for key, default in DEFAULTS.items():
        nested = isinstance(default, dict)
        config[key] = (
            default | given.get(key, {}) if nested else given.get(key, default)
        )
        if (
            default
            and nested
            and (unknown := given.get(key, {}).keys() - default.keys())
        ):
            raise ValueError(f"no such setting in [{key}]: {', '.join(unknown)}")
    if unknown := given.keys() - DEFAULTS.keys():
        raise ValueError(f"no such setting: {', '.join(unknown)}")
    if not config["org"]:
        raise ValueError("org is missing")
    return config


# --- putting it together ----------------------------------------------------


def collect_repo(gh: GitHub, node: dict, config: dict) -> dict:
    name = node["name"]
    ref = node["defaultBranchRef"] or {}
    branch = ref.get("name")
    project = tomllib.loads((node["pyproject"] or {}).get("text") or "")
    package = project.get("project", {}).get("name", name)
    tag = newest(n["name"] for n in node["refs"]["nodes"])

    if known := config["pypi_names"].get(name):
        pypi = pypi_info(known, None)
    else:
        pypi = pypi_info(package, node["url"])

    rollup = (ref.get("target") or {}).get("statusCheckRollup")
    merged = [m["mergedAt"][:10] for m in node["merged"]["nodes"]]
    return {
        "name": name,
        "url": node["url"],
        "branch": branch,
        "tag": tag,
        "pypi": pypi,
        "merged": max(merged, default=None),
        "issues": node["issues"]["totalCount"],
        "pulls": node["pullRequests"]["totalCount"],
        "ci": ci_state(rollup),
    }


def collect(gh: GitHub, path: Path, today: dt.date) -> dict:
    config = settings(tomllib.loads(path.read_text(encoding="utf-8")))
    org = config["org"]

    nodes = gh.repos(org, config["repos"])
    nodes = [node for node in nodes if node["name"] not in config["exclude"]]
    with ThreadPoolExecutor(8) as pool:
        repos = list(pool.map(lambda node: collect_repo(gh, node, config), nodes))

    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    fields = ["name", "url", "tag",
              "merged", "issues", "pulls", "ci"]  # fmt: skip
    return {
        "org": org,
        "generated": now,
        "today": today.isoformat(),
        "links": config["links"],
        "repos": [
            {key: repo[key] for key in fields}
            | {
                "pypi": repo["pypi"]
                and {key: repo["pypi"][key] for key in ("name", "version", "date")},
            }
            for repo in sorted(repos, key=lambda r: r["name"].lower())
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("configs", nargs="*", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / "data")
    parser.add_argument("--today", type=dt.date.fromisoformat)
    args = parser.parse_args()
    today = args.today or dt.datetime.now(dt.UTC).date()
    gh = GitHub()
    paths = args.configs or sorted((ROOT / "orgs").glob("*.toml"))
    with ThreadPoolExecutor() as pool:
        results = list(pool.map(lambda path: collect(gh, path, today), paths))
    args.out.mkdir(parents=True, exist_ok=True)
    for data in results:
        text = json.dumps(data, indent=1) + "\n"
        (args.out / f"{data['org']}.json").write_text(text, encoding="utf-8")
        print(f"{data['org']}: {len(data['repos'])} repos")


if __name__ == "__main__":
    main()
