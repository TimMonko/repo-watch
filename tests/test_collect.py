import datetime as dt
import json
import tomllib
from pathlib import Path

import collect as rw
import pytest

ROOT = Path(__file__).parent.parent
TODAY = dt.date(2027, 1, 12)


def event(date, login="someone", association="NONE", kind="User", **extra):
    author = {"login": login, "__typename": kind}
    return {
        "createdAt": date,
        "authorAssociation": association,
        "author": author,
    } | extra


def item(*comments, **extra):
    return event("2027-01-01T00:00:00Z", comments={"nodes": list(comments)}, **extra)


def repo(**extra):
    base = dict(
        name="pkg", url="https://github.com/o/pkg", branch="main", tag="v1.0",
        pypi={"name": "pkg", "version": "1.0", "date": "2026-06-01", "requires": []},
        conda="1.0", conda_behind=None, unreleased=[], compare_url="https://x", merged=None, issues=0,
        pulls=0, ci="success", failing=[], waiting=[], approved=[], bugs=0, bug_list=[],
        count_only=False, pins=[], status="Active", flags=[],
    )  # fmt: skip
    return base | extra


def commit(date):
    return {"date": date, "title": "fix", "url": "https://x"}


def kinds(repo, milestone=None, **given):
    config = rw.settings(
        {"org": "o", "releases": {"before_milestone_of": "napari"}, **given}
    )
    return [f["kind"] for f in rw.flags(repo, config, milestone, TODAY)]


def test_newest_is_by_version_and_skips_prereleases_and_odd_tags():
    assert (
        rw.newest(["v0.9.0", "v0.12.0", "v1.0.0a1", "napari-v0.5/noarch"]) == "v0.12.0"
    )
    assert rw.newest(["latest"]) is None


@pytest.mark.parametrize(
    ("dates", "days_left", "flagged"),
    [
        (["2027-01-11"], None, False),
        (["2026-12-13"], None, False),  # exactly 30 days
        (["2026-12-12"], None, True),
        (["2027-01-11"] * 9, None, False),
        (["2027-01-11"] * 10, None, True),
        (["2027-01-11"], 15, False),
        (["2027-01-11"], 14, True),
        ([], 3, False),
    ],
)
def test_release_flag(dates, days_left, flagged):
    milestone = None
    if days_left is not None:
        milestone = {"title": "0.11.0", "due": "2027-01-24", "days": days_left}
    found = kinds(repo(unreleased=[commit(d) for d in dates]), milestone)
    assert ("release" in found) is flagged


def test_milestone_does_not_flag_napari_itself():
    milestone = {"title": "0.11.0", "due": "2027-01-24", "days": 3}
    unreleased = [commit("2027-01-11")]
    assert kinds(repo(name="napari", unreleased=unreleased), milestone) == []


def test_not_on_pypi_never_needs_a_release():
    assert kinds(repo(pypi=None, conda=None, unreleased=[commit("2020-01-01")])) == []


def test_tag_that_never_reached_pypi():
    assert kinds(repo(tag="v1.1")) == ["release"]


def test_conda_flag_can_be_turned_off():
    behind = repo(conda="0.9", conda_behind="2026-06-01")
    assert kinds(behind) == ["conda"]
    assert kinds(behind, **{"conda-forge": {"flag": False}}) == []


def test_behind_since_is_the_first_release_missed():
    dates = {"1.0": "2026-01-01", "1.1rc1": "2026-01-15", "1.1": "2026-02-01"}
    dates["1.2"] = "2027-01-11"
    assert rw.behind_since("1.0", dates) == "2026-02-01"
    assert rw.behind_since("1.2", dates) is None
    assert rw.behind_since(None, dates) is None


def test_waiting_flag_starts_after_a_week():
    waiting = [{"date": "2027-01-05", "title": "#1", "url": ""}]
    assert kinds(repo(waiting=waiting)) == []
    waiting[0]["date"] = "2027-01-04"
    assert kinds(repo(waiting=waiting)) == ["waiting"]


def test_waiting_since():
    late = "2027-01-02T00:00:00Z"
    assert rw.waiting_since(item(), set()) == "2027-01-01"
    assert rw.waiting_since(item(event(late, "boss")), {"boss"}) is None
    assert rw.waiting_since(item(event(late, association="MEMBER")), set()) is None
    # a bot's comment is not a reply
    bot = event(late, "codecov", kind="Bot")
    assert rw.waiting_since(item(bot), set()) == "2027-01-01"
    assert rw.waiting_since(item(isDraft=True), set()) is None
    review = event(late, "boss", submittedAt=late)
    assert rw.waiting_since(item(reviews={"nodes": [review]}), {"boss"}) is None
    # a deleted account has no author
    assert rw.waiting_since(item() | {"author": None}, set()) == "2027-01-01"


def test_human_commits_drops_bots_and_sorts():
    def raw(date, login, kind="User"):
        return {
            "author": {"login": login, "type": kind},
            "commit": {
                "message": "a\n\nb",
                "author": {"name": login},
                "committer": {"date": date},
            },
            "html_url": "",
        }

    commits = [raw("2027-01-02", "a"), raw("2027-01-01", "b")]
    commits += [
        raw("2026-01-01", "dependabot[bot]", "Bot"),
        raw("2026-01-01", "napari-bot"),
    ]
    found = rw.human_commits(commits)
    assert [c["date"] for c in found] == ["2027-01-01", "2027-01-02"]
    assert found[0]["title"] == "a"


