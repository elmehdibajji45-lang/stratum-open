"""The engine: one call from a diff to ranked findings, a score and a check
conclusion. The Action, the App and the CLI call it through `runner`; Stratum
calls it directly, passing its own settings and hooks.

`analyze()` does, in order:
1. the profile: the policy's defaults filled in for the model, and the
   settings its family needs (`profiles`);
2. the checks, then the model's review of the files in scope: in `large`,
   the per-file and lens passes first (`review_large`), then the chunked
   review every profile gets;
3. placing findings on the diff's lines, and fingerprinting;
4. carrying over the last review's findings whose code is still there;
5. dropping excluded findings and de-duplicating the rest (`settle`), then
   the caller's `weigh`, ranking, the score and the conclusion;
6. in `large`, the walkthrough and summary, written from the findings kept.

Everything an embedder needs to change is an argument; nothing here reads
the environment or calls GitHub.
"""

from __future__ import annotations

import traceback
from dataclasses import dataclass, field, replace
from functools import cache
from os.path import commonprefix
from typing import Any, Callable, Collection, Sequence

from stratum_open import __version__
from stratum_open.diff import FileDiff, sendable
from stratum_open.findings import Finding, anchor_to_diff, assign_fingerprints, dedupe, fingerprint, rank, risk_score, severity_rank
from stratum_open.model import is_model_failure
from stratum_open.policy import Policy
from stratum_open.review import VERIFY_PROMPTS, ReviewResult, _find, _norm, failed_call, review, shown, verify_findings, widened
from stratum_open.review_large import MAX_FILE_TOKENS, LargeReview, review_files, synthesize

MAX_SNIPPET = 300  # characters of the code a finding is on that are saved with it
COVERED = "Covered by another finding on the same lines."  # why a finding left out for another is no longer reported
# The checks' rules about a file's path alone: when one no longer finds anything, that holds whether or not the file could be read.
PATH_RULES = ("paths/always-human", "agents/instructions", "heuristic/auth-path", "heuristic/migration", "heuristic/workflow-changed")


@dataclass
class EngineResult:
    findings: list[Finding]
    gone: dict[str, str]  # fingerprint -> why a finding from the last review is no longer reported, or why one found now isn't
    excluded: list[Finding]  # findings dropped by exclude_fingerprints / exclude_rules, or from `previous` as the policy no longer shows them
    review: ReviewResult | None  # the model's part; None when it didn't run
    policy: Policy  # the policy as applied, profile defaults included
    profile: str
    profile_why: str
    score: int
    conclusion: str  # success | neutral | failure, for the check run
    complete: bool  # every model call was read in full, and every changed file that should be (`checks.unreadable`) had a diff to read
    engine_version: str = __version__
    large: LargeReview | None = None  # the per-file passes and walkthrough, when the profile ran them
    unread: set[str] = field(default_factory=set)  # paths whose model call failed or was cut off: read them again next time
    model_settings: dict[str, Any] = field(default_factory=dict)  # dotted keys filled in for the model's family, e.g. gpt-oss's review.reasoning
    check_notes: list[str] = field(default_factory=list)  # coverage lines: the checks that couldn't run or finish (go vet, Clippy), and why
    found: list[Finding] = field(default_factory=list)  # every finding, before `settle` left out any for another, or as ignored or muted
    unanswered: list[str] = field(default_factory=list)  # dependencies no registry, or OSV, answered about; what `previous` says of them stays

    @property
    def answered(self) -> bool:
        """Whether the model reviewed anything. A server can refuse the chunked
        review's long prompts, or time out on them, and answer the per-file ones."""
        return bool(self.review and self.review.ran or self.large and self.large.reviewed)


