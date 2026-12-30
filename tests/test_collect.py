import json
from pathlib import Path

import collect as rw
import pytest

ROOT = Path(__file__).parent.parent


def test_newest_is_by_version_and_skips_prereleases_and_odd_tags():
    assert (
        rw.newest(["v0.9.0", "v0.12.0", "v1.0.0a1", "napari-v0.5/noarch"]) == "v0.12.0"
    )
    assert rw.newest(["latest"]) is None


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
    assert rw.settings({"org": "o", "repos": ["a"]})["repos"] == ["a"]
    for bad in ({}, {"org": "o", "typo": 1}):
        with pytest.raises(ValueError):
            rw.settings(bad)
