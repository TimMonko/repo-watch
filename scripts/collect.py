"""Collect what needs maintaining, or was forgotten, in each GitHub org.

    python scripts/collect.py                      # every orgs/*.toml, into data/
    python scripts/collect.py orgs/napari.toml     # one org
    python scripts/collect.py --today 2027-01-12   # as if run on that date

Needs GITHUB_TOKEN, or a signed-in `gh`. Any failed request stops the run
before data/ is touched, so a half-filled page is never published. The fields
written here are described in src/content.config.ts.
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

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

ROOT = Path(__file__).resolve().parent.parent
# An org's settings, explained in orgs/schema.json.
DEFAULTS = {
    "org": "",
    "repos": [],
    "exclude": [],
    "status_from": "",
    "only_count": [],
    "releases": {
        "after_days": 30,
        "after_commits": 10,
        "before_milestone_of": "",
        "days_before": 14,
        "accepts_newest": [],
    },
    "conda-forge": {"flag": True, "after_days": 3},
    "waiting": {"after_days": 7, "maintainers": [], "maintainers_from": ""},
    "pypi_names": {},
    "links": {},
}
STATUS_ORDER = ["Active", "Early Development", "Maintenance", "", "Backlog"]
ACTIVE_DAYS = 90  # what counts as recent activity
NEW_DAYS = 14  # how far back the "new" list goes
# Bots that use an ordinary user account; GitHub marks the others itself.
BOTS = {"napari-bot", "napari-update-bot", "codecov", "conda-forge-admin",
        "pre-commit-ci", "dependabot", "github-actions"}  # fmt: skip
TEAM = {"OWNER", "MEMBER", "COLLABORATOR"}

REPO = """fragment Repo on Repository{name nameWithOwner url
issues(states:OPEN){totalCount} pullRequests(states:OPEN){totalCount}
bugs:issues(states:OPEN,labels:["bug"],first:50){totalCount nodes{number title url}}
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

COMMENTS = (
    "comments(last:10){nodes{createdAt authorAssociation author{login __typename}}}"
)
ITEM = f"number title url createdAt updatedAt authorAssociation author{{login __typename}} {COMMENTS}"
ISSUES = f"""query($org:String!,$repo:String!,$after:String,$since:DateTime){{
repository(owner:$org,name:$repo){{items:issues(states:OPEN,first:50,after:$after,
filterBy:{{since:$since}}){{pageInfo{{hasNextPage endCursor}} nodes{{{ITEM}}}}}}}}}"""
PULLS = f"""query($org:String!,$repo:String!,$after:String){{
repository(owner:$org,name:$repo){{items:pullRequests(states:OPEN,first:50,after:$after,
orderBy:{{field:UPDATED_AT,direction:DESC}}){{pageInfo{{hasNextPage endCursor}}
nodes{{isDraft mergeable {ITEM}
commits(last:1){{nodes{{commit{{statusCheckRollup{{state}}}}}}}}
opinions:latestOpinionatedReviews(first:20){{nodes{{state submittedAt
 authorAssociation author{{login __typename}}}}}}
reviews(last:10){{nodes{{submittedAt authorAssociation author{{login __typename}}}}}}}}}}}}}}"""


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

    def file(self, address: str) -> str:
        """The text of "owner/repo/path", or "" if there is no address."""
        if not address:
            return ""
        owner, repo, path = address.split("/", 2)
        text = self.rest(f"repos/{owner}/{repo}/contents/{path}", raw=True)
        if text is None:
            raise RuntimeError(f"{address} is not there")
        return text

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

    def merged_since(self, repos: list[str], day: dt.date) -> list[int]:
        """How many PRs by people each repository merged since `day`."""
        bots = "app/dependabot", "app/pre-commit-ci", "app/github-actions", "napari-bot"
        rest = " ".join(f"-author:{bot}" for bot in bots)
        counts: list[int] = []
        for start in range(0, len(repos), 20):
            searches = "".join(
                f'r{i}:search(type:ISSUE,query:"repo:{name} is:pr is:merged '
                f'merged:>={day} {rest}"){{issueCount}} '
                for i, name in enumerate(repos[start : start + 20])
            )
            reply = self.graphql(f"query{{{searches}}}")
            counts += [reply[f"r{i}"]["issueCount"] for i in range(len(reply))]
        return counts

    def open_items(self, repo: str, issues_since: str | None) -> list[dict]:
        """Every open PR, and the open issues updated after `issues_since`."""
        org, name = repo.split("/")

        def pages(query: str, **extra) -> list[dict]:
            found, after = [], None
            while True:
                reply = self.graphql(query, org=org, repo=name, after=after, **extra)
                page = reply["repository"]["items"]
                found += page["nodes"]
                if not page["pageInfo"]["hasNextPage"]:
                    return found
                after = page["pageInfo"]["endCursor"]

        with ThreadPoolExecutor(2) as pool:
            issues = pool.submit(pages, ISSUES, since=issues_since)
            return pages(PULLS) + issues.result()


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
        "uploaded": dates[version],
        "dates": {v: date[:10] for v, date in dates.items()},
        "requires": data["info"].get("requires_dist") or [],
    }


