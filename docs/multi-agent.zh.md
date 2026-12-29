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

## 3. 主会话与多个线程持续协作

在绑定工作树运行以下命令。A、B 取两次认领返回的 token。宿主负责启动隔离线程，并把线程标识和工作树绝对路径交给主会话。以下示例中，主会话处理 A，子线程处理 B。

```sh
spec.py next --json
spec.py claim task-a --worker main
spec.py claim task-b --worker slot-b
spec.py next --task task-b --json
spec.py report task-b --token "$B" --worker "$THREAD" --source "$ABS_DIR" --state running
spec.py verify task-a --token "$A"
spec.py next --json
spec.py report task-b --token "$B" --state submitted
spec.py verify task-b --token "$B"
spec.py status --json
```

- 省略 `claim` 的任务 ID 时，Spec 在锁内选取第一个可用任务。认领冲突时刷新 `next --json`。主会话每次验收后立即补位。例如 C 只依赖 A，A 通过即可开始 C，无须等待 B。
- 每次派发前，主会话按[委派规则](../references/exec.md#delegation)确认实际模型、能力和思考强度。只从 `next --task` 提取必要信息，不转发认领令牌或落地命令。机械任务由主会话给出完整步骤、边界、断言和停止条件，无论模型强弱都只执行一次。
- 每个子线程使用从当前 HEAD 创建的独立工作树或克隆，只在边界内工作、测试和报告。主会话把宿主事件写入 `report`，使用 `--note` 记录进度或阻塞原因。启动失败时释放认领。没有隔离或授权时按单会话执行。
- `running`、`blocked`、`submitted` 均占用边界。`released` 立即释放。每次认领或报告默认续期 1800 秒，可用 `--ttl 1..86400` 调整。长任务应提前续期。只有验证通过并生成检查点才解锁依赖。失败时主会话核对原始证据和 `next --task` 诊断，再决定是否重新派发；机械任务的执行者不得自行重试。
- 会话恢复时读取 `status --json` 的 `workers`，按 worker ID 重新连接。先确认旧线程已停止写入，再释放或接管。过期令牌失效，检查 `source` 或 `previous_source` 并显式选择复用路径。保留原工作树，避免丢失改动。无空闲工作时等待宿主事件。
- 认领信息仅在共享 Git 目录的 `spec-locks/<slug>.json` 保存，标准包关闭时清理。令牌用于识别过期操作，同仓库进程可读取。独立克隆通过主会话汇报。主会话负责最终 `spec.py check`。
