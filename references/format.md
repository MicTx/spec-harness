# V3 package

Create both files in `.spec/specs/YYYY-MM-DD_slug/`. Example for `app.py` initially containing `VALUE = 0`.

`spec.md`

```markdown
<!-- spec-format: 3 -->
## Goal
- goal: Change the default value to one
- done means: app.VALUE equals 1
## Scope
- in: app.py
## Criteria
- C1 | Imported value is 1 | task-value
```

`tasks.md`

```markdown
- [ ] Set the default
  - id: task-value
  - boundary: app.py
  - verify: `python3 -B -c "import app; assert app.VALUE == 1"`
  - expect: red
```

Every `task-` reference must resolve. IDs are permanent slugs, never renumbered. Use one repeatable backticked shell command per task. Optional fields include `expect: red` or `green`, `depends-on: task-id` and `origin: planned|emergent|support`.

Boundaries are comma-separated POSIX paths. Literal paths include descendants. `*`, `?` and `[]` stay within components. `**` spans directories. Prefix creatable paths with `new:`.

Full v3 remains valid. Optional lines by section:

- Goal — `- literal ask: <quote>`, `- review: required` for independent candidate review. Repairs require both `- kind: repair` and `- repair-of: <archived-slug>`. Same gate.
- Scope — `- out: publication`
- Charter — `- V4 finish: commit | card`
- Assumptions — `- A1 | fact | probe:` followed by a backticked read-only command and `| CONFIRMED`
- Forks — `- F1 | when: condition | a) one b) two | pick: a | by: V6 | reversal: reversible`
- Decisions and Parked — see [decisions](exec.md#decisions).

Omit `## Binding`. Go writes `branch` and UTC `frozen` once. Any prewritten non-protected branch must match the checkout.

Trust `runs.jsonl` checkpoint, block, amend and unblock records over task marks or advisory `state.json`. Review verdicts bind `product_tree`. Final gate stores its Git ID and one `checks` entry per distinct command.