def conda_version(name: str) -> str | None:
    data = request(f"https://api.anaconda.org/package/conda-forge/{name.lower()}")
    if not data:
        return None
    return newest({f["version"] for f in data["files"] if "main" in f["labels"]})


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


def days(date: str, today: dt.date) -> int:
    return (today - dt.date.fromisoformat(date[:10])).days


def is_bot(login: str | None, kind: str | None = None) -> bool:
    login = login or ""
    return kind == "Bot" or login.endswith("[bot]") or login in BOTS


def human_commits(commits: list[dict]) -> list[dict]:
    found = []
    for item in commits:
        author = item.get("author") or {}
        login = author.get("login") or item["commit"]["author"]["name"]
        if not is_bot(login, author.get("type")):
            found.append(
                {
                    "date": item["commit"]["committer"]["date"][:10],
                    "title": item["commit"]["message"].split("\n")[0],
                    "url": item["html_url"],
                }
            )
    return sorted(found, key=lambda c: c["date"])


def by_bot(event: dict) -> bool:
    author = event["author"] or {"login": "ghost", "__typename": "User"}
    return is_bot(author["login"], author["__typename"])


def from_team(event: dict, maintainers: set[str]) -> bool:
    login = (event["author"] or {"login": "ghost"})["login"].lower()
    return event["authorAssociation"] in TEAM or login in maintainers


def approved_since(pull: dict, maintainers: set[str]) -> str | None:
    """Date of a maintainer's approval that nobody on the team objects to."""
    if pull.get("isDraft", True):  # issues have no isDraft
        return None
    team = [o for o in pull["opinions"]["nodes"] if from_team(o, maintainers)]
    if any(o["state"] == "CHANGES_REQUESTED" for o in team):
        return None
    dates = [o["submittedAt"][:10] for o in team if o["state"] == "APPROVED"]
    return min(dates, default=None)


def obstacles(pull: dict) -> str:
    """What stands between an approved PR and merging, to put after its title."""
    found = ["conflicts"] if pull["mergeable"] == "CONFLICTING" else []
    for node in pull["commits"]["nodes"]:
        rollup = node["commit"]["statusCheckRollup"]
        if rollup and rollup["state"] in ("FAILURE", "ERROR"):
            found.append("CI failing")
    return f" ({', '.join(found)})" if found else ""


def waiting_since(item: dict, maintainers: set[str]) -> str | None:
    """Date of the last word if someone outside the team had it, else None."""
    if item.get("isDraft"):
        return None
    events = [(item["createdAt"], item)]
    events += [(c["createdAt"], c) for c in item["comments"]["nodes"]]
    for review in item.get("reviews", {}).get("nodes", []):
        if review["submittedAt"]:
            events.append((review["submittedAt"], review))
    people = [
        (date, from_team(event, maintainers))
        for date, event in events
        if not by_bot(event)
    ]
    if not people:
        return None
    date, team = max(people)
    return None if team else date[:10]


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


def behind_since(conda: str | None, dates: dict[str, str]) -> str | None:
    """Date of the first stable PyPI release that conda-forge doesn't have."""
    if not conda:
        return None
    missed = [
        date
        for version, date in dates.items()
        if (v := parse(version)) and not v.is_prerelease and v > Version(conda)
    ]
    return min(missed, default=None)


def ci_state(rollup: dict | None) -> str | None:
    """GitHub calls a run with only cancelled jobs a failure; say what it was."""
    if not rollup:
        return None
    state = rollup["state"].lower()
    if state in ("failure", "error") and not failing_checks(rollup):
        return "cancelled"
    return state


