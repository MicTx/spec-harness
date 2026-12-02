# 多智能体并行执行（`parallel_wave` + `verify --from`）

[English](multi-agent.md)

Spec Harness 保持宿主无关，对单智能体与多智能体环境一视同仁：**Spec 负责确定性波次调度、冷启动任务简报、边界审计与原子化切片落地；宿主负责拉起子智能体、worktree 或独立克隆。** 若当前宿主不支持并行子智能体，执行流会自然退化为顺序执行 `spec.py verify <id>`。

---

## 1. 执行模型

1. **规划期只告警不阻塞（`PLAN-002`）**：在 `plan-lint` 阶段，若两个相互独立（无 `depends-on` 祖先关系）的任务声明了重叠的 `boundary`，Spec 会发出 `severity: "warning"` 的 `PLAN-002` 提示。该提示不会阻止 `plan-go`，也不会跳过 `expect: red` 基线探针；若希望并行调度，拆分各自 `boundary` 或补齐 `depends-on` 即可。
2. **确定性波次调度（`next`）**：`spec.py next --json` 额外返回：
   - `parallel_wave`：当前就绪任务中边界互不重叠的第一个可执行波次（基于 `ready` 顺序贪心划分）。
   - `ready_tasks`：各就绪任务的精简信息（含 `id`、`title`、`boundary`、`verify`、`expect`、`criteria`、`directive`、`conflicts_with`）。
   当 `len(parallel_wave) >= 2` 时，精简简报会自动附带一行 `Parallel: task-a, task-b (next --task <id>; verify <id> --from <dir|rev>)`；单任务或必须串行时不增加任何字符。
3. **冷启动 Worker 简报（`next --task <id>`）**：派发单个 worker 前运行：
   ```sh
   python3 <skill-dir>/scripts/spec.py next --task <task-id>
   ```
   （或加 `--json`）。返回面向该任务的独立简报，包含 `goal`、`charter`、严格 `boundary`、`criteria`、`verify`、最近一次失败的 `directive` 与落地命令（`spec.py verify <id> --from <worker-dir-or-rev>`）。
4. **隔离验证与原子落地（`verify <id> --from <dir|rev>`）**：协调者在包根目录按完成顺序依次执行：
   ```sh
   python3 <skill-dir>/scripts/spec.py verify <task-id> --from <worker-dir-or-rev>
   ```
   `<worker-dir-or-rev>` 支持兄弟 Git worktree 目录、独立 `git clone` 目录，或仓库内的 Git 提交/分支引用。

---

## 2. 安全边界与失败语义

- **跨 worktree 包级文件锁**：`spec.py verify` 会获取 Git 公共目录下的建议锁（`spec-locks/<slug>.lock`），防止并发 `verify` 交错修改 `runs.jsonl` 或提交 checkpoint。
- **Fail-Closed 边界审计**：`verify --from` 会计算 worker 相对于包 `HEAD` 公共祖先的全部变更；只要存在任何越出该任务 `boundary` 的新增、修改或删除，命令立即报错退出，既不污染包根目录也不记录 checkpoint。越界符号链接与 gitlink 变更同样会被拒绝。
- **私有候选树验证（失败不脏根树）**：若同波次已有其他兄弟任务先一步落地推进了 `HEAD`，Spec 会对重叠公共基准之外的合法三方修改执行三方合并，并在临时 Git 索引与私有候选目录（`materialize_tree`）内运行冻结的 `verify` 命令。若 `verify` 失败，**包根目录保持完全干净**，仅 `runs.jsonl` 追加一条含 `sig`、`directive` 与 `source` 的失败记录，其余并行任务仍可正常落地。
- **通过才写入并提交 Checkpoint**：仅当 `verify` 退出码为 `0` 时，Spec 才将切片写入包根目录并生成带 `Spec-Verify` 的 `wip(<slug>): ...` 提交；若提交失败，会自动回滚写入的文件与暂存区并记录 `checkpoint_error`。

---

## 3. 宿主搭配手册

### Antigravity（`/swarm`、`/teamwork` / `run_workflow`）

- **配合 `/swarm`**：先运行 `spec.py next --json`，当 `len(parallel_wave) >= 2` 时按波次派发：
  - 对每个任务调用 `spec.py next --task <id>` 获取冷启动上下文。
  - 使用 `workspace: "share"`（worktree）或 `workspace: "branch"`（独立克隆）添加 worker，在任务说明中要求其**只修改 `boundary` 内文件**，不要自己运行 `spec.py verify` 或 `git push`。
  - worker 汇报完成后，协调者在包根目录运行 `spec.py verify <id> --from <worker-workspace>`；若验证失败或产生冲突，将 `runs.jsonl` / `directive` 返回给该 worker 修正后重跑落地。
- **配合 `run_workflow`（`/teamwork`）**：用 `parallel(...)` 并发执行 `parallel_wave` 中的多个 `agent(...)` 节点，每个节点基于 `spec.py next --task <id>` 工作，汇总返回各工作区路径或分支后再依次调用 `spec.py verify <id> --from <dir|rev>` 落地。

### Claude Code / 独立 Worktree 子智能体

- 对 `parallel_wave`（`len >= 2`）中的每个任务拉起隔离 worktree 子智能体（`isolation: "worktree"`），提示词中注入 `spec.py next --task <id>` 的输出与硬性 `boundary` 约束，禁止其改动 `.spec/`。
- 子智能体完成后，主会话依次在包根目录运行 `spec.py verify <id> --from <worktree-path>`（或 `<branch>`）完成验收与 checkpoint，随后通过 `spec.py next` 进入下一波次或 `/spec check`。