def analyze(
    *,
    title: str,
    description: str,
    files: list[FileDiff],
    policy: Policy,
    model: Any | None,
    contents: dict[str, str] | None = None,
    lookup: Any | None = None,
    only_paths: set[str] | None = None,
    first: set[str] | frozenset[str] = frozenset(),
    previous: list[dict[str, Any]] | None = None,
    notes: Sequence[str] = (),
    hotspots: set[str] | frozenset[str] = frozenset(),
    guidance: str = "",
    file_notes: dict[str, str] | None = None,
    extra_findings: Sequence[Finding] = (),
    exclude_fingerprints: set[str] | frozenset[str] = frozenset(),
    exclude_rules: set[str] | frozenset[str] = frozenset(),
    weigh: Callable[[list[Finding]], tuple[list[Finding], int]] | None = None,
    score: Callable[[list[Finding], int], int] | None = None,
    conclusion: Callable[[list[Finding], int, bool], str] | None = None,
    log: Callable[[str, str], None] | None = None,
    worktree: Any | None = None,
) -> EngineResult:
    """Review a diff.

    - `model`: anything with `.name` and `.complete(system, user, *,
      max_tokens, json_mode) -> Reply`; `.describe()` too for `profile: auto`;
      `.failure_types`, optionally, for the exception types that mean the model
      or the network failed rather than Stratum. None runs the checks only.
    - `contents`: a path's full new text, where the caller has it: the checks
      read past the diff with it, and `review.context_lines` shows the code
      around each hunk from it.
    - `only_paths`: on an incremental review, the files changed since the last
      one; an empty set means nothing new for the model to read. `first`: the
      paths the chunked review packs before the rest (files read again).
    - `previous`: the last review's findings (as saved by `state_finding`, with
      their `snippet`); the model's whose code is still there are carried over,
      and so are the checks' about a dependency that can't be looked up now, and
      all those on a file with no diff to read.
    - `notes`, `guidance`: context for the prompt (history notes; the team's
      own docs and examples). `file_notes`: notes for one file's own call in
      the per-file passes, by path.
    - `extra_findings`: the caller's own findings, merged before de-duplication.
    - `worktree`: a `stratum_open.checks.Worktree`, the PR's head checked out
      on disk, for the checks that build the code (`checks.go_vet`,
      `checks.clippy`). Building runs the PR's code: pass one only where that's
      safe, or with `refused` saying why not.
    - `weigh(findings) -> (findings, risk_bonus)`, `score(findings, risk_bonus)`,
      `conclusion(findings, score, complete)`: replace the defaults.
    """
    from stratum_open.checks import run_checks, unreadable

    policy, profile, profile_why, model_settings = _effective_policy(policy, model)
    registry = lookup if policy.dependencies.registry_lookup else None
    check_notes: list[str] = []
    unanswered: list[str] = []
    checks = run_checks(files, policy, lookup=registry, contents=contents, pr_text=f"{title}\n{description or ''}",
                        worktree=worktree, notes=check_notes, previous=previous or [], unanswered=unanswered)

    result: ReviewResult | None = None
    large: LargeReview | None = None
    if model is not None and (only_paths is None or only_paths):
        try:
            if policy.review.file_reviews > 0:
                large = review_files(
                    title=title, description=description, files=files, policy=policy, model=model, only_paths=only_paths,
                    notes=notes, hotspots=hotspots, guidance=guidance, file_notes=file_notes, contents=contents, log=log,
                )
            result = review(
                title=title, description=description, files=files, policy=policy, model=model, only_paths=only_paths,
                context=list(notes), hotspots=set(hotspots), first=first, guidance=guidance, contents=contents, log=log,
                previous=still_there(previous or [], files) if only_paths is not None else None,
            )
        except Exception as exc:  # the model step is the one part of a review that may never stop the rest
            # Reported like any other failed call, so the review still says what happened; the traceback
            # rides along for the caller's log and never reaches a comment. Each model call already turns
            # a model that raises into a failed call (`review.call_model`), so what lands here is most
            # likely a bug of ours, and is named as one rather than as an outage.
            if is_model_failure(exc, model):
                error = f"the model step failed ({type(exc).__name__})"
            else:
                error = f"Stratum hit a bug during the model step ({type(exc).__name__})"
            result = ReviewResult(failed_calls=1, calls=[failed_call(model, error, traceback.format_exc())],
                                  unread={f.path for f in files  # no telling what was read, of what would have been sent
                                          if (only_paths is None or f.path in only_paths) and sendable(f, policy.ignored)})

    # The chunked review verifies its own findings; the per-file passes' go through the same check here.
    if large is not None and large.findings and policy.review.verify in VERIFY_PROMPTS:
        wide = [widened(f, contents, policy, MAX_FILE_TOKENS) for f in files]
        large.findings, dropped = verify_findings(large.findings, wide, policy, model, large.calls, log)
        large.dropped += dropped

    found = anchor_to_diff(checks + list(extra_findings) + (large.findings if large else []) + (result.findings if result else []), files)
    assign_fingerprints(found, files, contents)

    # The paths whose model call failed or was cut off: the caller reads them
    # again next time, and their file-level findings can't be called fixed. A
    # per-file call that failed on a file the chunked review read in full
    # doesn't count: that file was read.
    chunked = set(result.packed.reviewed) - result.unread if result and result.packed and result.ran else set()
    unread = (result.unread if result else set()) | ((large.unread if large else set()) - chunked)
    # A model finding stays until the code it's on changes; the model not
    # repeating it on the next push doesn't make it fixed.
    reviewed_now = set(result.packed.reviewed + result.packed.clipped) if result and result.packed and result.ran else set()
    reviewed_now |= set(large.reviewed) if large else set()
    reviewed_now -= unread
    carried, gone = carry(previous or [], files, {f.fingerprint for f in found if f.rule not in exclude_rules}, reviewed_now)
    below = [f for f in carried if f.source == "model" and not shown(f, policy)]  # the policy's bar may have risen since
    for finding in below:
        carried.remove(finding)
        if severity_rank(finding.severity) < severity_rank(policy.review.min_severity):
            gone[finding.fingerprint] = f"Hidden: this project shows the model's findings from {policy.review.min_severity} severity up."
        else:  # `review.quiet` was turned on since
            gone[finding.fingerprint] = "Hidden: this project's reviews leave out comments like this one, which don't name a defect."
    found += carried
    kept, excluded = settle(found, exclude_fingerprints, exclude_rules, reported(previous or []))
    settled = {f.fingerprint for f in kept + excluded}
    for finding in found:
        if finding.fingerprint not in settled:
            gone.setdefault(finding.fingerprint, COVERED)

    bonus = 0
    if weigh is not None:
        kept, bonus = weigh(kept)
    kept = rank(kept)

    if large is not None and policy.review.walkthrough:
        synthesize(large, kept, title=title, description=description, policy=policy, model=model, log=log)

    # No new code to read is a complete review.
    complete = ((result.complete if result is not None else True) and (large.complete if large is not None else True)
                and not any(unreadable(f, policy) for f in files))
    total = score(kept, bonus) if score is not None else max(0, min(100, risk_score(kept) + bonus))
    verdict = conclusion(kept, total, complete) if conclusion is not None else default_conclusion(kept, complete, policy, total)
    return EngineResult(kept, gone, excluded + below, result, policy, profile, profile_why, total, verdict, complete, large=large,
                        unread=unread, model_settings=model_settings, check_notes=check_notes, found=found, unanswered=unanswered)


