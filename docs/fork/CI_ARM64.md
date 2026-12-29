# CI-ARM64 与自托管 Runner 说明

本 fork 使用独立的 [`.github/workflows/ci-arm64.yml`](../../.github/workflows/ci-arm64.yml) 执行 CI/CD，不修改上游 `.github/workflows/ci.yml`（后者在 fork 中保持 `disabled_fork` 状态），以最小化与上游的合并冲突。

## 触发条件与安全边界

| 事件 | 是否触发 | 说明 |
| :--- | :--- | :--- |
| `push` 到 `master` / `dev` | 是 | 日常主干验证 |
| `push` 到 tag `v*` | 是 | 额外打包发布产物并触发 `release` job |
| `schedule` (`17 19 * * *` UTC) | 是 | 每日巡检（与上游 `07:17 UTC` 错峰） |
| `workflow_dispatch` | 是 | 支持手动开关 `run_skt` / `run_cross_build` / `run_verus`（默认均为 `true`） |
| `pull_request`（同仓库分支 → `master`/`dev`） | **是** | 仅允许 `head.repo.full_name == github.repository` 的同仓库分支 PR 触发预检，且仓库已开启 `approval_policy = all_external_contributors`；外部 fork PR **不会**自动在 `osaka-arm` 上执行 |

## 流水线拓扑

```mermaid
flowchart LR
    E["push(master/dev/v*) / same-repo PR / schedule / workflow_dispatch"] --> A["arm64-ci (osaka-arm ARM64)"]
    E --> D["Learning docs (ubuntu-24.04)"]
    E --> V["verus (ubuntu-24.04 x86_64)"]
    A --> SKT["Upload skt-log-<sha> (14 天)"]
    A --> COLD["Cold boots + p0-06-<sha> (14 天)"]
    A --> REL["release (仅 refs/tags/v*, ubuntu-24.04)"]
    REL --> GH["GitHub Release + SHA256SUMS"]
```

### 关键隔离设计

- `env`（`SMROS_BUILD_JOBS=2`、`CARGO_HOME=/home/ubuntu/.cargo`、`RUSTUP_HOME=/home/ubuntu/.rustup`）与 `concurrency`（`group: ci-arm64`, `cancel-in-progress: false`）均下沉到 `arm64-ci` job 级，避免污染 `ubuntu-24.04` 上的 `verus` job。
- `verus` 使用独立并发组 `ci-verus-${{ github.ref }}`（`cancel-in-progress: true`），不会阻塞 `osaka-arm` 的快速构建与 SKT 验证。
- `release` 只 `needs: arm64-ci`，不等待约 13 分钟的 `verus`。

## `osaka-arm` Runner 环境

| 项目 | 当前值 |
| :--- | :--- |
| Runner 名称 / ID | `osaka-arm` / `2` |
| Labels | `self-hosted`, `Linux`, `ARM64`, `osaka-arm` |
| 运行用户 | `ubuntu`（未建隔离用户，未加资源配额） |
| 工作目录 | `/home/ubuntu/actions-runner/_work/SMROS/SMROS` |
| 增量缓存 | `checkout` 设 `clean: false`，清理时执行 `git clean -fdx -e target/`，保留 `target/`（约 `1.6G`） |
| 工具链 | `rust-toolchain.toml` 锁定的 `nightly-2026-03-27-aarch64-unknown-linux-gnu`（`rustc 1.96.0-nightly`）及三架构 bare-metal target + `qemu-system-{arm,misc,x86_64}` |
| 并行度 | `SMROS_BUILD_JOBS=2` |

## 步骤与门禁分级

### `learning-docs`（`ubuntu-24.04`，超时 10 分钟）

同仓 PR、主干推送、定时和手动运行均使用完整 Git 历史，执行 `make learning-test learning-check`。断链、定位歧义、摘录失配或状态表过期会使文档任务失败，保留原有 tag 发布依赖。依赖内容变化产生待复核警告。详见[学习文档维护说明](LEARNING_DOCS.md)。PR 是否强制通过此任务由仓库的分支保护设置决定。

同一任务还执行 `make os-test os-check`，检查[开发路线](OS_ROADMAP.md)的任务编号、前置依赖、实测提交、六类验证要求、逐项验收证据及[验证看板](OS_VERIFICATION.md)和开发看板。未同步的看板会导致失败，已同步的待复验项产生警告。该步骤无需编译内核或运行 QEMU。

### `arm64-ci`（`osaka-arm`，超时 60 分钟）

