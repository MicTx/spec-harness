# 闭包卫生与 `.gitignore` 指南

[English](git-hygiene.en.md) · [文档索引](README.md) · [Git 工作流](git-workflow.md) · [根 README](../README.md)

本文回答两个日常问题：

1. **`.spec/` 里哪些文件该入库、哪些该写进 `.gitignore`、哪些由 Harness 自动隐藏？**
2. **任务包闭合后，Spec Harness 会自动清理哪些临时状态，哪些会安全保留，以及如何清扫外部 PR 合并后的残留？**

## `.spec/` 与 `.git/` 资产分级

| 类别 | 路径 | 归属与策略 | 说明 |
| --- | --- | --- | --- |
| **始终入库（源码契约与共享技能）** | `.spec/architecture/`、`.spec/skills/` | 纳入 Git 追踪 | 模块分层/契约基线与 `/spec learn` 归集的业务级 skill 属于项目共享知识，`spec.py purge` 不会移除 |
| **始终本地（运行态临时产物）** | `.spec/worktrees/`、`.spec/cache/`、`.spec/specs/*/state.json`、`.git/spec-freezes/` | **永不提交**；Harness 自动写入 `.git/info/exclude` | 隔离工作树、归档索引缓存、Hook 会话快照和冻结哨兵；避免 `git status` 误报或误提交嵌套 gitlink |
| **团队可选（任务证据与个人配置）** | `.spec/specs/`（含 `archive/`）、`.spec/charter.md`、`.spec/plans/`、`.spec/docs/`、`.spec/artifacts/` | 团队二选一：**追踪模式**（默认）或 **本地证据模式**（`spec.py purge` / `.gitignore`） | 决定任务包与归档是否随仓库共享 |

## 三层忽略模型（为什么不自动改 `.gitignore`）

Spec Harness **绝不自动修改项目根目录的 `.gitignore`**。自动改写受追踪的 `.gitignore` 会把个人工具选择强加给未使用的协作者并污染 PR diff。三层职责划分如下：

1. **仓库本地运行态层：`<common-git-dir>/info/exclude`（Harness 自动维护）**
   - `plan-go`、quick 启动、`done`、`push` 与 `doctor --fix` 会幂等地写入 `# Spec Harness runtime state` 区块，覆盖主工作树与所有 linked worktree：
     - `/.spec/worktrees/`
     - `/.spec/cache/`
     - `/.spec/specs/*/state.json`
   - 不产生任何工作树改动，也不影响其他协作者。
2. **项目共享层：仓库 `.gitignore`（由团队显式复制提交）**
   - 希望新克隆自动继承同一策略时，按团队模式二选一复制下方模板。
3. **本机全局层：`~/.config/git/ignore`（个人跨仓库使用）**
   - 在他人维护的开源仓库或 fork 中临时使用 Spec Harness、且不想动对方 `.gitignore` 时，将本地证据规则加入全局 `core.excludesfile` 或直接运行 `spec.py purge`（只写 `.git/info/exclude`）。

### 模板 A：追踪证据模式（默认，团队共享 `.spec/specs/`）

适合希望团队共享规格与交付归档的仓库，仅显式声明运行态与个人配置忽略：

```gitignore
# Spec Harness runtime state (always local)
/.spec/worktrees/
/.spec/cache/
/.spec/specs/*/state.json

# Optional: keep personal charter / lessons local
/.spec/charter.md
/.spec/lessons.md
```

### 模板 B：本地证据模式（只入库源码、`.spec/architecture/` 与 `.spec/skills/`）

适合只向远端提交业务代码与共享知识、所有任务包与归档留在开发机本地的仓库：

```gitignore
# Spec Harness local evidence (architecture contracts & skills stay tracked)
/.spec/specs/
/.spec/docs/
/.spec/plans/
/.spec/archive/
/.spec/autoplan/
/.spec/autorun/
/.spec/artifacts/
/.spec/cache/
/.spec/worktrees/
/.spec/charter.md
/.spec/lessons.md
```

### 避坑：Git 追踪陷阱（已有文件不会因 `.gitignore` 停止追踪）

如果 `.spec/specs/` 之前已经提交进 Git 索引，**仅仅把它加入 `.gitignore` 不会停止 Git 继续追踪和提交后续修改**。请先预览再无损切本地：

```bash
python3 scripts/spec.py purge --check   # 只读预览受影响的索引条目与磁盘字节数
python3 scripts/spec.py purge           # 等价于安全版 git rm -r --cached + 写 info/exclude，保留全部本地文件
```

