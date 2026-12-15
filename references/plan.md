# Planning Phase

## Plan vs Update

Before asking, resolve from disk evidence first. Under the [decision rules](exec.md#decisions), a card disk evidence can answer is a planning defect.

- `plan`: inspect the affected behavior, tests and policy. Create `.spec/specs/YYYY-MM-DD_slug/` with [spec.md and tasks.md](format.md).
- `update`: refine the matching unfrozen draft in place. Check `spec.py list` for unbound drafts even if status says `no-package`.
- Before Go, product files stay untouched. Foreign staged paths block Go in the execution checkout. Unstaged changes inside scope may ship. Isolate unrelated work before including a path. Outside unstaged changes normally warn and stay behind. See [Git ownership](git.md).
- After Go, never reopen planning. Use `plan-amend` for authorized revisions and Parked for missing authority.

## Design the proof

Start with the goal and reason backward from failure. Choose a repeatable command that catches a plausible wrong result. Cover the integration point when a unit test could pass while the user path fails. The gate reruns declared commands only. A V3 label adds no tests.

Example for an existing parser and regression test, in file order:

```markdown
<!-- spec-format: 3 -->
## Goal
- goal: Preserve zero when parsing limits
- done means: Zero stays zero and a missing limit uses the default
## Scope
- in: parser.py
## Criteria
- C1 | Explicit zero and missing input remain distinct | task-limit
```

```markdown
- [ ] Preserve explicit zero
  - id: task-limit
  - boundary: parser.py
  - verify: `python3 -m pytest -q tests/test_limits.py`
  - expect: red
```

Use `expect: red` only if the test already fails for the intended reason. For a new test, add its `new:` path to the boundary within Scope, omit `expect`, and demonstrate failure after Go before fixing it.

## Freeze

Go freezes inherited policy plus spec.md overrides. Only create `.spec/charter.md` if asked.

| Key | Choice |
| --- | --- |
| V1 priority | Ordered: quality, maintainability, speed, cost |
| V2 scope | `strict`, `adjacent-fixes`, or `refactor-ok` |
| V3 verification | `package`, `integration`, or `project` |
| V4 finish | `commit`, `merge`, or `push` |
| V5 dependencies | `none-new`, `dev-only`, or `allowed` |
| V6 compatibility | `keep-public-api`, `deprecate`, or `break-ok` |
| V7 blocked | `park-and-continue` or `stop-and-ask` |

For repairs add `kind: repair` and `repair-of: <archived-slug>` under Goal. Optional `- review: required` gates delivery on independent review of the candidate tree.

`spec.py plan-lint --slug <slug> --static` skips probes. Resolve findings by code:

- PLAN-001: non-trivial verify command
- PLAN-002: boundaries within Scope
- PLAN-003: charter and authority
- PLAN-004: goal, criteria and task references
- PLAN-005: dependencies and order

Run `spec.py plan-go --slug <slug>` to execute declared probes and freeze. If Go moved the draft, continue there even on probe failure.
