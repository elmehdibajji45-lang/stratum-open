import json
from difflib import unified_diff

import pytest
from fakes import FakeGitHub, FakeModel
from test_model import FakeSession

from stratum_open.diff import parse_diff, render, with_context
from stratum_open.engine import analyze
from stratum_open.model import Model
from stratum_open.policy import parse_policy
from stratum_open.profiles import apply
from stratum_open.review import VERIFY_CHARS, _excerpt, review
from stratum_open.runner import Context, review_pull

SOURCE = [f"line {n}" for n in range(1, 21)]
NEW = SOURCE[:5] + ["added A"] + SOURCE[5:10] + ["added B"] + SOURCE[10:]  # new lines 6 and 12
TEXT = "\n".join(NEW) + "\n"
DIFF = """diff --git a/x.py b/x.py
--- a/x.py
+++ b/x.py
@@ -5,2 +5,3 @@
 line 5
+added A
 line 6
@@ -10,2 +11,3 @@
 line 10
+added B
 line 11
"""


def numbers(hunk):
    return [(line.kind, line.old, line.new) for line in hunk.lines]


def test_the_newline_after_a_diff_is_not_a_line():
    [file] = parse_diff(DIFF)
    assert numbers(file.hunks[-1]) == [(" ", 10, 11), ("+", None, 12), (" ", 11, 13)]  # no phantom blank line 14


def test_lines_around_each_hunk_come_from_the_file_once_each():
    [file] = parse_diff(DIFF)
    first, second = with_context(file, TEXT, 3).hunks
    assert [new for _, _, new in numbers(first)] == [2, 3, 4, 5, 6, 7, 8, 9, 10]  # the gap up to the next hunk, once
    assert [new for _, _, new in numbers(second)] == [11, 12, 13, 14, 15, 16]
    assert numbers(second)[-1] == (" ", 14, 16)  # old-side numbers shift past the added lines
    assert numbers(first)[0] == (" ", 2, 2) and (first.old_start, first.new_start) == (2, 2)
    assert "     3    line 3" in render(with_context(file, TEXT, 3))
    assert with_context(file, "\n".join(SOURCE), 3) is file  # stale text: the diff's own lines don't match
    assert with_context(file, TEXT, 0) is file and with_context(file, None, 3) is file


def test_the_start_and_end_of_the_file_and_a_removal():
    [file] = parse_diff("diff --git a/y.py b/y.py\n--- a/y.py\n+++ b/y.py\n@@ -1,1 +1,2 @@\n+first\n a\n@@ -3,2 +4,1 @@\n c\n-d\n")
    hunks = with_context(file, "first\na\nb\nc\n", 5).hunks
    assert [new for _, _, new in numbers(hunks[0])] == [1, 2, 3]  # nothing before line 1; up to the next hunk
    assert numbers(hunks[1]) == numbers(file.hunks[1])  # removed lines only: left as they were
    whole = with_context(file, "first\na\nb\nc\ne\n", None).hunks
    assert [new for hunk in whole for _, _, new in numbers(hunk)] == [1, 2, 3, 4, None, 5]  # every line of the file, there too


def test_a_finding_on_a_context_line_is_about_the_whole_file():
    [file] = parse_diff(DIFF)
    model = FakeModel(json.dumps({"summary": "", "findings": [
        {"file": "x.py", "code": "line 3", "line": 3, "severity": "high", "title": "Wrong value", "detail": "Line 3 is wrong.", "fix": "Fix it."},
        {"file": "x.py", "code": "added A", "line": 6, "severity": "high", "title": "Bad addition", "detail": "A is wrong.", "fix": "Fix it."},
    ]}))
    policy = apply(parse_policy("review:\n  context_lines: 3\n"), "large")
    result = review(title="t", description="", files=[file], policy=policy, model=model, contents={"x.py": TEXT})
    assert "     3    line 3" in model.prompts[0][1]  # the model reads around the hunk
    assert {f.title: f.line_start for f in result.findings} == {"Wrong value": None, "Bad addition": 6}  # GitHub can't take line 3


