# Policy file

Your rules live in `.stratum/policy.yml` on your default branch. This page lists every key. [policy.example.yml](../policy.example.yml) has them all in one file.

## How it's read

- **From the default branch only.** A PR that edits the file is judged by the version you already merged.
- **Set only what you want to change.** Everything else keeps its default. Some defaults depend on the model, and a key you set is never adjusted. Those are marked *profile* below, and [Models](models.md#small-and-large-models) has their values.
- **One bad value turns off the whole file.** If any value is invalid, Stratum uses the defaults for everything and says so in the summary. The one exception is `review.endpoint: off`, which still holds.
- **A misspelled key is ignored**, with a warning in the summary.

Check the file before you commit it:

```console
$ stratum-open policy check
error: review.min_severity must be one of: low, medium, high, critical.
warning: Unknown key review.quite is ignored.
```

A pattern such as `src/**/*.py` works as in `.gitignore`: `*` stays inside one folder, `**` crosses folders, and a pattern that ends in `/` means everything in that folder. Unlike `.gitignore`, a pattern always starts from the root of the repo, so use `**/` to match at any depth.

Keys marked † came after 0.3.0, which warns about them and ignores them.

## The model

| Key | Default | What it does |
| --- | --- | --- |
| `review.endpoint` | `http://localhost:11434/v1` | The model's server, or `off` for no model (`off` came after 0.3.0) |
| `review.model_name` | `""` | The model to ask for. Empty means `qwen2.5-coder:7b` |
| `review.model` | `local` | `local` or `hosted`. A note for people reading the file: Stratum doesn't act on it. Only `endpoint` decides where code goes |
| `review.profile` | `auto` | `auto`, `small` or `large`: how much to ask of the model |
| `review.context_tokens` | `16384` | *profile.* The model's context window. A bigger diff is split to fit. At least 2048 |
| `review.reasoning` | `default` | `default`, `low` or `off`: how long a model that thinks first may think. `gpt-oss` gets `low` |
| `review.parallel_calls` | `1` | *profile.* Calls to make at once when it reviews files one at a time |
| `review.log_prompts` | `false` | Keep prompts and answers in the job log for 14 days. GitHub App only |

## What the model reads

| Key | Default | What it does |
| --- | --- | --- |
| `review.rules` | `[]` | Your own review rules, [in plain words](tuning.md#too-few-bugs-found) |
| `review.instruction_files` † | `[]` | Up to 5 of your own files, such as `AGENTS.md`, [to use as review rules](tuning.md#use-the-rules-youve-already-written) |
| `review.ignore_paths` | See below | Files the model never sees. The checks still read them. Setting this replaces the list |
| `review.context_lines` | `0` | *profile.* Unchanged lines to show around each change. Above 0, `review.verify` is shown as many as fit in 6,000 characters. `gpt-oss` gets 10 after 0.3.0 |
| `review.max_chunks` | `3` | How many chunks of a big diff to send. The rest is listed as not reviewed |
| `review.large_patch` | `clip` | `clip` or `skip`: cut a file that's too big for one call, or leave it out |
| `review.diff_format` | `interleaved` | *profile.* `interleaved` or `split`: show old and new lines together or apart |

`review.ignore_paths` starts as:

```yaml
["**/*.lock", "**/package-lock.json", "**/pnpm-lock.yaml", "**/go.sum",
 "**/*.min.js", "**/*.min.css", "**/*.map", "**/*.svg", "**/*.snap",
 "**/vendor/**", "**/node_modules/**", "**/dist/**", ".github/**"]
```

## Extra passes by the model

Each of these makes more calls.

| Key | Default | What it does |
| --- | --- | --- |
| `review.verify` | `none` | `none`, `strict` or `lenient`: ask the model whether each of its findings is real. `gpt-oss` gets `strict` |
| `review.logic_pass` | `false` | Look once more for logic errors only. `gpt-oss` gets `true` after 0.3.0 |
| `review.agent_prs_logic_pass` † | `false` | Do that only on PRs [a coding agent likely wrote](triage.md#prs-written-by-coding-agents) |
| `review.file_reviews` | `0` | *profile.* Review this many files one at a time first |
| `review.lens_files` | `0` | *profile.* Review this many of those again, once per topic |
| `review.walkthrough` | `false` | *profile.* Write a walkthrough of the PR. Needs `file_reviews` above 0 |
| `review.mode` | `general` | `general`, `security`, `performance` or `maintainability`: what the one-file reviews look for |

## What's shown

| Key | Default | What it does |
| --- | --- | --- |
| `review.min_severity` | `medium` | `low`, `medium`, `high` or `critical`: hide the model's findings below this |
| `review.quiet` | `false` | [Show less](tuning.md#too-many-comments) of what the model says |
| `review.max_inline_comments` | `12` | Comments on lines at most. The rest go in the summary |
| `review.early_checks` | `false` | [Post the checks' findings first](github-action.md#get-the-checks-findings-first). The Action only |
| `review.learn_from_history` | `false` | [Hide what maintainers rejected before](tuning.md#teach-it-what-you-reject) |
| `review.learn_lookback` | `100` | How many recent comments of each kind that reads. At most 500 |

## The check run

| Key | Default | What it does |
| --- | --- | --- |
| `review.check_name` | `Stratum` | Its name. If you change it, change it in your branch protection too |
| `review.conclusion` | `severity` | `severity` or `score`: [what decides the result](reading-a-review.md#the-check-run) |
| `review.fail_at` | `70` | With `score`: fail at this score or above |
| `review.warn_at` | `50` | With `score`: neutral at this score or above. Can't be above `fail_at` |

## Which PRs are reviewed

| Key | Default | What it does |
| --- | --- | --- |
| `review.events` | `[opened, synchronize, reopened, ready_for_review]` | What starts a review. `synchronize` is a push. An [edited description](triage.md#when-someone-edits-the-description) starts none |
| `review.skip_drafts` | `true` | Skip drafts until they're ready |
| `review.skip_bots` | `false` | Skip PRs opened by bots |
| `review.skip_authors` | `[]` | Skip PRs by these logins |
| `review.skip_labels` | `[]` | Skip PRs with any of these labels |
| `review.skip_branches` | `[]` | Skip PRs from your repo's own branches that match, such as `release/**`. PRs from forks are still reviewed |

`/stratum review` works on a skipped PR anyway.

## Checks

[Checks](checks.md) explains what each one looks for.

| Key | Default | What it does |
| --- | --- | --- |
| `checks.bandit` † | `true` | Bandit's Python security checks, when Bandit is installed |
| `checks.bandit_low` | `false` | *profile.* Keep Bandit's least serious and least certain results too |
| `checks.heuristics` | `false` | *profile.* Point at changes in risky areas |
| `checks.ruff` | `false` | Python errors that need no judgment. Needs Ruff |
| `checks.unknown_names` | `false` | Python: use of a name its module doesn't have |
| `checks.removed_names` | `false` | Python: a removed name that's still used elsewhere |
| `checks.floating_promises` | `false` | JavaScript and TypeScript: a promise nobody waits for. Needs the `js` extra |
| `checks.weakened_tests` | `false` | Tests switched off or emptied |
| `checks.install_time` † | `false` | Code that runs on install or build |
| `checks.shellcheck` | `false` | Errors in shell scripts. Needs ShellCheck |
| `checks.actionlint` | `false` | Errors in workflows. Needs [actionlint](checks.md#actionlint) |
| `checks.go_vet` † | `false` | `go vet`. [Builds the PR](build-checks.md) |
| `checks.clippy` † | `false` | Clippy. [Builds the PR](build-checks.md) |
| `checks.build_bot_prs` † | `false` | Let those two build a PR opened by a bot |

## Dependencies

| Key | Default | What it does |
| --- | --- | --- |
| `dependencies.registry_lookup` | `true` | Look new packages up on PyPI, npm or crates.io |
| `dependencies.min_package_age_days` | `30` | Flag a package younger than this |
| `dependencies.known_vulnerabilities` | `false` | Ask osv.dev about known problems. Needs `registry_lookup` |

## What always needs a maintainer

| Key | Default | What it does |
| --- | --- | --- |
| `always_human.paths` | `[.github/workflows/**, .stratum/**]` | A change to any of these gets "needs a maintainer". Setting this replaces the list |
| `always_human.new_dependencies` | `true` | So does a new dependency |

## Boundaries

These are rules about which part of your code may import which. They work for Python, JavaScript and TypeScript.

```yaml
boundaries:
  modules:
    api: ["server/api/**"]
    db: ["server/db/**"]
  forbid:
    - "api -> db: Go through the service layer."
    - "* -> legacy"
```

You'd also define `legacy` under `modules`: a rule that names an unknown module makes the file invalid. `*` means any module. The text after the colon is shown in the finding.

Only imports the PR adds are flagged, so you can add a rule to a codebase that already breaks it.

| Key | Default | What it does |
| --- | --- | --- |
| `boundaries.modules` | `{}` | A name for each part of the code, with its paths |
| `boundaries.forbid` | `[]` | `"a -> b"`: `a` must not import `b` |
| `boundaries.severity` | `medium` | `low`, `medium`, `high` or `critical`: how serious a forbidden import is |
| `boundaries.new_edges` | `off` | `off`, `warn` or `fail`: flag a module that imports one it didn't before |

## Triage

[Triage](triage.md) explains the labels.

| Key | Default | What it does |
| --- | --- | --- |
| `triage.enabled` | `false` | Add labels, and close PRs where you ask for that |
| `triage.label_low_effort` | `true` | Use the "low effort" label |
| `triage.ready_min_evidence` † | `0` | [Good signs](triage.md#ask-more-of-ready) a PR needs to be "ready", out of 4 |
| `triage.require_linked_issue` | `false` | A PR with no linked issue "needs work" |
| `triage.close_without_issue` | `false` | Close it, too. Needs `require_linked_issue` |
| `triage.require_sections` † | `[]` | A PR whose description lacks one of these [sections](triage.md#ask-for-sections-in-the-description), or leaves it empty, "needs work" |
| `triage.contributor_note` † | `""` | A [sentence for the author](triage.md#say-where-to-get-help) of a PR that "needs work" or is "low effort" |
| `triage.queue` † | `true` | Keep the [queue issue](triage.md#the-triage-queue) up to date |
| `triage.labels.ready` | `triage: ready` | The label's name |
| `triage.labels.needs_work` | `triage: needs work` | The label's name |
| `triage.labels.low_effort` | `triage: low effort` | The label's name |
| `triage.labels.needs_human` | `triage: needs a maintainer` | The label's name |
| `triage.labels.agent_written` † | `triage: agent-written` | The label's name |
| `triage.agent_prs.label` † | `false` | Label PRs [likely written by a coding agent](triage.md#prs-written-by-coding-agents) |
| `triage.agent_prs.needs_maintainer` † | `false` | Send them to a maintainer |
| `triage.agent_prs.require_tests` † | `false` | Send them back when they change code and no test |

## Track records

[Project history](project-history.md#track-records) explains them.

| Key | Default | What it does |
| --- | --- | --- |
| `track_record.enabled` | `true` | Let people see their own |
| `track_record.affects_triage` | `false` | Let a record change a PR's label |
| `track_record.window_days` | `180` | How far back to look, for hotspots and ownership too |
| `track_record.followup_days` | `14` | How soon after a merge a fix counts against it |
| `track_record.exclude` | `[]` | Logins or emails never to build a record for |

## Who may run commands

`anyone`, `author` (the PR's author or write access) or `write`. See [Commands](commands.md).

| Key | Default | What it does |
| --- | --- | --- |
| `commands.review` | `write` | `/stratum review` |
| `commands.ignore` | `write` | `/stratum ignore` |
| `commands.mute` | `write` | `/stratum mute` and `unmute` |
| `commands.explain` | `author` | `/stratum explain` and `ask` |
| `commands.triage` | `anyone` | `/stratum triage` |
| `commands.record` | `anyone` | `/stratum record` |

## Everything else

| Key | Default | What it does |
| --- | --- | --- |
| `version` | `1` | The file format. Only 1 exists |
| `data.findings_retention_days` | `180` | How long the GitHub App keeps findings |

A top-level `services` section is for [hosted Stratum](stratum-and-stratum-open.md). Stratum Open ignores it.
