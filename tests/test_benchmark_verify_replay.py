"""Replay and live verification use the same decision for fake replies."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fakes import FakeModel

from stratum_open.diff import parse_diff
from stratum_open.findings import Finding
from stratum_open.model import Reply
from stratum_open.policy import parse_policy
from stratum_open.review import verify_findings

BENCHMARK = Path(__file__).resolve().parent.parent / "benchmark"
sys.path.insert(0, str(BENCHMARK))

import verify_replay  # noqa: E402

DIFF = """diff --git a/sample.py b/sample.py
--- a/sample.py
+++ b/sample.py
@@ -1 +1,2 @@
 value = 1
+total = value + 1
"""

CASES = (
    ("bool-negative", '{"real": false}', False),
    ("punctuated-negative", '{"real": "No."}', False),
    ("legacy-list", '{"real": ["no"]}', False),
    ("yaml-negative", "{real: no, why: value is 1}", False),
    ("uncertain", '{"real": "No?"}', True),
    ("reversed", '{"real": "No. The finding is valid"}', True),
    ("malformed", "not JSON", True),
    ("timeout", Reply("", "fake", 0, error="timed out"), True),
    ("numeric-zero", '{"real": 0}', True),
)


@pytest.mark.parametrize("mode", ["strict", "lenient"])
def test_verify_replay_matches_the_live_retained_ids(tmp_path, monkeypatch, capsys, mode):
    manifest = tmp_path / "bugs.json"
    manifest.write_text(json.dumps([{"repo": "example/repo", "pr": 1}]), encoding="utf-8")
    monkeypatch.setattr(verify_replay.planted, "BUGS", manifest)
    monkeypatch.setattr(verify_replay.planted, "plant", lambda *_: None)
    monkeypatch.setattr(verify_replay, "_fetch", lambda *_: ("", DIFF))
    monkeypatch.setattr(sys, "argv", ["verify_replay.py", "--results", str(tmp_path), "--model", "fake", "--verify", mode])

    findings = [
        Finding(path="sample.py", line_start=2, line_end=2, title=case_id, detail="Synthetic check.")
        for case_id, _, _ in CASES
    ]
    calls = []
    retained, dropped = verify_findings(
        findings, parse_diff(DIFF), parse_policy(f"review:\n  verify: {mode}\n"),
        FakeModel(*(reply for _, reply, _ in CASES)), calls,
    )
    expected = [case_id for case_id, _, keep in CASES if keep]
    assert [finding.title for finding in retained] == expected
    assert dropped == len(CASES) - len(expected)
    assert [call["pass"] for call in calls] == ["verify"] * len(CASES)

    replay_retained = []
    # One row per invocation exposes each exact keep/drop decision through
    # the real CLI output, rather than only comparing aggregate counts.
    for case_id, reply, _ in CASES:
        (tmp_path / "findings.csv").write_text(
            "case,model,verdict,line,path,title,detail\n"
            f"example/repo#1,fake,right,2,sample.py,{case_id},Synthetic check.\n",
            encoding="utf-8",
        )
        model = FakeModel(reply)
        monkeypatch.setattr(verify_replay, "Model", lambda *_, model=model, **__: model)
        assert verify_replay.main() == 0
        out = capsys.readouterr().out
        assert len(model.prompts) == 1 and case_id in model.prompts[0][1]
        assert "right kept 1 of 1" in out or "right kept 0 of 1" in out
        if "right kept 1 of 1" in out:
            replay_retained.append(case_id)
    assert replay_retained == expected


def test_each_marked_finding_is_replayed_with_every_excerpt(tmp_path, monkeypatch, capsys):
    bug = {"repo": "example/repo", "pr": 1, "path": "sample.py", "line": 2, "find": "total = value + 1", "replace": "total = value - 1"}
    (tmp_path / "bugs-2.json").write_text(json.dumps([bug]), encoding="utf-8")
    monkeypatch.setattr(verify_replay.planted, "BUGS", tmp_path / "bugs.json")
    monkeypatch.setattr(verify_replay.planted, "_head_contents", lambda *_: {"sample.py": "value = 1\ntotal = value + 1\nlast = 3\n"})
    monkeypatch.setattr(verify_replay, "_fetch", lambda *_: ({"title": "Add a total", "body": None}, DIFF))
    row = {"id": 1, "repo": "example/repo", "pr": 1, "path": "sample.py", "line": 2, "title": "Wrong total", "detail": "It's one off."}
    findings = tmp_path / "findings.json"
    findings.write_text(json.dumps([{**row, "version": "planted", "verdict": "right"}, {**row, "id": 2, "version": "clean", "verdict": "wrong"},
                                    {**row, "id": 3, "version": "clean", "verdict": "wrong"}]), encoding="utf-8")
    yes, no = '{"real": "yes"}', '{"real": "no"}'
    model = FakeModel(yes, no, yes, no, yes, '{"real": "ye', no, Reply("", "gpt-oss:20b", 0, error="timed out"), name="gpt-oss:20b")
    monkeypatch.setattr(verify_replay, "Model", lambda *_, **__: model)
    for shard in ("1/2", "2/2"):
        monkeypatch.setattr(sys, "argv", ["verify_replay.py", "--findings", str(findings), "--model", "gpt-oss:20b", "--shard", shard, "--out", str(tmp_path / shard[0])])
        assert verify_replay.main() == 0
    rows = verify_replay.planted._read(tmp_path / "1" / "verify.csv")
    assert [(row["id"], row["excerpt"], row["kept"]) for row in rows] == [
        ("1", "today", "yes"), ("1", "again", "no"), ("1", "wider", "yes"), ("1", "reordered", "no"),
        ("3", "today", "yes"), ("3", "again", "unread"), ("3", "wider", "no"), ("3", "reordered", "unread")]
    assert [row["error"] for row in rows] == [""] * 7 + ["timed out"]
    assert ["last = 3" in row["prompt"] for row in rows] == [False, False, True, False] * 2
    assert ["total = value - 1" in row["prompt"] for row in rows] == [True] * 4 + [False] * 4
    assert rows[1]["answer"] == '{"real": "no"}' and rows[0]["prompt"] == rows[1]["prompt"]
    code, finding = rows[0]["prompt"].split("\n\n")
    assert finding.startswith("The finding, on line 2:") and rows[3]["prompt"] == f"{finding}\n\n{code}"
    assert "wider: right kept 1 of 1, wrong dropped 1 of 1" in capsys.readouterr().out
    assert [row["id"] for row in verify_replay.planted._read(tmp_path / "2" / "verify.csv")] == ["2"] * 4
