# 上游同步机制（Upstream Sync）

本仓库（`ADTXL/SMROS`）是 [`StevenMeng5898/SMROS`](https://github.com/StevenMeng5898/SMROS) 的 fork，采用 **方案 A（每日自动检查 + PR 审阅后合入）** 保持与上游一致。

## 当前分叉清单（相对 `upstream/master` 基线 `55adfee`）

在引入 `docs/README.md` 与 `docs/fork/` 之前，相对上游只有 **4 个文件** 的改动（`+215 / -11`）：

| 文件 | 类型 | 用途 |
| :--- | :--- | :--- |
| `.github/workflows/ci-arm64.yml` | Fork 独有新增 | 自托管 ARM64 CI/CD 与 `ubuntu-24.04` Verus 门禁 |
| `src/kernel_lowlevel/aarch64_vm_logic_shared.rs` | 5 处 `#[cfg]` 修改 | 让 native ARM64 host 编译 `make ut` 桩方法 |
| `src/syscall/linux_fork_logic_shared.rs` | 4 处 `#[cfg]` 修改 | 让 native ARM64 host 编译 `LinuxForkPageOps` 与映射 helper |
| `src/syscall/linux_process_memory_logic_shared.rs` | 2 处 `#[cfg]` 修改 | 让 native ARM64 host 编译 `PrivatePageMap` / `SharedPageMap` 枚举项 |

> 详见 [`KNOWN_DEVIATIONS.md`](KNOWN_DEVIATIONS.md)。本目录 `docs/fork/` 与 `docs/README.md` 为后续文档隔离层。

## 定时同步工作流（方案 A）

```mermaid
flowchart TD
    T["每日 09:00 Asia/Shanghai"] --> M["check_smros_upstream.sh (git fetch upstream master)"]
    M -->|"SHA 未变"| S["静默跳过 (零 LLM 消耗)"]
    M -->|"SHA 变化 / 首次基线"| A["Agent 同步检查 (Job 60b85fe9d448)"]
    A --> C{"origin/master 是否落后?"}
    C -->|"否 (BEHIND=0)"| OK["汇报已同步，不建分支"]
    C -->|"是"| D{"是否已有同 SHA 打开的同步 PR?"}
    D -->|"是"| REP["汇报现有 PR，不重复创建"]
    D -->|"否"| BR["建分支 sync/upstream-YYYYMMDD 并 merge upstream/master"]
    BR --> CF{"有冲突?"}
    CF -->|"无"| PR["push 分支并创建 PR 到 master"]
    CF -->|"有"| RES{"冲突是否清晰无歧义?"}
    RES -->|"是"| DPR["最小解法修复并创建 Draft PR"]
    RES -->|"否"| AB["git merge --abort，汇报冲突与建议"]
    PR --> CI["同仓库 PR 触发 CI-ARM64 预检 (osaka-arm)"]
    DPR --> CI
    CI --> H["人工审阅 & Merge (绿灯后再合)"]
```

## 宿主机定时任务配置

| 项目 | 值 |
| :--- | :--- |
| Hermes Cron Job ID | `60b85fe9d448`（`SMROS 上游每日同步检查`） |
| 调度时间 | `0 9 * * *`（`Asia/Shanghai`） |
| 变化监测脚本 | `/root/.hermes/profiles/arm64-os/scripts/check_smros_upstream.sh` |
| 持久化仓库路径 | `/root/.hermes/profiles/arm64-os/workspace/vendor/SMROS`（被外层 workspace `.gitignore` 忽略） |
| Remotes | `origin` = `ADTXL/SMROS`，`upstream` = `StevenMeng5898/SMROS` |
| 投递目标 | `inbox` |

## 冲突处理与安全红线

1. **禁止直推 `origin/master`**：定时任务绝不向 `master` 执行 `push`、`rebase`、`force-push` 或自动合并 PR。
2. **PR 预检边界**：同仓库 `sync/upstream-*` PR 会触发 `osaka-arm`（`161.33.44.104`）预检上游代码（仅信任上游 `StevenMeng5898/SMROS`），但外部 fork PR 仍被 `all_external_contributors` 审批与 `head.repo.full_name` 双重拦截；定时任务本机绝不运行未审阅的上游 Makefile / 构建脚本。
3. **合并冲突底线**：
   - 必须保留 `.github/workflows/ci-arm64.yml` 与 `docs/fork/`。
   - 必须保留 3 个 `*_shared.rs` 中的 `#[cfg(not(all(target_os = "none", target_arch = "aarch64")))]`（除非上游已合并等价修复）。
   - 不得静默丢弃上游逻辑；一旦涉及核心页表、fork 或 Verus 契约的语义歧义，立即 `git merge --abort` 并交由人工拍板。
4. **风险路径高亮**：PR 描述需显式标出本次同步是否触及 `.github/`、`Makefile`、`scripts/` 及上述 3 个共享源码文件。
5. **保持历史线性可追溯**：一律使用 `merge` 而非 `rebase`，避免改写 `master` 历史。

## 后续瘦身建议

若将 3 个 `*_shared.rs` 的 11 处 `#[cfg]` 修复提 PR 给 `StevenMeng5898/SMROS` 并获合并，本 fork 的源码分叉将归零，日常同步冲突风险基本消除。
