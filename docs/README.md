# SMROS Documentation Index

本页是 `docs/` 的总导航。**不要批量移动或重命名现有顶层文档**——`tests/host/tests/` 中有 21 处测试按固定路径读取并断言这些文档（如 `TESTING.md`、`USER_SHELL.md`、`DDK.md`、`POSIX_CONFORMANCE.md`、`C_FORMAL_COVERAGE.md`、`docs/posix/2026-08-06-aarch64-fork-process-runtime-results.md`），移动它们会破坏 `make it` 并放大与上游 `StevenMeng5898/SMROS` 的同步冲突。

## 文档状态说明

| 状态 | 含义 |
| :--- | :--- |
| `Living` | 随代码持续维护的现行说明 |
| `Stale` | 已知内容落后于当前代码，引用前需核对源码 |
| `Snapshot` | 某次测试、计划或审计的历史快照，不追新 |

## 1. 入门、构建与测试

| 文档 | 状态 | 说明 |
| :--- | :--- | :--- |
| [跟着 SMROS 学操作系统](learning/README.md) | `Living` | 中文入门、ARM64 快照启动与源码导读，含[内核启动](learning/01-boot-to-hello.md)、[线程上下文切换](learning/02-thread-context.md)、[调度选择](learning/03-scheduler.md)、[中断与抢占](learning/04-irq-preemption.md)、[多核调度](learning/05-smp.md)、[物理内存](learning/06-physical-memory.md)、[虚拟内存](learning/07-mmu-virtual-memory.md)、[进程与用户态](learning/08-process-user-mode.md)、[系统调用](learning/09-system-calls.md)、[同步与 IPC](learning/10-sync-ipc.md)、[内核对象与权限](learning/11-kernel-objects.md)、[文件系统](learning/12-file-system.md)、[驱动与 VirtIO](learning/13-drivers-virtio.md)、[虚拟化对照](learning/14-virtualization.md)、[EL2 与第二阶段缺页](learning/15-el2-stage2.md)和[vCPU 上下文保存与恢复](learning/16-vcpu-context.md)的 GDB 实验 |
| [`../AGENTS.md`](../AGENTS.md) | `Living` | AI Agent 协作规则、任务分支、PR 提交与人工合入 |
| [`../README.md`](../README.md) | `Living` | 仓库总览、工具链要求、构建与运行入口、已知限制 |
| [`TESTING.md`](TESTING.md) | `Living` | 分层测试体系（`ut` / `it` / `skt` / `st` / `verus` / coverage）与工具链版本锁定 |
| [`USER_TEST.md`](USER_TEST.md) | `Living` | 当前用户态测试 harness 的实际验证范围 |

## 2. 架构与子系统

| 文档 | 状态 | 说明 |
| :--- | :--- | :--- |
| [`BOOT_FLOW.md`](BOOT_FLOW.md) | `Living` | 从 QEMU 入口到 `smros:/>` shell 提示符的启动流程 |
| [`KERNEL_OBJECTS_DIRECTORY.md`](KERNEL_OBJECTS_DIRECTORY.md) | `Stale` | 描述 `src/kernel_objects/` 布局（仅列 10 个文件，仍含已不存在的 `thread.rs`；当前实际有 40 个文件） |
| [`USER_KERNEL_IMP.md`](USER_KERNEL_IMP.md) | `Living` | 当前 EL0 与用户/内核边界的真实实现状态 |
| [`USER_SHELL.md`](USER_SHELL.md) | `Living` | Shell 接入方式、命令行为与 `hermes` 流程 |
| [`SYSCALL_COMPATIBILITY.md`](SYSCALL_COMPATIBILITY.md) | `Living` | Syscall 入口、分发与建模兼容现状 |
| [`MEMORY_SYSCALLS_IMPLEMENTED.md`](MEMORY_SYSCALLS_IMPLEMENTED.md) | `Living` | Linux 侧 VM syscall 与 Zircon VMO/VMAR syscall 状态 |
| [`DDK.md`](DDK.md) | `Living` | Linux 风格用户态 DDK API 与驱动示例 |
| [`NETWORKING.md`](NETWORKING.md) | `Living` | VirtIO 网卡驱动与用户态网络服务层现状 |

## 3. 验证、合规与专项记录