RENAMED = DIFF.replace("--- a/x.py", "similarity index 90%\nrename from old.py\nrename to x.py\n--- a/old.py")


@pytest.mark.parametrize("diff", [DIFF, RENAMED])
@pytest.mark.parametrize("file_reviews", [0, 1])
@pytest.mark.parametrize("context_lines, text, filled", [(1, TEXT, True), (0, TEXT, False), (1, None, False), (1, "\n".join(SOURCE), False)])
def test_the_verifier_is_shown_the_file_around_the_change(diff, file_reviews, context_lines, text, filled):
    found = json.dumps({"summary": "", "findings": [
        {"file": "x.py", "code": "added A", "line": 6, "severity": "high", "title": "Bad addition", "detail": "A is wrong.", "fix": "Fix it."}]})
    model = FakeModel(found, *['{"findings": []}'] * file_reviews, '{"real": "yes"}')
    policy = parse_policy(f"review:\n  profile: small\n  context_lines: {context_lines}\n  verify: strict\n  file_reviews: {file_reviews}\n  lens_files: 0\n")
    result = analyze(title="t", description="", files=parse_diff(diff), policy=policy, model=model, contents={"x.py": text} if text else None)
    *read, (_, asked) = model.prompts
    assert "     6 +  added A" in asked and "    12 +  added B" in asked and "The finding, on line 6:" in asked
    assert ("     1    line 1\n" in asked, "    22    line 20\n" in asked) == (filled, filled)
    assert all("line 20" not in prompt for _, prompt in read)  # the review itself still gets context_lines
    assert [f.line_start for f in result.findings] == [6]


@pytest.mark.parametrize("style", ["interleaved", "split"])
def test_the_verifier_is_shown_whole_hunks_and_as_much_around_them_as_fits(style):
    source = [f"value_{n} = compute({n})" for n in range(1, 1001)]
    new = source[:399] + ["import os", "import re"] + source[400:]  # line 400 became two
    body = "".join(f" {line}\n" for line in source[340:399]) + f"-{source[399]}\n+import os\n+import re\n" + "".join(f" {line}\n" for line in source[400:403])
    [file] = parse_diff(f"diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -341,63 +341,64 @@ def f\n{body}")
    rows = _excerpt(file, 400, style, "\n".join(new)).split("\n")
    assert VERIFY_CHARS - 200 < len("\n".join(rows)) <= VERIFY_CHARS
    shown = [int(row[:6]) for row in rows if row[:6].strip()[:1].isdigit()]
    assert shown == list(range(shown[0], shown[-1] + 1)) and shown[0] < 341 and shown[-1] > 404  # the long hunk whole, and more on both sides
    assert {row for row in rows if row[7:8] in ("+", "-")} == {"   400 +  import os", "   401 +  import re", f"       -  {source[399]}"}

    long = new[:300] + ["x" * VERIFY_CHARS] + new[301:]
    assert "xxx" not in _excerpt(file, 400, style, "\n".join(long))  # it stops before a line that doesn't fit
    assert _excerpt(file, 400, style, "\n".join(source)) == _excerpt(file, 400, style) == render(file, style=style)  # stale text, no text


def test_the_verifier_is_shown_the_code_between_two_hunks_or_the_hunks_alone():
    old = [f"value_{n} = '{'x' * 80}'" for n in range(1, 101)]
    new = old[:29] + ["import os"] + old[29:56] + ["import re"] + old[56:]
    [file] = parse_diff("diff --git a/x.py b/x.py\n" + "\n".join(unified_diff(old, new, "a/x.py", "b/x.py", lineterm="")))
    shown = [int(row[:6]) for row in _excerpt(file, 30, "interleaved", "\n".join(new)).split("\n")[2:]]
    assert shown == list(range(shown[0], shown[-1] + 1)) and shown[0] < 27 and shown[-1] > 61  # both hunks whole, and more on both sides
    for text in ("\n".join(old), "\n".join(new[:40] + ["x" * VERIFY_CHARS] + new[41:])):  # stale, or a line between them that doesn't fit
        assert _excerpt(file, 30, "interleaved", text) == render(file)


