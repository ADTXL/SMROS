# SMROS 测试与证明基线 · 2026-12-29

[开发进度](OS_TASKS.md) · [验证看板](OS_VERIFICATION.md) · [验证方法](OS_VALIDATION.md) · [机器可读结果][json] · [逐文件覆盖率][tsv] · [证据目录][evidence]

**495 项单测全部通过，251 项集成测试中有 1 项失败。四核 ST 和 SKT 各通过两次，单独冷启动却稳定复现句柄关闭失败与跨核超时。** 后续版本需要分别比较标准流程和独立复现用例。此次基线不授予任何功能任务 VERIFIED 状态。

## 1. 先固定被测版本

| 项目 | 本轮取值 |
|---|---|
| 源码 | `c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e` 加当时的工作区变更，镜像标识 `c4f0f5a-dirty` |
| 边界 | 复制工作区到独立检出目录，保留未提交的构建、脚本、CI 和文档修改。构建前 `src/`、`tests/`、`verification/` 与 HEAD 相同 |
| 工具链 | x86_64 Linux，Rust nightly-2026-03-27，LLVM 22.1.2，cargo-llvm-cov 0.9.4，AArch64 GCC 13.3.0 |
| 内核 | `make build-test QEMU_SMP=4 SMROS_BUILD_JOBS=4` 通过，链接入口 `0x40200000` |
| 新镜像 SHA256 | `6d2e77f95edb2539a5019fc4f71d161e5184c321c6cd4e4e30a47dffc08f745f` |
| QEMU | 8.2.2，`virt,gic-version=4,virtualization=on`，Cortex-A710，2 GiB，每次独立冷启动，单独使用空白 128 MiB FxFS 盘 |

核对[工具与输入摘要][inputs]和[归档校验值][hashes]。原工作区的 `kernel8.img` 未被替换。构建输入清单和工具哈希已归档，变异测试后重新校验了所有输入及镜像。[早期评估](OS_COMPLETENESS.md)使用的旧镜像与此表不同。基线采集后更新的看板与报告展示工具未参与被测构建。后续复测请固定内核配置和用户程序版本，记录新的提交、镜像哈希与实际在线核数。

## 2. 宿主机测试与覆盖率

| 测量范围 | 执行结果 | 覆盖行 / 可计数行 | 行覆盖率 | 覆盖函数 / 函数总数 |
|---|---|---:|---:|---:|
| UT，`--lib` | 495/495 通过 | 11,393 / 12,964 | **87.88%** | 1,104 / 1,258 |
| 仅 IT，`--test '*'` | 250/251 通过 | 655 / 2,535 | **25.84%** | 78 / 288 |
| 混合，`--tests` | 495 项 UT 及 251 项 IT，共 1 项失败 | 11,399 / 12,964 | **87.93%** | 1,106 / 1,258 |

`make coverage-host` 通过默认 87% 行覆盖率门槛。仅 IT 统计到 7 个源文件，UT 与混合统计到 29 个。混合报告比 UT 多命中 6 行，都位于 `syscall_logic_shared.rs`。分母只包含宿主机插桩构建纳入统计的代码，已排除 `tests/host/src/lib.rs`。这些比例不表示 QEMU 裸机内核覆盖率。

