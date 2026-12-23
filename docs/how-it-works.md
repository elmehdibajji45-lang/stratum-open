# How a review works

```mermaid
flowchart TD
    pr["A PR is opened or pushed to"] --> read["Read the diff through GitHub's API"]
    policy["Policy file, from the default branch"] --> checks
    read --> checks["Run the checks (no model)"]
    history["Git history of the default branch"] --> model
    read --> model["Ask the model about each chunk of the diff"]
    checks --> settle["Place on lines, drop what can't be used, remove duplicates"]
    model --> settle
    settle --> triage["Pick a triage label"]
    settle --> post["Post the summary, comments and check run"]
    triage --> post
```

## Two kinds of reviewer

The checks and the model fail in opposite ways, which is why Stratum runs both.

| | Checks | Model |
| --- | --- | --- |
| Finds | Known risky patterns | Mistakes in logic, if you're lucky |
| Same answer every time | Yes | No |
| Takes | Seconds | Minutes on a CPU |
| Main weakness | Sees the pattern, not the intent | Misses bugs, and invents some |

If the model is off, slow or broken, you still get the checks and the triage.

## What the model is shown

The model never gets your repository. It gets:

- the PR's title and the start of its description (1,500 characters);
- the names of the changed files, and the diff of those it's allowed to read;
- your `review.rules`, and the start of any [instruction files](tuning.md#use-the-rules-youve-already-written) you listed;
- a few lines from your [project history](project-history.md), such as "this file is a hotspot";
- with `review.context_lines`, that many unchanged lines around each change, and when `review.verify` checks a finding, as much of the file around it as fits in 6,000 characters;
- on a later push, what it already found, so it doesn't say it again.

Files that match `review.ignore_paths` are never sent. By default those are lockfiles, minified and vendored code, and everything in `.github/`. The checks still read them.

### When the PR is big

The diff is cut into chunks that fit the model's context window (`review.context_tokens`), with the biggest changes and the hotspots first. At most `review.max_chunks` chunks are sent, 3 by default. A file that doesn't fit is named in the summary as not reviewed, never skipped in silence.

### How many model calls that makes

`max_chunks` limits the chunks, not the calls. Each chunk takes one call, plus:

- one more with `review.logic_pass`, which looks only for logic errors;
- one short call for each finding with `review.verify`, which asks the model whether its own finding is real.

A big model also gets [passes of its own](models.md#small-and-large-models), up to about 29 calls a PR.

## How the model's answer is checked

Small models make mistakes that are easy to catch, so nothing they say is used as it comes:

| The model | Stratum |
| --- | --- |
| Gives a wrong line number | Finds the code the model quoted, and uses the line that's on |
| Names a file that isn't in the PR | Drops the finding |
| Suggests a fix without showing which lines it replaces | Leaves the suggestion out |
| Describes the change instead of a problem ("Added a function") | Drops it, unless the model calls it critical |
| Says the same thing again and again in one file | Keeps one, and names the other lines |
| Reports the same kind of problem a check found on the same line | Keeps the more serious of the two |
| Gets cut off halfway | Keeps the findings that are whole, and marks the review incomplete |

This makes the comments tidier. It doesn't make the model right.

## Where it keeps its memory

The Action has no database. After each review, it saves what it needs in a hidden part of its own summary comment: the commit it reviewed, what it found, and what was ignored. The next run reads that back, but only from a comment Stratum itself wrote, so a contributor can't forge it.

If you delete the summary comment, the next review starts from scratch.

The [GitHub App](github-app.md) also keeps a small database. [Data](data.md) lists every field in it.