def reported(previous: list[dict[str, Any]]) -> set[str]:
    """The fingerprints of the saved findings that have been on the PR, those another covers now included."""
    return {data.get("fingerprint", "") for data in previous if data.get("reported", True)}


def settle(findings: list[Finding], fingerprints: Collection[str], rules: Collection[str],
           standing: Collection[str] = ()) -> tuple[list[Finding], list[Finding]]:
    """The findings to report, one for each problem (`dedupe`), and those left
    out: the ignored `fingerprints`, and the ignored or muted `rules`. A
    rule's go first, or one would take the place of another rule's finding on
    its lines and then be left out too. An ignored finding does take the place
    of what the model says of its own lines, so it doesn't come back in other
    words, but never that of a finding that goes past them, of one reported
    before (`standing`, by fingerprint) or of a check's: ignoring "it isn't on
    PyPI" doesn't approve the dependency."""
    # Bandit's copy of a finding of Stratum's own goes with it, or a mute of `code/shell` would only rename it `bandit/B602`.
    own = {f.fingerprint for f in dedupe([f for f in findings if f.source == "check"])}
    ruled_out = [f for f in findings if f.rule in rules]
    findings = [f for f in findings if f.rule not in rules and (f.fingerprint in own or not f.rule.startswith("bandit/"))]
    kept = dedupe(findings)
    ignored = [f for f in kept if f.fingerprint in fingerprints]
    if ignored:
        back = [f for f in findings if f.source == "check" or f.fingerprint in standing or f.anchored and not any(
            i.anchored and (i.path, i.category) == (f.path, f.category) and i.line_start <= f.line_start and f.line_end <= i.line_end for i in ignored)]
        kept = dedupe([f for f in kept + back if f.fingerprint not in fingerprints])
    shown = {f.fingerprint for f in kept}
    return kept, list({f.fingerprint: f for f in ruled_out + ignored if f.fingerprint not in shown}.values())


def effective_policy(policy: Policy, model: Any | None) -> tuple[Policy, str, str]:
    """The policy with its profile's defaults filled in for this model, the
    profile, and a line saying why. The model's context window follows."""
    return _effective_policy(policy, model)[:3]


