# 已知偏差与 Advisory 项（Known Deviations）

本页跟踪 `ADTXL/SMROS` 相对上游及 `CI-ARM64` 中保持 `continue-on-error: true`（`advisory`）的已知问题，避免重复排查。

## 1. Fork 已修复的源码偏差（3 个文件，11 处 `#[cfg]`）

**问题**：上游将仅针对裸机 AArch64 的排除条件写成 `#[cfg(not(target_arch = "aarch64"))]`，导致在 native ARM64 Linux host（`aarch64-unknown-linux-gnu`）上运行 `make ut` 时缺少 stub 方法和枚举项，触发 `E0407` 等编译错误。

**修复**：统一改为 `#[cfg(not(all(target_os = "none", target_arch = "aarch64")))]`（保持 `aarch64-unknown-none` 裸机内核编译零变化）：

| 文件 | 修改数 | 涉及符号 |
| :--- | ---: | :--- |
| `src/kernel_lowlevel/aarch64_vm_logic_shared.rs` | 5 | `copy_table_from`, `clone_kernel_mappings_from`, `clone_mappings_from`, `clone_mappings_from_mode`, `clone_table_from` |
| `src/syscall/linux_fork_logic_shared.rs` | 4 | `LinuxForkPageOps::{map_page, unmap_page}`, `map_linux_fork_pages`, `map_linux_fork_pages_with_protection` |
| `src/syscall/linux_process_memory_logic_shared.rs` | 2 | `LinuxForkFailurePoint::{PrivatePageMap, SharedPageMap}` |

- **状态**：已提交于 `6f7f35e`，`CI-ARM64` 中的 `make ut` 已转为**阻断门禁**并在 `osaka-arm` 通过。
- **后续**：待评估是否向 `StevenMeng5898/SMROS` 提交 PR，以消除源码分叉。

## 2. `CI-ARM64` 当前保持 `advisory` 的步骤

| 步骤 | 根因 | 归属 | 转正前置条件 |
| :--- | :--- | :--- | :--- |
| `make posix-tool-test` | `scripts/posix/runtime/smros_posix_compat.c` 第 3682 行含 `.symver smros_sleep_glibc217,sleep@GLIBC_2.17`，在 native ARM64（Ubuntu 24.04 glibc）链接失败：`version node not found for symbol sleep@GLIBC_2.17` | 上游/环境差异 | 适配 native arm64 glibc symver 或仅在交叉目标上编译该 shim |
| `make host-fmt-check` | 上游基线本身存在未格式化差异 | 上游既有 | 上游清理格式 diff，或改为仅检查变更文件 |
| `make it` | [句柄槽访问检查](#hns-recheck)原先误报审计计数字段，现已修正 | 宿主机集成测试 | 在 `osaka-arm` 上复测通过后评估转为阻断项 |
| `make build ARCH=riscv64gc-unknown-none-elf` / `x86_64-unknown-none` | 上游 `55adfee` 基线存在跨架构编译错误 | 上游既有 | 上游修复对应架构编译并在 `CI-ARM64` 确认通过 |

<a id="hns-recheck"></a>

### 句柄槽访问检查复测（2026-12-29）

[原始基线](OS_BASELINE.md)中 251 项集成测试有 1 项失败。旧检查把每个 `.slots` 都当作句柄表访问，误报了 `CapSlotAudit.slots` 和 `CapAuditReport.slots` 的计数读取。[修复后的测试](../../tests/host/tests/hns_contracts.rs)用宿主测试专用的 `proc-macro2` 读取 Rust 词元。它识别 `audit_cap_slots(...)` 和 `cap_audit_all()` 的直接局部绑定，对其他接收者仍要求使用 `.slots()`。这是源码约束检查，不能推断任意 Rust 表达式的类型。

- x86_64 Linux 本地复测通过 `make ut` 495/495、`make it` 253/253。新增两个正反例测试，覆盖审计结果改名、局部变量遮蔽、跨行读取、句柄别名和直接访问。隔离副本将 `syscall.rs` 第 170 行的 `handles.slots()` 改为 `handles.slots` 后，检查准确拒绝了该行。
- 本次无需忽略失败即可生成覆盖率报告。UT 87.88%、仅 IT 25.84%、混合 87.93%，与原始基线的命中行数和分母一致。未修改内核，未重跑 QEMU、Verus 或原生 ARM64 CI。P0-01 的对象身份冲突仍待修复。

## 3. 文档与上游约定偏差

- **`docs/KERNEL_OBJECTS_DIRECTORY.md` 过期**：文档仅列 10 个文件（含已不存在的 `thread.rs`），实际 `src/kernel_objects/` 已有 40 个文件。当前仅在 [`../README.md`](../README.md) 中标为 `Stale`，暂未直接改写上游原文件。
- **上游 `.github/workflows/ci.yml` 保持 `disabled_fork`**：由 `.github/workflows/ci-arm64.yml`（含 `ubuntu-24.04` 的 `verus` job）统一承载本 fork 的 CI/CD。