def excluded_pins(requires: list[str], latest: dict[str, str]) -> list[str]:
    """Requirements that shut out the newest release of one of our packages."""
    bad = []
    for text in requires:
        requirement = Requirement(text)
        version = latest.get(canonicalize_name(requirement.name))
        if version and not requirement.specifier.contains(version):
            bad.append(f"{requirement.name}{requirement.specifier} (newest: {version})")
    return bad


def parse_statuses(text: str, org: str) -> dict[str, str]:
    row = re.compile(
        rf"^\|\s*\[[^\]]+\]\(https://github\.com/{org}/([\w.-]+)\).*\|([^|]+)\|\s*$",
        re.M,
    )
    return {name: status.strip(" *") for name, status in row.findall(text)}


def next_milestone(milestones: list[dict], today: dt.date) -> dict | None:
    """The first open milestone with a due date that isn't long past."""
    dated = [
        {"title": m["title"], "due": m["due_on"][:10], "open": m["open_issues"],
         "url": m["html_url"], "days": -days(m["due_on"], today)}
        for m in milestones if m["due_on"]
    ]  # fmt: skip
    current = [m for m in dated if m["days"] >= -30]
    return min(current, key=lambda m: m["due"], default=None)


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


def order(repo: dict) -> tuple:
    """Active repos first and Backlog last, then by recent activity."""
    status = repo["status"] if repo["status"] in STATUS_ORDER else ""
    return STATUS_ORDER.index(status), -repo["recent"], repo["name"].lower()


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'s' * (count != 1)}"


def flags(repo: dict, config: dict, milestone: dict | None, today: dt.date) -> list:
    """Reasons to look at `repo`: what, since when, and the links behind it."""
    found = []

    def add(kind: str, text: str, url: str, since: str | None = None, links=()) -> None:
        found.append(
            {"kind": kind, "text": text, "url": url, "since": since, "links": [*links]}
        )

    rules = config["releases"]
    pypi, commits = repo["pypi"], repo["unreleased"]
    if pypi and repo["tag"] and commits:
        since = commits[0]["date"]
        soon = milestone and milestone["days"] <= rules["days_before"]
        if (
            days(since, today) > rules["after_days"]
            or len(commits) >= rules["after_commits"]
            or (soon and repo["name"] != rules["before_milestone_of"])
        ):
            text = f"{plural(len(commits), 'unreleased commit')} since {repo['tag']}"
            add("release", text, repo["compare_url"], since, commits)
    if pypi and repo["tag"] and Version(pypi["version"]) < Version(repo["tag"]):
        text = f"Tag {repo['tag']} is not on PyPI, which has {pypi['version']}"
        add("release", text, f"https://pypi.org/project/{pypi['name']}/")
    for text in repo["pins"]:
        add("pins", text, repo["url"])
    if repo["conda_behind"] and config["conda-forge"]["flag"]:
        text = f"{repo['conda']} on conda-forge, {pypi['version']} on PyPI"
        feedstock = f"https://github.com/conda-forge/{pypi['name'].lower()}-feedstock"
        add("conda", text, f"{feedstock}/pulls", repo["conda_behind"])
    if repo["failing"]:
        text = f"{plural(len(repo['failing']), 'failing check')} on {repo['branch']}"
        url = f"{repo['url']}/commits/{repo['branch']}"
        add("ci", text, url, links=repo["failing"])
    if approved := repo["approved"]:
        text = f"{plural(len(approved), 'approved PR')} not merged"
        add("approved", text, f"{repo['url']}/pulls", approved[0]["date"], approved)
    limit = config["waiting"]["after_days"]
    late = [w for w in repo["waiting"] if days(w["date"], today) > limit]
    if late:
        text = f"{len(late)} waiting on a maintainer"
        if repo["count_only"]:
            text += f", of those active in the last {ACTIVE_DAYS} days"
        links = [] if repo["count_only"] else late
        add("waiting", text, f"{repo['url']}/issues", late[0]["date"], links)
    if repo["bugs"]:
        links = [] if repo["count_only"] else repo["bug_list"]
        url = f"{repo['url']}/issues?q=is%3Aopen+label%3Abug"
        add("bugs", plural(repo["bugs"], "open bug"), url, links=links)
    return found


# --- putting it together ----------------------------------------------------


