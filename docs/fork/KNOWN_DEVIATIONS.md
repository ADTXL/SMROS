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
| `make it` | 上游基线（`50851365834`）中 `tests/host/tests/hns_contracts.rs:103` 的 `handle_namespace_no_bypass_of_wrappers` 失败（`src/syscall/syscall.rs` 存在未走 `.slots()` reader 的直接访问）；此前 native ARM64 还会先命中 `E0407` | 上游既有（`E0407` 已在本 fork 修复） | 修复 `syscall.rs` 中的 `.slots` 访问并在 `osaka-arm` 验证全绿 |
| `make build ARCH=riscv64gc-unknown-none-elf` / `x86_64-unknown-none` | 上游 `55adfee` 基线存在跨架构编译错误 | 上游既有 | 上游修复对应架构编译并在 `CI-ARM64` 确认通过 |

## 3. 文档与上游约定偏差

- **`docs/KERNEL_OBJECTS_DIRECTORY.md` 过期**：文档仅列 10 个文件（含已不存在的 `thread.rs`），实际 `src/kernel_objects/` 已有 40 个文件。当前仅在 [`../README.md`](../README.md) 中标为 `Stale`，暂未直接改写上游原文件。
- **上游 `.github/workflows/ci.yml` 保持 `disabled_fork`**：由 `.github/workflows/ci-arm64.yml`（含 `ubuntu-24.04` 的 `verus` job）统一承载本 fork 的 CI/CD。
