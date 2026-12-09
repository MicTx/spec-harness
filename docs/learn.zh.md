# 技能自学习与归集（`/spec learn`）

[English](learn.md) · [文档索引](README.md) · [闭包卫生与 `.gitignore` 指南](git-hygiene.md) · [根 README](../README.md)

`/spec learn [主题]` 从 Spec 任务包、Git 记录和与当前仓库路径关联的宿主 Agent 会话中确定性采集信号，以第一性原理归集并更新纳入 Git 版本跟踪的业务级技能 `.spec/skills/<skill-name>/SKILL.md`。

调研依据与机制映射详见 [ADR 0009](adr/0009-agent-learn-mechanism.md)。

## 为什么采用混合式第一性原理归集

原始会话记录、提交历史和运行账本噪声高、重复多，且常混有本机绝对路径或凭据。Spec Harness 将“采集索引”与“推理抽象”解耦，**全程无需外部 LLM API Key**：

1. **确定性采集（`learn harvest`）**：仅用 Python 标准库完成多源发现、去重、噪声过滤与敏感信息脱敏，输出有界的 **Signal Dossier**（`--json` 与简明 `agent_brief`）。
2. **第一性原理归集（`learn apply`）**：在交互会话中由当前宿主 Agent 基于 Signal Dossier 推理并写入（`--from <file>`），或在无 `--from` 的离线/命令行模式下由内置确定性合成器产出五维结构化知识，绝不原样堆砌历史日志。

## 多源输入与路径精确匹配

三类输入源均支持只读安全读取，并在部分来源缺失、损坏、锁库或缺少解压工具时降级记录警告而不崩溃：

- **Spec 任务包与本地知识**：活跃 `.spec/specs/<slug>/`、归档 `.spec/specs/archive/<slug>/`、`lessons.md`、`charter.md`、`.spec/docs/` 与 `.spec/plans/`。
- **Git 历史**：有界提交日志（`--max-commits`）、`Spec:` / `Spec-Proof:` / `Spec-Verify:` footer、修复/回滚/加固提交与高频共变文件簇。
- **仓库内与本机宿主会话**：按规范化仓库路径与所有 `git worktree list` 路径（含历史 `.spec/worktrees/` 与 `.claude/worktrees/` 前缀）精确匹配，绝不因前缀子串误匹配兄弟仓库。覆盖仓库内 `.spec/`、`.agents/`、`.zcode/`、`.claude/`、`.codex/`、`.pi/` 与本机宿主 `~/.claude`、`~/.codex`、`~/.pi`、`~/.gemini`（含 Antigravity `conversation_summaries.db` 与已匹配会话的 `brain/` 文档）、`~/.zcode` 与 `~/.dsh`。

所有候选文本均会剥离注入模板与 Hook 前导噪声，对时间戳、UUID、SHA、重试次数等易变 token 归一化后再按内容摘要去重，并执行统一的密钥与路径脱敏。

## `.spec/skills/<skill-name>/SKILL.md` 标准格式

产出的业务级 skill 遵循 Agent Skills 规范：

- YAML frontmatter：`name`（`^[a-z0-9][a-z0-9-]{0,63}$`）与简明的触发 `description`。
- 五个必需的第一性原理章节：
  1. `## Chain of Thought (Causal Reasoning)` — 因果前提 -> 底层机制 -> 系统不变量
  2. `## Business Workflow` — 前置条件 -> 参数化操作步骤 -> 验证命令
  3. `## Rules & Invariants` — `Always` / `Never` 约束与适用边界
  4. `## Problem-Solving Playbook` — 失败特征 -> 根因 -> 诊断探针 -> 已验证修复
  5. `## Viable Paths & Tradeoffs` — 备选路径、权衡代价与回退策略
- 人工保留区：`<!-- spec-learn:preserve:start -->...<!-- spec-learn:preserve:end -->` 区块与任意自定义二级标题段落。

## 命令行工作流

```bash
# 1. 确定性采集并输出脱敏后的 Signal Dossier（交互式宿主推理前置步骤）
python3 scripts/spec.py learn harvest --topic release --json

# 2. 将宿主 Agent 推理产出的 JSON 或 Markdown 合入 .spec/skills/
python3 scripts/spec.py learn apply --skill release-workflow --from /tmp/distilled.md --json

# 或不带 --from 直接运行离线第一性原理归集：
python3 scripts/spec.py learn apply --topic release --json

# 3. 查看状态与校验规范（含 frontmatter、五维章节、密钥扫描与 gitignore 检查）
python3 scripts/spec.py learn status --json
python3 scripts/spec.py learn validate --json
```

常用参数：`--skill <name>`、`--topic <keyword>`、`--home <dir>`、`--session-dir <dir>`（可重复）、`--no-host-sessions`、`--max-commits N`、`--max-sessions N`、`--out <file>`、`--dry-run`、`--replace-description`。

## 增量更新与 Git 版本跟踪

- **幂等增量合并**：再次执行 `learn apply` 时，保留既有条目不改写，按原相对位置原封不动保留 `<!-- spec-learn:preserve:start -->...<!-- spec-learn:preserve:end -->` 与自定义章节，工作流编号顺延，按归一化词干去重；输入无变化时二次运行产生零字节 diff。
- **纳入 Git 跟踪**：`.spec/skills/` 与 `.spec/architecture/` 同级，**不被** `.gitignore` 忽略，**不被** `spec.py purge` 移出索引，并在 `plan-go`、`verify --from` 与 `gate` 边界检查中按普通源码/产品路径对待。