def collect_repo(
    gh: GitHub, node: dict, config: dict, team: set[str], today: dt.date
) -> dict:
    name = node["name"]
    ref = node["defaultBranchRef"] or {}
    branch = ref.get("name")
    project = tomllib.loads((node["pyproject"] or {}).get("text") or "")
    package = project.get("project", {}).get("name", name)
    tag = newest(n["name"] for n in node["refs"]["nodes"])
    count_only = name in config["only_count"]
    since = None
    if count_only:
        start = today - dt.timedelta(days=ACTIVE_DAYS)
        since = f"{start.isoformat()}T00:00:00Z"

    if known := config["pypi_names"].get(name):
        pypi = pypi_info(known, None)
    else:
        pypi = pypi_info(package, node["url"])
    conda = conda_version(pypi["name"]) if pypi else None
    behind = behind_since(conda, pypi["dates"]) if pypi else None
    late = behind and days(behind, today) > config["conda-forge"]["after_days"]
    commits, compare_url = [], ""
    if tag and branch:
        compare_url = f"{node['url']}/compare/{tag}...{branch}"
        page = 1
        while True:
            reply = gh.rest(
                f"repos/{node['nameWithOwner']}/compare/{tag}...{branch}?per_page=100&page={page}"
            )
            commits += reply["commits"]
            if len(commits) >= reply["total_commits"] or not reply["commits"]:
                break
            page += 1

    waiting, approved, new = [], [], []
    start = (today - dt.timedelta(days=NEW_DAYS)).isoformat()
    for item in gh.open_items(node["nameWithOwner"], since):
        title = f"#{item['number']} {item['title']}"
        link = {"title": title, "url": item["url"]}
        if date := approved_since(item, team):
            approved.append({"date": date, **link, "title": title + obstacles(item)})
        elif (date := waiting_since(item, team)) and (
            not since or item["updatedAt"] > since
        ):
            waiting.append({"date": date, **link})
        if item["createdAt"] >= start and not by_bot(item):
            kind = "pull" if "isDraft" in item else "issue"
            new.append({"at": item["createdAt"], "kind": kind, "repo": name, **link})
    if pypi and pypi["uploaded"] >= start:
        url = f"https://pypi.org/project/{pypi['name']}/{pypi['version']}/"
        title = f"{pypi['name']} {pypi['version']}"
        at = pypi["uploaded"]
        new.append(
            {"at": at, "kind": "release", "repo": name, "title": title, "url": url}
        )

    rollup = (ref.get("target") or {}).get("statusCheckRollup")
    merged = [m["mergedAt"][:10] for m in node["merged"]["nodes"]]
    return {
        "name": name,
        "url": node["url"],
        "branch": branch,
        "tag": tag,
        "pypi": pypi,
        "conda": conda,
        "conda_behind": behind if late else None,
        "unreleased": human_commits(commits),
        "compare_url": compare_url,
        "merged": max(merged, default=None),
        "issues": node["issues"]["totalCount"],
        "pulls": node["pullRequests"]["totalCount"],
        "ci": ci_state(rollup),
        "failing": failing_checks(rollup),
        "waiting": sorted(waiting, key=lambda w: w["date"]),
        "approved": sorted(approved, key=lambda a: a["date"]),
        "new": new,
        "bugs": node["bugs"]["totalCount"],
        "bug_list": [
            {"title": f"#{b['number']} {b['title']}", "url": b["url"]}
            for b in node["bugs"]["nodes"]
        ],
        "count_only": count_only,
        "main_requires": project.get("project", {}).get("dependencies", []),
        "pins": [],
    }


def add_pins(repos: list[dict], names: list[str]) -> None:
    latest = {
        canonicalize_name(r["pypi"]["name"]): r["pypi"]["version"]
        for r in repos
        if r["pypi"]
    }
    for repo in repos:
        if repo["name"] in names and repo["pypi"]:
            main = excluded_pins(repo["main_requires"], latest)
            released = excluded_pins(repo["pypi"]["requires"], latest)
            repo["pins"] = [f"main excludes {text}" for text in main]
            repo["pins"] += [
                f"release {repo['pypi']['version']} excludes {text}"
                for text in released
                if text not in main
            ]