def _effective_policy(policy: Policy, model: Any | None) -> tuple[Policy, str, str, dict[str, Any]]:
    """`effective_policy`, and the settings filled in for the model's family
    (`profiles.MODEL_SETTINGS`)."""
    from stratum_open.profiles import ModelInfo, apply, choose, for_model

    # A model that can't describe itself is treated as small and local, the
    # cheaper guess; embedders set review.profile to say otherwise.
    describe = getattr(model, "describe", None)
    try:
        info = describe() if callable(describe) else ModelInfo()
    except Exception:  # a model that can't be asked is still a model that can be called; guess, as the docstring says
        info = ModelInfo()
    profile = choose(policy, info)
    policy = apply(policy, profile, info)
    applied: dict[str, Any] = {}
    if model is not None:
        policy, applied = for_model(policy, str(getattr(model, "name", "") or ""))
        model.context_tokens = policy.review.context_tokens
        if hasattr(model, "reasoning"):
            model.reasoning = policy.review.reasoning
    if policy.review.profile != "auto":
        why = "set in the policy"
    elif info.billions is not None:
        why = f"{info.billions:g}B parameters"
    elif info.context is not None:
        why = f"a {info.context:,}-token context window"
    else:
        why = "runs locally" if info.local else "a hosted model of unknown size"
    return policy, profile, why, applied


def default_conclusion(findings: list[Finding], complete: bool, policy: Policy | None = None, score: int | None = None) -> str:
    """With `review.conclusion: severity` (the default): failure for a
    critical finding, neutral for a high one or an incomplete review, success
    otherwise. With `score`: failure at or above `review.fail_at`, neutral at
    or above `review.warn_at` or when incomplete. Make the check required in
    branch protection to block merging on `failure`."""
    if policy is not None and policy.review.conclusion == "score":
        score = risk_score(findings) if score is None else score
        if score >= policy.review.fail_at:
            return "failure"
        return "neutral" if score >= policy.review.warn_at or not complete else "success"
    if any(f.severity == "critical" for f in findings):
        return "failure"
    if any(f.severity == "high" for f in findings) or not complete:
        return "neutral"
    return "success"


def still_there(prior: list[dict], files: list[FileDiff]) -> list[dict]:
    """The prior model findings `carry` will keep whatever the model says:
    anchored ones whose code is still on the new side of the diff. Only these
    may be named to the model as "already found". One whose code was edited,
    or one about a whole file, is dropped when its file is reviewed again, so
    the model must be free to report it again."""
    kept = {f.fingerprint for f in carry(prior, files, set(), {f.path for f in files})[0]}
    return [data for data in prior if data.get("fingerprint") in kept]


def carry(prior: list[dict], files: list[FileDiff], current: set[str], reviewed_now: set[str]) -> tuple[list[Finding], dict[str, str]]:
    """Prior model findings whose code is still there (re-anchored to where it
    is now), and the fingerprints of those whose code changed. All those on a
    file with no diff to read stay as they were, and so do the checks', but
    for those about its path alone: even if it moved to where they read all of
    its text, some read only the diff."""
    by_path = {f.old_path: f for f in files if f.no_diff and f.old_path} | {f.path: f for f in files}
    carried, gone = [], {}
    for data in prior:
        file = by_path.get(data.get("path", ""))
        if not data.get("fingerprint") or not (
                data.get("source") == "model" or file is not None and file.no_diff and data.get("rule") not in PATH_RULES):
            continue
        fp = data["fingerprint"]
        if fp in current:
            continue
        if file is None:
            gone[fp] = "Resolved: this file is no longer changed by the PR."
            continue
        try:
            finding = Finding.from_dict(data)
        except (TypeError, ValueError):  # state written by an older release, or damaged
            continue
        snippet = data.get("snippet") if isinstance(data.get("snippet"), str) else ""
        if file.no_diff:
            finding.path = file.path
        elif finding.line_start is not None and snippet.strip():
            located = _where_now(finding, snippet, file)
            if located is None:
                gone[fp] = "Resolved: the code this was about has changed."
                continue
            finding.line_start, finding.line_end = located
        elif finding.line_start is not None and file.path not in reviewed_now:
            # A finding the model put on a blank line was saved with no code to
            # look for, which doesn't say the code changed. It stays where it
            # was while that line is still blank and can take a comment.
            if (not file.can_comment(finding.line_start, finding.line_end)
                    or file.snippet(finding.line_start, finding.line_end).strip()):
                gone[fp] = "Resolved: the code this was about has changed."
                continue
        elif file.path in reviewed_now:
            gone[fp] = "Resolved: the model no longer finds this after the latest changes."
            continue
        elif not sendable(file):  # no model is ever sent it to say so
            gone[fp] = "Resolved: the PR deletes this file, or no longer changes its content."
            continue
        carried.append(finding)
    return carried, gone


