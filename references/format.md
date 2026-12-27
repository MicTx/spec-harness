# V3 package

In `.spec/specs/YYYY-MM-DD_slug/` create both files. Assume `app.py` has `VALUE = 0`.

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

Task IDs are never renumbered. Resolve every `task-` reference. Give each task one repeatable backticked command. Optional fields include `expect: red` or `green`, `depends-on: task-id` and `origin: planned|emergent|support`.

Boundaries use comma-separated POSIX paths. Literals include descendants. `*`, `?`, `[]` stay in a component. `**` spans directories. Prefix creatable paths with `new:`.

Use one `## Goal` and one line per field. Go freezes the section. Store only shareable text.

Optional fields follow.

- Goal — `- constraints: <required limits or method>`, `- literal ask: <quote>` for reference only, `- review: required` for independent review. Repairs add `- kind: repair` and `- repair-of: <archived-slug>` under the same gate.
- Scope — `- out: publication`
- Charter — `- V4 finish: commit | card`
- Assumptions — `- A1 | fact | probe:` followed by a backticked read-only command and `| CONFIRMED`
- Forks — `- F1 | when: condition | a) one b) two | pick: a | by: V6 | reversal: reversible`
- Decisions and Parked — see [decisions](exec.md#decisions).

Omit `## Binding`. Go writes `branch` and UTC `frozen`. Prewritten branches must match and be unprotected.

`runs.jsonl` outranks task marks and `state.json`. Reviews bind `product_tree`. Final gate stores its Git ID and one `checks` entry per distinct command.
