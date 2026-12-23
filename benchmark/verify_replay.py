"""Replay only `review.verify` on findings already marked right or wrong.

A full benchmark run takes hours on a CPU and its findings change from run to
run. This takes the marked findings of an earlier run (their `verdict`), shows
each to the model the way the verify step does, and counts how many right
findings it keeps and how many wrong ones it drops.

    python benchmark/verify_replay.py --results benchmark/results/2026-11-07-planted-actions-cpu \\
        --model qwen2.5-coder:14b@http://localhost:11434/v1 --verify lenient

With `--findings`, a JSON list of marked findings, each is asked about three
times: with the diff's hunks alone (`anchor`), with the code around them up to
VERIFY_CHARS (`filled`), and with `anchor`'s text again but the finding before
the code (`control`). The findings a review reported are those `anchor`'s prompt
kept, so any other prompt tends to drop more of them, better or not; `control`
shows how many more. The first run on these findings (branch bench/verify-wider)
called the two `today` and `reordered`; they're asked again because its answers
came from other machines. verify.csv in `--out` has a row per call, with its
prompt and answer; `kept` is `unread` when the finding stays only because the
call failed or its answer couldn't be read (cut off, say).

    python benchmark/verify_replay.py --findings benchmark/verify_findings.json --shard 1/6 \\
        --model gpt-oss:20b@http://localhost:11434/v1 --out results/verify-1
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import planted  # noqa: E402
from bench import _fetch, _write  # noqa: E402

from stratum_open.diff import parse_diff  # noqa: E402
from stratum_open.engine import effective_policy  # noqa: E402
from stratum_open.model import Model, Reply, parse_json  # noqa: E402
from stratum_open.review import VERIFY_PROMPTS, review  # noqa: E402

COLUMNS = ["id", "case", "version", "path", "line", "verdict", "excerpt", "kept", "error", "seconds", "prompt_tokens", "cached_tokens",
           "output_tokens", "read_seconds", "write_seconds", "prompt", "answer"]


class OneFinding:
    """Answers the review's own calls with a marked finding, so that `review()`
    puts it, and nothing else, to the real model as it does its own."""

    def __init__(self, model: Any, row: dict, reordered: bool = False):
        self.name = model.name
        self.model = model
        self.answer = json.dumps({"findings": [{"file": row["path"], **{key: row[key] for key in ("line", "title", "detail")}}]})
        self.reordered = reordered
        self.asked: list[tuple[str, Reply]] = []

    def complete(self, system: str, user: str, **options: Any) -> Reply:
        if system not in [prompt for prompt, _ in VERIFY_PROMPTS.values()]:
            return Reply(self.answer, self.name, 0)
        if self.reordered:
            code, finding = user.split("\n\nThe finding, on line ")
            user = f"The finding, on line {finding}\n\n{code}"
        reply = self.model.complete(system, user, **options)
        self.asked.append((user, reply))
        return reply


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--results", help="a run folder whose findings.csv files have verdicts")
    source.add_argument("--findings", help="a JSON list of marked findings, to compare the excerpts on")
    parser.add_argument("--model", required=True, help="name@endpoint; the model whose own findings are replayed")
    parser.add_argument("--verify", choices=sorted(VERIFY_PROMPTS), help="default: what the Action uses with this model")
    parser.add_argument("--shard", default="1/1", help="k/n: replay every n-th finding, starting at the k-th")
    parser.add_argument("--out", help="a folder for verify.csv, a row per call")
    args = parser.parse_args()
    name, _, endpoint = args.model.partition("@")
    model = Model(endpoint or "http://localhost:11434/v1", name, api_key=os.environ.get("STRATUM_MODEL_API_KEY"), context_tokens=8192)
    policy = effective_policy(planted.policy_for(8192, f"review:\n  verify: {args.verify}\n" if args.verify else None), model)[0]
    if policy.review.verify not in VERIFY_PROMPTS:
        parser.error(f"the Action doesn't verify {name}'s findings, so say how with --verify")
    bugs = {f"{b['repo']}#{b['pr']}": b for path in planted.BUGS.parent.glob("bugs*.json") for b in json.loads(path.read_text(encoding="utf-8"))}
    if args.findings:
        rows = [{**row, "case": f"{row['repo']}#{row['pr']}"} for row in json.loads(Path(args.findings).read_text(encoding="utf-8"))]
    else:
        rows = [row for path in sorted(Path(args.results).rglob("findings.csv")) for row in csv.DictReader(path.open(encoding="utf-8")) if row["model"] == name]
    k, n = (int(part) for part in args.shard.split("/"))
    excerpts = ("anchor", "filled", "control") if args.findings else ("today",)
    kept = {(excerpt, verdict): [] for excerpt in excerpts for verdict in ("right", "wrong")}
    calls = []
    for row in rows[k - 1::n]:
        bug = bugs.get(row["case"])
        if row["verdict"] not in ("right", "wrong") or not bug or bug.get("invalid") or not row["line"]:
            continue
        pull, text = _fetch(bug["repo"], int(bug["pr"]))
        files = parse_diff(text)
        clean = row.get("version") == "clean"
        line = planted.original(bug, files) if clean else planted.plant(bug, files)
        for excerpt in excerpts:
            contents = None
            if excerpt == "filled":
                contents = planted.with_line(planted._head_contents(bug["repo"], int(bug["pr"]), files), bug,
                                             None if bug["replace"] is None and not clean else line.text)
            one = OneFinding(model, row, excerpt == "control")
            result = review(title=pull["title"] if pull else "", description=pull["body"] if pull else "", files=files, policy=policy, model=one, contents=contents)
            if len(one.asked) != 1:  # a filter newer than the finding, say
                print(f"{row['case']} {row['path']}:{row['line']} {excerpt}: verified {len(one.asked)} times, not counted", flush=True)
                continue
            [(prompt, reply)] = one.asked
            kept[excerpt, row["verdict"]].append(bool(result.findings))
            data = parse_json(reply.text) if reply.ok else None
            answered = isinstance(data, dict) and "real" in data
            calls.append({**{key: row.get(key, "") for key in COLUMNS}, **{key: value for key, value in reply.as_dict().items() if key in COLUMNS},
                          "excerpt": excerpt, "kept": "no" if not result.findings else "yes" if answered else "unread", "prompt": prompt, "answer": reply.text})
        if args.out:
            Path(args.out).mkdir(parents=True, exist_ok=True)
            _write(Path(args.out) / "verify.csv", COLUMNS, calls)
    for excerpt in excerpts:
        right, wrong = kept[excerpt, "right"], kept[excerpt, "wrong"]
        print(f"{name} verify={policy.review.verify} {excerpt}: right kept {sum(right)} of {len(right)}, "
              f"wrong dropped {wrong.count(False)} of {len(wrong)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