| 文档 | 状态 | 说明 |
| :--- | :--- | :--- |
| [`VERUS.md`](VERUS.md) | `Living` | 独立 Verus 验证 harness 与常用命令 |
| [`VERUS_COVERAGE.md`](VERUS_COVERAGE.md) | `Living` | 全仓 `src/*.rs` / `src/*.S` 验证分类审计（由 `make verus-coverage` 校验） |
| [`C_FORMAL_COVERAGE.md`](C_FORMAL_COVERAGE.md) | `Living` | C/C++ 源码形式化覆盖清册（独立于 Verus） |
| [`POSIX_CONFORMANCE.md`](POSIX_CONFORMANCE.md) | `Living` | Open POSIX Test Suite 复现流程、指标与证据边界 |
| [`PERF_GATE.md`](PERF_GATE.md) | `Living` | 与 `make verus` 并列的性能与内存开销门禁设计（v1） |
| [`PTY_LOOP.md`](PTY_LOOP.md) | `Living` | PTY 录制、回放、`/tmp/smros-gate.lock` 与失败证据 |
| [`NOTIFY_GATE_SLEEP.md`](NOTIFY_GATE_SLEEP.md) | `Snapshot` | `sectest notify-gate-sleep` 延迟样本说明 |
| [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) | `Snapshot` | 上游已知问题记录（目前仅含 `pthread_cond_init/1-3` 结案说明） |

## 4. 本 Fork 独有文档（`docs/fork/`）

> 所有 fork 专属文档集中在 `docs/fork/`，与 `.github/workflows/ci-arm64.yml` 一样独立于上游文件，避免同步冲突。

| 文档 | 状态 | 说明 |
| :--- | :--- | :--- |
| [SMROS 测试与证明基线](fork/OS_BASELINE.md) | `Snapshot` | 2026-12-29，UT 与 IT 行覆盖率、两轮 QEMU 实测、Verus 和并发模型证据 |
| [SMROS 开发进度](fork/OS_TASKS.md) | `Living` | 自动汇总 OS、虚拟化和专项的验收进度、阻塞原因与下一批任务 |
| [测试与证明看板](fork/OS_VERIFICATION.md) | `Living` | 六类验证的证据进度、待复验项和适用范围 |
| [从句柄冲突学习形式化证明](fork/OS_VALIDATION.md) | `Living` | 测试用例、行覆盖率、串口里程碑、Verus 和并发模型 |
| [SMROS 开发路线与验收](fork/OS_ROADMAP.md) | `Living` | 双线开发轮次、验收场景、任务命令和证据维护 |
| [SMROS 操作系统完整性评估与完善路线](fork/OS_COMPLETENESS.md) | `Snapshot` | 2026-12-29，ARM64 四核实测、24 个子系统、P0～P3 建议及验收条件 |
| [`fork/LEARNING_DOCS.md`](fork/LEARNING_DOCS.md) | `Living` | 学习章节模板、代码关联、版本审核和 CI 检查 |
| [`fork/HERMES_LLM.md`](fork/HERMES_LLM.md) | `Living` | Hermes 宿主机模型、只读工具、配置与验证 |
| [`fork/CI_ARM64.md`](fork/CI_ARM64.md) | `Living` | 自托管 `osaka-arm` runner、`.github/workflows/ci-arm64.yml` 门禁分级、`verus` 与发版流程 |
| [`fork/UPSTREAM_SYNC.md`](fork/UPSTREAM_SYNC.md) | `Living` | 相对 `StevenMeng5898/SMROS` 的分叉清单、每日方案 A 定时同步与冲突处理红线 |
| [`fork/KNOWN_DEVIATIONS.md`](fork/KNOWN_DEVIATIONS.md) | `Living` | 本 fork 已知偏差、advisory 步骤根因与上游回推状态 |

## 5. 历史归档与证据快照

| 目录 | 状态 | 内容 |
| :--- | :--- | :--- |
| `docs/posix/` | `Snapshot` | 10 份各日期 POSIX / ABI / fork / fault 测试结果报告 |
| `docs/perf-gate/` | `Snapshot` | `perf-gate` 首次运行记录与基线说明 |
| `docs/superpowers/specs/` | `Snapshot` | 16 份历史设计稿 |
| `docs/superpowers/plans/` | `Snapshot` | 20 份历史实施计划 |
| `verification/` | `Snapshot` | Verus harness、工具链锁定（`verus-toolchain.env`）、SMP 笔记与证据目录 |

## 目录组织约定

```mermaid
flowchart TD
    R["README.md (仓库门面)"] --> I["docs/README.md (本索引)"]
    I --> S["docs/learning/ (中文学习与使用指南)"]
    I --> L["docs/*.md (上游既有文档，路径锁定)"]
    I --> F["docs/fork/* (Fork 独有运维/ADR，零上游冲突)"]
    I --> A["docs/posix, perf-gate, superpowers (历史快照)"]
    T["tests/host/tests/* (21 处硬路径断言)"] -.-> L
```

- 修改 CI 门禁、同步策略、分叉文件或子系统行为时，同步更新对应的 `Living` 文档。
- 新增本 fork 独有设计/运维文档一律放入 `docs/fork/`，关键决策后续按 `docs/fork/adr/` 沉淀。