| 步骤 | 命令 | 级别 | 备注 |
| :--- | :--- | :--- | :--- |
| Clean worktree | `git reset --hard HEAD && git clean -fdx -e target/` | 阻断 | 仅保留 `target/` 增量缓存 |
| Verify toolchain | `rustup show && rustc/cargo/qemu-system-aarch64 --version` | 阻断 | 环境自检 |
| Tracked generated | `bash scripts/check-tracked-generated.sh` | 阻断 | 防止生成物误入库 |
| Offline checks | `make script-check launcher-test smoke-script-test linker-layout-test` | 阻断 | 脚本与链接布局检查 |
| POSIX host-tool tests | `make posix-tool-test` | `advisory` | 见 [`KNOWN_DEVIATIONS.md`](KNOWN_DEVIATIONS.md)（`sleep@GLIBC_2.17`） |
| Host fmt check | `make host-fmt-check` | `advisory` | 上游存在既有格式差异 |
| Host unit tests | `make ut` | **阻断** | 已通过 3 个 `*_shared.rs` 的 `#[cfg]` 修复转正 |
| Host integration tests | `make it` | `advisory` | [句柄槽误报已在 x86_64 修正](KNOWN_DEVIATIONS.md#hns-recheck)，待原生 ARM64 复测 |
| Build & link layout | `make build-test` | **阻断** | AArch64 内核构建 + 链接布局检查 |
| Cross-build | `make build ARCH=riscv64gc-unknown-none-elf` / `x86_64-unknown-none` | `advisory` | 上游 `55adfee` 基线存在跨架构编译错误 |
| QEMU smoke test | `make skt SMROS_HERMES_ISOLATED=1 SMOKE_QEMU_SMP=2 SMROS_ST_TIMEOUT=300` | **阻断** | 上传 `skt-log-<sha>`（保留 14 天），结束时清理 `target/ci/skt-fxfs.img` |
| P0-06 冷启动 | `python3 scripts/qemu_regression.py`，分两组运行 | 固定 cpu0 和 zx-first 阻断，四核管道压力测试 4-rr 暂为 `advisory` | 每个场景单独记录结果，上传 `p0-06-<sha>`，保留 14 天 |
| P0-01 对象回归 | `python3 scripts/check-object-identity.py` | **阻断** | 128 轮对象操作，四核 100 轮竞争关闭，串口归入同一份冷启动报告的 `identity/` |
| Verify clean worktree | `test -z "$(git status --porcelain)"` | 阻断 | 确保构建不污染跟踪文件 |

### P0-06 冷启动回归

手动运行时，`run_skt` 同时控制 SKT 和冷启动测试。CI 复用本轮 AArch64 构建结果，每次启动 QEMU 都创建新的临时 FxFS 盘。工作流先运行两个固定放置场景和 zx-first，再独立启动对象回归和 4-rr。前面的场景失败也会继续收集后面的报告。只有 4-rr 的[管道阻塞](OS_BASELINE.md)在 P0-02 修复前仍作提示。查看任务摘要时需要单独确认它的结果。

本地使用已经准备好的 `kernel8.img`，也可以通过 `KERNEL_IMAGE` 指定其他镜像。复测[原始基线](OS_BASELINE.md)时使用同一份四核配置镜像。以下命令都不会重新编译。

```bash
make smoke-script-test
make qemu-regression
python3 scripts/qemu_regression.py --case 4-rr
```

| 场景 | vCPU | Shell 命令 | 时限 |
|---|---:|---|---:|
| 1-cpu0 | 1 | `sched place cpu0` 后运行 n6_smp_stress | 40 s |
| 4-cpu0 | 4 | `sched place cpu0` 后运行 n6_smp_stress | 40 s |
| 4-rr | 4 | `sched place rr` 后运行 n6_smp_stress | 90 s |
| zx-first | 4 | 首条命令直接运行 n6_zx_smoke，要求 64 轮成功 | 40 s |

本地报告位于 `target/qemu-regression/run-*/<场景>/`。先看 `result.json`，用工作区提交、镜像内的 `image_commit` 和实际镜像 SHA256 区分脚本版本与被测内核。再对照 `driver.log` 的 QEMU 参数和 `serial.log` 的阶段输出。耗时包括启动、等待与采集。压力测试需要顺序到达 S1、S2、S3 的 800 轮汇总以及进程成功退出。S1 的 `cpus_mask` 只表示让出 CPU 的线程在哪些核上运行过。

用 `--timeout 6` 可缩短时限以调试诊断流程。超时时先保存 `serial.log.deadline`，再利用仍在工作的 Shell 执行 `ps` 和 `sched stat`，最多额外等约 3 秒。快照里的 `Blocked` 是线程状态，具体等待对象需另行定位。若 Shell 无响应，查看 `ps_complete` 和 `sched_complete`，不能把空列表当成没有线程等待。超时的 `smoke_exit` 为 124，未观察到退出时 `guest_exit` 为 null。诊断期间才到达的成功输出不改变超时结论。

### `verus`（`ubuntu-24.04`，超时 360 分钟）

- 按 `rust-toolchain.toml` 将默认 toolchain 切到 pinned nightly。
- 执行 `make verus`（包含所有已接入 harness、覆盖率审计、`scripts/audit-verus-mutation.py` 与 campaign-summary 自检）。
- Verus 自身版本锁定在 `verification/verus-toolchain.env`。

### `release`（`ubuntu-24.04`，仅 `refs/tags/v*`）

- 打包 `kernel8.img`、`smros-aarch64.elf`（若存在则含 `riscv64`/`x86_64` ELF 与 `skt.log`）及 `SHA256SUMS`，上传 30 天 artifact 并创建 GitHub Release。

## 最近一次全绿参考

- Commit `6f7f35e` → Run [`51211350142`](https://github.com/ADTXL/SMROS/actions/runs/51211350142)（`conclusion: success`）
  - `ARM64 build, test & SKT`：`3m26s`（`00:44:59Z` → `00:48:25Z`）
  - `Verus and mutation gate`：`13m08s`（`00:45:14Z` → `00:58:22Z`）
  - `Publish GitHub Release`：`skipped`（非 tag push）

## 常见排障

1. **Runner 离线**：在 OCI 主机（`161.33.44.104`）执行 `sudo /home/ubuntu/actions-runner/svc.sh status` 查看服务状态。
2. **`make ut` 编译报 `E0407`（缺 `map_page` / `unmap_page`）**：检查是否在上游同步冲突中把 3 个 `*_shared.rs` 的 `#[cfg(not(all(target_os = "none", target_arch = "aarch64")))]` 回退成了 `#[cfg(not(target_arch = "aarch64"))]`。
3. **磁盘检查**：`target/` 保留了增量缓存，若体积异常增长，可手动清理旧 `target/ci/` 或重建 `target/`。