**集成测试失败项**为 [handle_namespace_no_bypass_of_wrappers](https://github.com/ADTXL/SMROS/blob/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/tests/host/tests/hns_contracts.rs#L97)。它要求 `syscall.rs` 内出现的每个 `.slots` 都紧跟左括号。此次命中[审计结果的字段访问](../../src/syscall/syscall.rs#L5560)，对应 [CapSlotAudit.slots](../../src/kernel_objects/cap_arena.rs#L115) 的计数值。从该处代码看是文本匹配范围过宽，保留当时的失败结论，后续结果见[句柄槽访问检查复测](KNOWN_DEVIATIONS.md#hns-recheck)。这与运行时 VMO 和 Event 编号冲突分开跟踪。

`make it` 和 `make coverage-it` 都在该测试处提前退出。全量集成测试使用 `--no-fail-fast`，两轮均只有这一项失败。诊断报告使用 `--ignore-run-fail` 收集所有可用计数，该选项可能使报告命令成功退出，验收仍取原始测试结果。详见[单测日志][ut]、[集成日志][it]。

### 单测覆盖缺口

| 模块 | 命中 / 总行 | 行覆盖率 |
|---|---:|---:|
| `src/kernel_lowlevel` | 1,924 / 2,395 | 80.33% |
| `src/kernel_objects` | 613 / 677 | 90.55% |
| `src/syscall` | 5,825 / 6,489 | 89.77% |
| `src/user_level` | 2,818 / 3,187 | 88.42% |
| `tests/host` 中仍参与统计的文件 | 213 / 216 | 98.61% |

按未命中行数，优先复核 `ARM64/drivers.rs`（296 行）、`linux_task_logic_shared.rs`（194 行）和 `hermes_shell_logic_shared.rs`（167 行）。对照[逐文件统计][tsv]检查新增的未测路径，硬件相关分支另做 QEMU 或实机验证。

## 3. QEMU 的标准测试与独立启动

| 场景 | 条件 | 第一次 | 第二次 |
|---|---|---|---|
| ST | 四核，testsc、fuzzsc、Hermes 等 5 个串口标记 | 通过 | 通过 |
| SKT | 四核，默认脚本顺序 | 18/18 通过 | 18/18 通过 |
| P0-01 | 四核，进 Shell 后首条命令运行 n6_zx_smoke | 第 20 步失败，退出 1 | 第 20 步失败，退出 1 |
| P0-02 | 单核，固定 cpu0 | 800 轮，2.84 s | 800 轮，2.74 s |
| P0-02 | 四核，固定 cpu0 | 800 轮，2.80 s | 800 轮，2.79 s |
| P0-02 | 四核，轮询 rr | 90 s 超时，最后完成 S2 | 90 s 超时，最后完成 S2 |

单核组复用同一份四核配置镜像，仅将 QEMU 改成 1 个 vCPU，实际在线 1/4。固定放置组的 `cpus_mask=1` 来自 S1，不能证明 S3 的 CPU 覆盖。90 秒自脚本启动计时。现有日志只确定最后完成 S2，不能判断是哪条等待路径阻塞。

SKT 先运行其他命令，再执行对象测试，两轮均出现 `ZXSMOKE ok rounds=64`。冷启动直接运行则两轮都出现 `ZXSMOKE FAIL step=20`。两种次序都保留为回归条件。串口记录按场景和次数归档，重点对照 [SKT][skt]、[独立对象测试][zx] 和 [rr 压力测试][rr]。

## 4. 形式化验证与并发模型

| 检查 | 实测结果 |
|---|---|
| Verus 五组证明 | 系统调用 360、内核对象 296、底层 148、用户层 206、服务 145，合计 **1,155**，错误 0 |
| Verus 覆盖审计 | 通过，19 个标记为已证明的文件，113 条证明函数关联记录 |
| 变异验证 | 113 个函数的变异均被拒绝，豁免 0，空洞规范 0 |
| Futex | CBMC 6.11.0 覆盖 3/3 个目标，38 项断言失败 0。交错模型修复版探索 52 个状态，错误对照版找到 2 个丢失唤醒状态 |
| 信号唤醒 | 15 组 CBMC 预期结果匹配，herd7 7.58 的 11 组弱内存试验匹配。错误对照模型按预期产生反例 |

`make verus` 退出码 0，[完整运行日志][veruslog]最终报告 PASS。其 `files=171` 统计分类清单的所有条目，包含一条宏例外和两个 POSIX 目录规则。`make os-coverage` 只统计实际的 168 个 Rust 与汇编源码文件。两者均有 19 个文件标为已证明。

[证明汇总][verus]、[变异明细][mutation]、[Futex 日志][futex]和[信号模型日志][signal]保留了覆盖范围。Verus 的计数来自五份证明入口，不能外推为整个内核正确。现有等待模型也没有排除上表中的实际跨核超时。

## 5. 后续如何复测

1. 先运行 `make os-coverage` 查看本地报告时间。HTML 在 `target/coverage/{ut,it,it-only,host}/html/index.html` 及 `target/coverage/st/index.html`。该目录会随下次执行刷新，历史基线使用本页及证据目录。
2. 在独立检出目录按上表配置运行。使用项目本地工具时先 `source .tools/env.sh`，另确认 Verus、CBMC 和 herd7 已可用。各命令独立记录退出状态，遇到已知失败继续其余项目。
3. 保持 `make verus` 的变异测试与其他源码读取或构建隔离，它会临时修改证明入口再恢复。检查执行后源码无变化。

```bash
make ut
make it
./scripts/run-host-unit-tests.sh --test '*' --no-fail-fast
make coverage-host
make coverage-ut
make coverage-it
# 若集成测试失败，额外生成诊断报告
./scripts/run-host-coverage.sh it --ignore-run-fail

# 仅集成测试，单独的插桩缓存，避开内核 Cargo 配置
repo=$PWD
host=$(rustc -vV | sed -n 's/^host: //p')
(
  cd /
  CARGO_TARGET_DIR="$repo/target/llvm-cov/it-only" cargo llvm-cov \
    --manifest-path "$repo/tests/host/Cargo.toml" --target "$host" \
    --ignore-filename-regex '(^|/)tests/host/src/lib\.rs$' \
    --html --output-dir "$repo/target/coverage/it-only" --test '*' --ignore-run-fail
)
make cbmc-futex
make signal-wake-model
make verus
```

下列 Bash 命令为一次完整的系统测试轮次。使用新建目录避免复用磁盘。先确认构建成功，之后的每组命令独立执行。已知失败需保留当轮日志。

```bash
make build-test QEMU_SMP=4 SMROS_BUILD_JOBS=4
run_dir=$(mktemp -d)
for suite in st skt; do
  make "$suite" SMROS_HERMES_ISOLATED=1 SMOKE_QEMU_SMP=4 SMROS_ST_TIMEOUT=180 \
    FXFS_DISK="$run_dir/$suite.img" SMROS_ST_LOG="$run_dir/$suite.serial.log"
done
bash scripts/write-smoke-html-report.sh "$run_dir/skt.serial.log" "$run_dir/skt.html"

smros_baseline_probe() {
  QEMU_SMP="$2" FXFS_DISK="$run_dir/$1.img" SMROS_ST_LOG="$run_dir/$1.serial.log" \
  SMROS_ST_COMMANDS="$3" SMROS_ST_REQUIRED_PATTERNS="$4" SMROS_ST_TIMEOUT="$5" \
    bash scripts/smoke-qemu.sh
}
smros_baseline_probe zx-first 4 'run /shared/n6_zx_smoke.elf' 'ZXSMOKE ok rounds=64|exit code: 0 (success)' 40
for config in 1-cpu0 4-cpu0 4-rr; do
  commands=$(printf 'sched place %s\nrun /shared/n6_smp_stress.elf' "${config#*-}")
  seconds=40
  if [[ $config == 4-rr ]]; then seconds=90; fi
  smros_baseline_probe "$config" "${config%-*}" "$commands" 'SMPSTRESS ok|pipe_rounds=800|exit code: 0 (success)' "$seconds"
done
```

复测时先比较用例、分母、核数和启动顺序是否一致，再比较失败集、命中行及证明结果。通过本轮两次采样不代表满足 P0 的 100 次压力验收。下一次建立基线时另存记录，保留本轮失败样本。

[json]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/results.json
[tsv]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/coverage.tsv
[evidence]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/
[inputs]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/inputs.txt
[hashes]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/SHA256SUMS
[ut]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/ut.log.gz
[it]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/it-all.log.gz
[skt]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/skt-2.serial.log.gz
[zx]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/zx-first-2.serial.log.gz
[rr]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/rr4-2.serial.log.gz
[verus]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/make-verus-summary.txt
[mutation]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/verus-mutation-summary.txt
[futex]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/cbmc-futex.log.gz
[signal]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/signal-wake-model.log.gz
[veruslog]: ../../verification/evidence/c4f0f5a498cf0d53e87d6fd39a4b72f287e0f16e/baseline-20261229/verus.log.gz
