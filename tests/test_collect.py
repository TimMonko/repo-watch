import datetime as dt
import json
from pathlib import Path

import collect as rw
import pytest

ROOT = Path(__file__).parent.parent
TODAY = dt.date(2027, 1, 12)


def repo(**extra):
    base = dict(
        name="pkg", url="https://github.com/o/pkg", branch="main", tag="v1.0",
        pypi={"name": "pkg", "version": "1.0", "date": "2026-06-01"},
        conda="1.0", conda_behind=None, merged=None, issues=0,
        pulls=0, ci="success", flags=[],
    )  # fmt: skip
    return base | extra


def kinds(repo, **given):
    config = rw.settings({"org": "o", **given})
    return [f["kind"] for f in rw.flags(repo, config)]


def test_newest_is_by_version_and_skips_prereleases_and_odd_tags():
    assert (
        rw.newest(["v0.9.0", "v0.12.0", "v1.0.0a1", "napari-v0.5/noarch"]) == "v0.12.0"
    )
    assert rw.newest(["latest"]) is None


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


def test_settings_match_the_schema_and_reject_typos():
    schema = json.loads((ROOT / "orgs/schema.json").read_text(encoding="utf-8"))
    assert schema["properties"].keys() == rw.DEFAULTS.keys()
    for key, default in rw.DEFAULTS.items():
        if isinstance(default, dict) and default:
            assert schema["properties"][key]["properties"].keys() == default.keys()
    changed = rw.settings({"org": "o", "conda-forge": {"after_days": 5}})
    assert changed["conda-forge"] == {"flag": True, "after_days": 5}
    for bad in ({}, {"org": "o", "typo": 1}, {"org": "o", "conda-forge": {"typo": 1}}):
        with pytest.raises(ValueError):
            rw.settings(bad)
