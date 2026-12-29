# Test integrity

With Deadlock closed, run `python3 -m unittest discover -s tests -v`
on Linux with ffmpeg, ImageMagick and zstd. PR CI repeats this with
the base tests, pretend environment, scenes and settings over candidate
code. Compare case names and skips with main. For example,
Preset.test_lift_leaves_other_lines_alone must catch edits to similarly
named settings. These tests use a pretend game and cannot verify live
measurements, recording or recovery on an actual installation.

Run `python3 -B scripts/test_guard/test_integrity.py -v` to check the guard.
For PRs into main, the trusted workflow reads GitHub metadata using the
default branch guard. Keep candidate code and dependencies in ordinary
read-only CI. Inspect **Test integrity / review** and the run log. New
cases need discovery and failure checks. Existing edits, removals, skips,
fixture or runner changes, guard edits and incomplete diffs need review.
Compare old and new expectations, the requested behavior and evidence
on both versions. Investigate product regressions before changing tests.

Only the human owner may leave an unedited, single-line PR comment
`Accept test changes #<number> <base-sha> <head-sha>` using the decimal PR
number and full lowercase hashes from the log. Never automate consent.
Delete to revoke and confirm reevaluation. Refresh after base changes
and verify the current pair, all CI and coverage before merging. Check
missing, skipped, incompatible or flaky cases manually. Treat missing
statuses and API errors as unresolved. Path and diff heuristics can miss
changes. Statuses are shared by identical heads and can be overwritten.
Separate agent and owner identities. Review this installation manually
before activation on main. Without required checks and branch protection
the status is advisory and direct pushes remain possible.
