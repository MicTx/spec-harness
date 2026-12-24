# Spec push cleanup

An older checkout retained three local Spec branches after their commits reached the default branch. Two reflogs showed direct Git merges. That explains why those merges did not run Spec cleanup, while the available records leave the original delivery outcome uncertain. The checkout now has only its default branch, so the regression suite recreates the relevant reference and worktree states in disposable repositories.

The previous source only reclaimed the current delivery branch. A direct push returned immediately after verifying its remote ref. With an ignored file retaining the source worktree, retrying a completed publication created and deleted the already-absent remote source branch again. The remote receive log in an isolated repository confirmed both reference changes.

An experimental installed copy extended cleanup to every merged `spec/` ref. Comparing it with the source showed that the sweep relied on the prefix and ancestry, and ordinary branch deletion had no expected-tip check. A disposable worktree also confirmed that ordinary `git worktree remove` can delete ignored files and that `git update-ref -d` can delete a checked-out ref. These observations govern the source implementation. The installed copy remains managed by its existing distribution mechanism.
