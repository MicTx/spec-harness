# Planning

## Plan vs Update

Inspect behavior, tests and policy. Before asking, resolve from disk evidence first. Under [decision rules](exec.md#decisions), a card disk evidence can answer is a planning defect.

- `plan` creates a [v3 package](format.md). Even on `no-package` check `spec.py list` for unbound drafts first. `update` edits the matching unfrozen draft in place.
- Before Go, product files stay untouched. Foreign staged paths block Go. In-scope unstaged edits may ship. Isolate unrelated edits first. [Git rules](git.md).
- After Go, never reopen planning. Use authorized `plan-amend` or park missing authority.

## Proof

For each outcome reason backward from failure. What could still fail if all commands passed? Map each criterion to a task whose command catches that failure. Cover integration when unit tests miss the user path. V3 adds no tests.

Use `expect: red` only for a confirmed intended failure, `green` for a passing baseline. For new tests include `new:` paths within scope, omit `expect` and show failure after Go before fixing.

## Freeze

Go freezes inherited policy plus `spec.md` overrides. Create `.spec/charter.md` only on request.

- V1 priority — order quality, maintainability, speed, cost
- V2 scope — strict / adjacent-fixes / refactor-ok
- V3 verification — package / integration / project
- V4 finish — commit / merge / push
- V5 dependencies — none-new / dev-only / allowed
- V6 compatibility — keep-public-api / deprecate / break-ok
- V7 blocked — park-and-continue / stop-and-ask

`spec.py plan-lint --slug <slug> --static` skips probes. Fix PLAN-001 trivial verification, PLAN-002 scope or boundaries, PLAN-003 authority or charter, PLAN-004 goal or references, PLAN-005 dependency order.

`spec.py plan-go --slug <slug>` runs declared probes and freezes. Follow the reported worktree even on failure.