def test_cancelled_is_not_failing():
    def rollup(conclusion):
        check = {"__typename": "CheckRun", "name": "mac", "conclusion": conclusion,
                 "detailsUrl": ""}  # fmt: skip
        return {"state": "FAILURE", "contexts": {"nodes": [check]}}

    assert rw.failing_checks(rollup("CANCELLED")) == []
    assert rw.ci_state(rollup("CANCELLED")) == "cancelled"
    assert len(rw.failing_checks(rollup("FAILURE"))) == 1
    assert rw.ci_state(rollup("FAILURE")) == "failure"
    assert rw.ci_state(None) is None


def test_pins_on_main_and_in_the_release():
    meta = repo(name="meta", main_requires=["Dep_A>=1,<2"])
    meta["pypi"] = meta["pypi"] | {"name": "meta", "requires": ["dep-a<1.5", "numpy<1"]}
    dep = repo(name="dep-a", main_requires=[])
    dep["pypi"] = dep["pypi"] | {"name": "dep-a", "version": "1.6"}
    rw.add_pins([meta, dep], ["meta"])
    assert meta["pins"] == ["release 1.0 excludes dep-a<1.5 (newest: 1.6)"]
    dep["pypi"]["version"] = "2.0"
    rw.add_pins([meta, dep], ["meta"])
    assert meta["pins"][0] == "main excludes Dep_A<2,>=1 (newest: 2.0)"


def test_parse_statuses():
    text = (
        "| Repo | Description | Status |\n| --- | --- | --- |\n"
        "| [napari](https://github.com/napari/napari) | Main | **Active**  |\n"
        "| [napari.github.io](https://github.com/napari/napari.github.io) | Site | Backlog |\n"
    )
    found = rw.parse_statuses(text, "napari")
    assert found == {"napari": "Active", "napari.github.io": "Backlog"}


def test_next_milestone_skips_undated_and_long_past():
    def raw(title, due):
        return {"title": title, "due_on": due, "open_issues": 1, "html_url": ""}

    milestones = [raw("someday", None), raw("old", "2026-01-01T00:00:00Z"),
                  raw("b", "2027-03-01T00:00:00Z"), raw("a", "2027-01-24T00:00:00Z")]  # fmt: skip
    assert rw.next_milestone(milestones, TODAY)["title"] == "a"
    assert rw.next_milestone(milestones, TODAY)["days"] == 12


def test_settings_match_the_schema_and_reject_typos():
    schema = json.loads((ROOT / "orgs/schema.json").read_text(encoding="utf-8"))
    assert schema["properties"].keys() == rw.DEFAULTS.keys()
    for key, default in rw.DEFAULTS.items():
        if isinstance(default, dict) and default:
            assert schema["properties"][key]["properties"].keys() == default.keys()
    assert rw.settings({"org": "o", "releases": {"after_days": 5}})["releases"] == (
        rw.DEFAULTS["releases"] | {"after_days": 5}
    )
    for bad in ({}, {"org": "o", "typo": 1}, {"org": "o", "waiting": {"typo": 1}}):
        with pytest.raises(ValueError):
            rw.settings(bad)


@pytest.mark.parametrize("path", sorted(ROOT.glob("orgs/*.toml")), ids=lambda p: p.stem)
def test_every_org_file_is_valid(path):
    assert rw.settings(tomllib.loads(path.read_text(encoding="utf-8")))["org"]


def test_approved_since():
    def pull(*reviews, draft=False):
        opinions = [
            event("", login)
            | {"state": state, "submittedAt": f"2027-01-0{day}T00:00:00Z"}
            for login, state, day in reviews
        ]
        return item(isDraft=draft, opinions={"nodes": opinions})

    yes = ("boss", "APPROVED", 2)
    assert rw.approved_since(pull(yes), {"boss"}) == "2027-01-02"
    assert rw.approved_since(pull(yes, draft=True), {"boss"}) is None
    assert rw.approved_since(pull(yes), set()) is None  # not a maintainer
    no = ("jefe", "CHANGES_REQUESTED", 3)
    assert rw.approved_since(pull(yes, no), {"boss", "jefe"}) is None
    assert rw.approved_since(item(), {"boss"}) is None  # an issue


def test_order_is_status_then_activity():
    repos = [
        repo(name="b", status="Backlog", recent=50),
        repo(name="quiet", status="Active", recent=1),
        repo(name="unlisted", status="", recent=99),
        repo(name="busy", status="Active", recent=9),
        repo(name="stable", status="Maintenance", recent=3),
    ]
    names = [r["name"] for r in sorted(repos, key=rw.order)]
    assert names == ["busy", "quiet", "stable", "unlisted", "b"]


def test_first_seen():
    now = "2027-01-12T06:00:00+00:00"

    def flagged(*flags):
        found = [{"kind": k, "text": k, "url": "", "first_seen": s} for k, s in flags]
        return repo(flags=found)

    # no previous data: nothing is new
    first = flagged(("ci", None))
    assert rw.add_first_seen([first], None, now) == []
    # an old flag keeps its date, and one that appeared since is news
    second = flagged(("ci", None), ("conda", None))
    new = rw.add_first_seen([second], {"repos": [first]}, now)
    assert [item["title"] for item in new] == ["conda"]
    assert [f["first_seen"] for f in second["flags"]] == [None, now]