def test_the_verifier_is_shown_a_note_for_each_hunk_that_only_removes():
    old = [f"line {n}" for n in range(1, 31)]
    [file] = parse_diff("diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -9,4 +9,2 @@\n line 9\n-line 10\n-line 11\n line 12\n@@ -19,3 +17,2 @@\n line 19\n-line 20\n line 21\n")
    shown = _excerpt(file, 9, "interleaved", "\n".join(old[:9] + old[11:19] + old[20:]))
    assert "(2 lines removed after line 9)" in shown and "(1 line removed after line 17)" in shown


def test_the_runner_fetches_the_text_when_the_profile_shows_context():
    # A .ts file: the checks alone would fetch a Python one, for Bandit.
    gh = FakeGitHub(diff=DIFF.replace("x.py", "x.ts"), files={("x.ts", "a" * 40): TEXT})
    model = FakeModel(json.dumps({"risk_score": 10, "change_summary": "Adds A and B.", "findings": []}),
                      json.dumps({"summary": "Adds two lines.", "matches_description": "yes", "findings": []}), "{}")
    policy = parse_policy("review:\n  profile: large\n  parallel_calls: 1\n  lens_files: 0\n")
    review_pull(Context(gh=gh, policy=policy, model=model, bot="stratum[bot]", log=lambda line: None), 7)
    assert "     3    line 3" in model.prompts[0][1] and "     3    line 3" in model.prompts[1][1]


def test_describe_asks_the_server_once():
    class Counting(FakeSession):
        calls = 0

        def post(self, url, **kwargs):
            Counting.calls += 1
            return super().post(url, **kwargs)

    session = Counting({("GET", "http://localhost:11434/api/version"): {"version": "1"},
                        ("POST", "http://localhost:11434/api/show"): {"details": {"parameter_size": "7B"}}})
    model = Model("http://localhost:11434/v1", "m", session=session)
    assert model.describe() == model.describe() and Counting.calls == 1


def test_lines_are_split_as_git_splits_them():
    text = "first\r\nadded\r\nvalue = 'a\u2028b'\r\nnext_line\r\n"  # U+2028 is inside line 3, not a line break
    [file] = parse_diff("diff --git a/z.py b/z.py\n--- a/z.py\n+++ b/z.py\n@@ -1,1 +1,2 @@\n first\n+added\n")
    [hunk] = with_context(file, text, 5).hunks
    assert [(line.new, line.text) for line in hunk.lines][-2:] == [(3, "value = 'a\u2028b'"), (4, "next_line")]


def test_the_code_around_never_crowds_out_the_change():
    from stratum_open.review_large import review_files

    huge = "x = '" + "y" * 60000 + "'"  # more than a whole chunk of the small profile
    text = huge + "\nadded = 1\nend = 2\n"
    [file] = parse_diff("diff --git a/w.ts b/w.ts\n--- a/w.ts\n+++ b/w.ts\n@@ -2,1 +2,2 @@\n+added = 1\n end = 2\n")
    policy = apply(parse_policy("review:\n  context_lines: 3\n  file_reviews: 1\n  lens_files: 0\n  parallel_calls: 1\n"), "large")
    model = FakeModel(json.dumps({"risk_score": 1, "change_summary": "Adds a line.", "findings": []}))
    review_files(title="t", description="", files=[file], policy=policy, model=model, contents={"w.ts": text})
    assert "added = 1" in model.prompts[0][1] and "yyyy" not in model.prompts[0][1]  # the plain diff, not the clipped context

    model = FakeModel(json.dumps({"summary": "", "findings": []}))
    review(title="t", description="", files=[file], policy=apply(parse_policy("review:\n  context_lines: 3\n"), "small"),
           model=model, contents={"w.ts": text})
    assert "added = 1" in model.prompts[0][1] and "yyyy" not in model.prompts[0][1]