`purge` 不会删除磁盘字节，不自动提交、不推送，也不改写历史提交。

## 闭包后自动打扫卫生矩阵

不同闭合路径触发的自动清理动作如下：

| 闭合路径 | `state.json` | `.git/spec-freezes/<slug>` | quick `info/exclude` | linked worktree & `worktree prune` | 本地 `spec/<slug>` 分支 | 远端分支 |
| --- | --- | --- | --- | --- | --- | --- |
| **Quick (`worktree`)** | 归档前删除 | **保留**（供 `next`/`status` 校验 quick 收据） | 移除失效活跃行，保留归档行（本地模式本就不写逐包行） | 不创建 worktree | 不创建分支 | 不触碰 |
| **Standard `V4=commit`** | 归档前删除 | 交付提交后删除 | 不适用 | **保留**（分支尚未合并，供审阅或开 PR） | **保留** | 不触碰 |
| **Standard `V4=merge`** | 归档前删除 | 交付提交后删除 | 不适用 | 合并成功后移除干净且未锁定的 worktree + `git worktree prune` | `git branch -d` 安全删除 | 不触碰 |
| **Standard `V4=push`** | 归档前删除 | 交付提交后删除 | 不适用 | 主线推送验证后移除干净且未锁定的 worktree + `git worktree prune` | `git branch -d` 安全删除 | 先推送交付分支，合并并验证远端主线后删除交付分支 |

### 任务范围清理

提交检查点前，清理本次产生的临时文件、空目录和失效代码。交付前再核对调用方、依赖、说明与示例。自动检查仅覆盖任务范围内的改动，会拦截补丁残留、编辑器备份和新增的失效 Markdown 相对链接。语义过时、重复实现和依赖是否仍在使用，由执行者结合项目测试判断。无法确认归属时保留文件并报告。

`/spec push` 会审查待推送的提交和工作区改动，清理已确认的任务残留，同步受影响的文档和示例，再运行相关验证。无标准归档（含 quick）时，`spec.py push --json` 返回 `unpackaged`。按主题提交后，`spec.py push --prepared` 检查干净的交付树并完成推送、合并和分支删除。默认分支和保护分支直接推送。主线推送或远端删分支失败时，保留本地交付分支供重试。远端删除仅适用于交付时已验证的分支头。

主线推送验证并删除远端交付分支后，Spec 先将交付工作树中的 Quick 归档和 Git 收据保存到主工作树，再删除已合并的工作树和本地分支。归档冲突或保存失败时，保留原始归档和分支，报告原因，待修复后可重试。`push --prepared` 可回收本次已验证的宿主工作树。其他外部工作树仍需验证归档绑定与 HEAD 的 `Spec-Proof`，可用 `doctor --fix` 事后扫描。回收时可丢弃已忽略的缓存和 `.DS_Store`。活跃包、未保存的本地证据和其余未知的忽略文件会阻止回收。

### 安全红线

- **绝不 `--force` 删除脏 worktree**：若 linked worktree 中存在未提交或未追踪的用户文件，Harness 保留该目录与对应分支，并在输出中报告 `cleanup` 警告。
- **尊重 `git worktree lock`**：需要防止某个 worktree 被自动清扫时，执行 `git worktree lock .spec/worktrees/<slug>`；Harness 不会强拆锁定工作树。
- **仅使用 `git branch -d`**：绝不使用 `-D` 强删未合并提交。

## 事后清扫：`spec.py doctor` 与 `--fix`

对于 `V4=commit` 走外部 GitHub/Gitea PR 合并后遗留的 worktree、手工删除目录导致的 `prunable` 元数据、历史异常中断留下的标准 freeze 哨兵，或缺失的运行态忽略规则，使用 `doctor` 一键审计与安全清扫：

```bash
python3 scripts/spec.py doctor          # 只读审计（宿主 Hook、旧版 Git Hook、仓库卫生）
python3 scripts/spec.py doctor --fix    # 自动修复缺失的 info/exclude、prune 元数据、清理已合并且干净未锁定的 worktree 与孤儿标准 freeze
```

`doctor --fix` 还会保留以下工作树：含未提交改动的脏 worktree、尚未合并到主干的分支 worktree、以及被 `git worktree lock` 锁定的 worktree；同时保留所有活跃包及 quick 归档收据对应的 freeze 文件。

### 推荐的全局 Git 配置

高频使用 worktree 与短生命周期交付分支时，建议开启自动裁剪已删除的远端跟踪分支：

```bash
git config --global fetch.prune true
```