def add_first_seen(repos: list[dict], previous: dict | None, now: str) -> list[dict]:
    """Date each flag by when it first showed up; return the recent ones as news.

    Without the previous data, nothing can be called new.
    """
    before = {
        (repo["name"], flag["kind"]): flag["first_seen"]
        for repo in (previous or {"repos": []})["repos"]
        for flag in repo["flags"]
    }
    start = (dt.datetime.fromisoformat(now) - dt.timedelta(days=NEW_DAYS)).isoformat()
    new = []
    for repo in repos:
        for flag in repo["flags"]:
            seen = before.get((repo["name"], flag["kind"]), now if previous else None)
            flag["first_seen"] = seen
            if seen and seen >= start:
                item = {"at": seen, "kind": "flag", "repo": repo["name"]}
                new.append(item | {"title": flag["text"], "url": flag["url"]})
    return new


def collect(gh: GitHub, path: Path, today: dt.date, previous: str) -> dict:
    config = settings(tomllib.loads(path.read_text(encoding="utf-8")))
    org = config["org"]
    old = request(f"{previous.rstrip('/')}/{org}/data.json") if previous else None

    statuses = parse_statuses(gh.file(config["status_from"]), org)
    if config["status_from"] and not statuses:
        raise RuntimeError(f"no repo statuses found in {config['status_from']}")
    team = {name.lower() for name in config["waiting"]["maintainers"]}
    team_text = gh.file(config["waiting"]["maintainers_from"])
    team |= {m.lower() for m in re.findall(r"github\.com/([\w-]+)", team_text)}

    milestone = None
    if name := config["releases"]["before_milestone_of"]:
        found = gh.rest(f"repos/{org}/{name}/milestones?per_page=100")
        milestone = next_milestone(found, today)

    nodes = gh.repos(org, config["repos"])
    nodes = [node for node in nodes if node["name"] not in config["exclude"]]
    with ThreadPoolExecutor(8) as pool:
        start = today - dt.timedelta(days=ACTIVE_DAYS)
        names = [node["nameWithOwner"] for node in nodes]
        recent = pool.submit(gh.merged_since, names, start)
        repos = list(
            pool.map(lambda node: collect_repo(gh, node, config, team, today), nodes)
        )
    add_pins(repos, config["releases"]["accepts_newest"])
    for repo, count in zip(repos, recent.result(), strict=True):
        repo["recent"] = count
        repo["status"] = statuses.get(repo["name"], "")
        repo["flags"] = flags(repo, config, milestone, today)

    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    new = [item for repo in repos for item in repo["new"]]
    new += add_first_seen(repos, old, now)
    fields = ["name", "url", "status", "tag", "conda", "conda_behind", "compare_url",
              "merged", "recent", "issues", "pulls", "ci", "flags"]  # fmt: skip
    return {
        "org": org,
        "generated": now,
        "today": today.isoformat(),
        "links": config["links"],
        "milestone": milestone,
        "release_window": bool(
            milestone and milestone["days"] <= config["releases"]["days_before"]
        ),
        "new": sorted(new, key=lambda item: item["at"], reverse=True),
        "repos": [
            {key: repo[key] for key in fields}
            | {
                "pypi": repo["pypi"]
                and {key: repo["pypi"][key] for key in ("name", "version", "date")},
                "unreleased": len(repo["unreleased"]) if repo["tag"] else None,
            }
            for repo in sorted(repos, key=order)
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("configs", nargs="*", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / "data")
    parser.add_argument("--today", type=dt.date.fromisoformat)
    parser.add_argument(
        "--previous", default="", help="the published site, to tell which flags are new"
    )
    parser.add_argument("--if-missing", action="store_true", help="keep existing data")
    args = parser.parse_args()
    if args.if_missing and any(args.out.glob("*.json")):
        return
    today = args.today or dt.datetime.now(dt.UTC).date()
    gh = GitHub()
    paths = args.configs or sorted((ROOT / "orgs").glob("*.toml"))
    with ThreadPoolExecutor() as pool:
        results = list(
            pool.map(lambda path: collect(gh, path, today, args.previous), paths)
        )
    args.out.mkdir(parents=True, exist_ok=True)
    for data in results:
        text = json.dumps(data, indent=1) + "\n"
        (args.out / f"{data['org']}.json").write_text(text, encoding="utf-8")
        count = sum(len(r["flags"]) for r in data["repos"])
        print(f"{data['org']}: {len(data['repos'])} repos, {count} flags")


if __name__ == "__main__":
    main()