def follow(prior: list[dict], files: list[FileDiff], changed: set[str] | None, ignored: Callable[[str], bool],
           read: Callable[[str], list[str]]) -> dict[str, str]:
    """Moves the prior findings of a file that left the diff to the file it is
    now: the one git says it was renamed to, or a new one that has the code and
    much of the old file (of those `changed` since the last review, when that's
    known), the one with the most similar path if several do. Never one with
    nothing to read, nor a finding of the model's to an `ignored` one, which
    only the checks read. `read` gives what may be a file's text as of
    `prior`, or nothing when that can't be read. Changes `prior` in place. A
    path is part of a fingerprint, so this returns the new ones by the old
    ones."""
    here = {f.path for f in files if f.status != "deleted"} | {f.old_path for f in files if f.no_diff}  # `carry` moves those itself
    left = [data for data in prior if data.get("path") and data["path"] not in here]
    if not left:
        return {}
    candidates = [f for f in files if (f.status == "added" or f.old_path) and sendable(f)]
    renamed = {f.old_path: f for f in candidates if f.old_path}
    # With each file's text, to pass over at once those without the first line of the code: a PR can move thousands.
    new = [(f, "\n".join(map(_norm, f.new_side().values()))) for f in candidates if changed is None or f.path in changed]
    read = cache(read)

    @cache
    def alike(old: str, text: str) -> bool:
        """Whether more than half the lines of one are in the other: it moved, was split or was merged. A line like `return None` is in many files."""
        b, *before = ({line for line in map(_norm, side.split("\n")) if line} for side in (text, *read(old)))
        return not before or any(2 * len(a & b) > min(len(a), len(b)) for a in before)

    saved, moved = {data.get("fingerprint") for data in prior}, {}
    for data in left:
        old = data["path"]
        try:
            finding = Finding.from_dict(data)
        except (TypeError, ValueError):  # as in `carry`
            continue
        snippet = data.get("snippet") if isinstance(data.get("snippet"), str) else ""
        start = _norm(snippet.strip().split("\n")[0])
        skip = ignored if finding.source == "model" else lambda path: False
        renamed_to = renamed[old] if old in renamed and not skip(renamed[old].path) else None
        options = [renamed_to] if renamed_to else sorted(
            (f for f, text in new if start and start in text and not skip(f.path) and alike(old, text)),
            key=lambda f: -len(commonprefix([f.path, old])) - len(commonprefix([f.path[::-1], old[::-1]])))
        file, lines = next(((f, at) for f in options if (at := _where_now(finding, snippet, f))), (renamed_to, None))
        if file is None:
            continue
        finding.path = file.path
        if lines:
            finding.line_start, finding.line_end = lines
        if lines or finding.line_start is None:  # else its code has changed too, and `carry` closes it
            fp = fingerprint(finding, {file.path: file})
            if fp in saved:  # that file has the same finding: this one goes with its own file
                continue
            saved.add(fp)
            moved[finding.fingerprint] = data["fingerprint"] = fp
        data.update(path=finding.path, line_start=finding.line_start, line_end=finding.line_end)
    return moved


def _where_now(finding: Finding, snippet: str, file: FileDiff) -> tuple[int, int] | None:
    """The lines a saved finding's code is on now; None when it has changed."""
    lines = snippet.split("\n")
    if len(snippet) < MAX_SNIPPET:
        located = _find(lines, file, near=finding.line_start)
        return located[:2] if located else None
    # Only the start of its code was saved, but its fingerprint is a hash of all of it. The hash passes over blank
    # lines, so one may have come or gone: the code has as many lines that aren't blank as it had lines, or fewer.
    start, saved = _norm(snippet), sum(1 for line in lines if line.strip())
    code = [(number, _norm(text)) for number, text in sorted(file.new_side().items()) if text.strip()]
    for at in sorted(range(len(code)), key=lambda i: abs(code[i][0] - finding.line_start)):
        if not " ".join(text for _, text in code[at:at + saved]).startswith(start):
            continue
        for end, _ in reversed(code[at:at + finding.line_end - finding.line_start + 1]):
            here = replace(finding, line_start=code[at][0], line_end=end)
            if file.can_comment(here.line_start, end) and fingerprint(here, {finding.path: file}) == finding.fingerprint:
                return here.line_start, end
    return None


def snippet_of(finding: Finding, files: list[FileDiff]) -> str:
    """The code a finding is on, saved with it so the next review can find it."""
    # The last entry, as everywhere else: git gives a symlink that became a file two, the link deleted and the file added.
    file = {f.path: f for f in files}.get(finding.path)
    return file.snippet(finding.line_start, finding.line_end) if file and finding.line_start else ""
