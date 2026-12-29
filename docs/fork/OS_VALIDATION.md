# 从句柄冲突学习测试、覆盖率与形式化证明

[开发路线](OS_ROADMAP.md) · [验证看板](OS_VERIFICATION.md) · [首份测试基线](OS_BASELINE.md) · [任务清单](roadmap/tasks.yml) · [证据格式](roadmap/evidence/README.md) · [第 11 课](../learning/11-kernel-objects.md#failure)

**一个已经证明的函数，为什么还能参与一次真实的系统故障？** 用 P0-01 做一次源码对照，再看开发时如何让用例与证明一起演进。本页是第 0.5 轮的方法说明，下面列出的验证目标需要随实现补齐。

## 1. 先看一个反例

[内核对象证明入口](../../verification/kernel_objects/src/lib.rs)中的 `verified_koid_step` 对照[共享分配逻辑](../../src/kernel_objects/cap_logic_shared.rs)。成功时返回输入值，范围在 `[0x80000000, 0xFFFFFFFF)`，越界时返回 `None`。这条结论描述一次调用。

用 `git show c4f0f5a:src/kernel_objects/compat.rs` 查看基线中的 `COMPAT_HANDLE_START`。当时它也是 `0x80000000`。两条路径单独看都能给出合法编号。VMO 与 Event 同时存活时，发布路径却可能把二者当成同一对象。转移 Event 后关闭 VMO 就可能失败。第 11 课记录了这次失败的 GDB 证据。

可以先在纸上列出下表。

| 操作 | 应保持的性质 | 怎样发现违反 |
|---|---|---|
| 建立 VMO，再建立 Event | 不同存活对象的内部身份不同 | 同时保留两者，分别读写 VMO、操作 Event |
| 通过 Channel 转移 Event | 发送方旧句柄失效，接收方权限不扩大 | 验证旧句柄失败、接收方权限以及 VMO 仍可用 |
| 两个线程关闭同一句柄 | 同一代句柄只有一次成功关闭 | 同步起跑，核对成功数与最终引用数 |
| 重用句柄槽 | 旧句柄不能指向新对象 | 保留旧值，在新对象创建后再次访问 |

要将第一行写成形式化性质，可以让模型维护一个存活对象集合。初始空集合满足唯一性。每次创建时证明新身份不在集合中，耗尽时拒绝分配。转移操作只能改变句柄归属，销毁时只删除最后一个引用对应的对象。分别证明这些操作保持唯一性，就能把单次分配的结论扩展到任意长度的合法操作序列。多个句柄可以合法引用同一个对象，不能要求每个句柄都指向不同对象。

还要检查证明是否调用了生产代码实际使用的共享逻辑。模型里假设的锁、原子性、硬件指令和调用前置条件，都要写入验收记录。P0-01 已将相关表接到[同一个分配器](../../src/kernel_objects/cap_ids.rs)。`verified_object_key_transition` 以任意一个小于当前计数器的旧编号为输入，证明新编号不同，且新旧编号都小于更新后的计数器。以空集合为起点，每次成功调用都保持这个性质。原子更新的线性化和所有调用方共用此计数器仍是前提。

[系统调用证明](../../verification/syscall/src/lib.rs)中的 `verified_hns_move_one` 组合已验证的查找、插入和关闭原语。成功时目标槽保存原值，源句柄失效，其他槽保持原值。在能力权限不变的前提下，传递同一能力不会扩大权限。生产代码中批量转移的非空循环、能力表更新及实际并发交错仍需独立验证。变异检查分别让计数器停留原值、跳过关闭发送方旧槽，确认这两种错误会违反后置条件。

## 2. 怎么看覆盖率

在仓库根目录运行 `make os-coverage`。这个命令只读取任务、源码分类及已有报告，不安装工具、不编译、不启动 QEMU。缺报告显示“暂无报告”，有报告时显示路径和文件时间。历史报告的时间不能确定它对应当前提交。

| 要回答的问题 | 生成命令与默认报告 | 口径 |
|---|---|---|
| 宿主单元测试执行过哪些代码行 | `make coverage-ut` → `target/coverage/ut/html/index.html` | cargo-llvm-cov 的 `--lib`，点击 HTML 中的源文件查看未命中行 |
| 宿主测试目标覆盖了哪些代码行 | `make coverage-it` → `target/coverage/it/html/index.html` | `--tests` 可能同时运行库单测，不能当成集成测试独有的贡献 |
| 宿主单测是否达到门槛 | `make coverage-host` → `target/coverage/host/html/index.html` | 仍为 `--lib`。脚本默认行覆盖率下限为 87%，不等于当前实测值 |
| QEMU 是否出现预期串口事件 | `make coverage-st` → `target/coverage/st/index.html` | 实际执行 `make skt`，按本次要求的串口标记统计，另存原始日志 |
| 系统调用专项测试是否通过 | `make st` | 单独的系统测试，检查 testsc、fuzzsc、Hermes 与提示符 |
| 裸机内核在 QEMU 中执行了多少行 | 当前没有此报告 | 需要为内核配置插桩和计数存储、导出数据并用同一构建的符号及覆盖映射解析 |

执行生成命令需要编译或运行测试。依赖见[测试说明](../TESTING.md#coverage-reports)。`make coverage` 包含 host 和 SKT，IT 单独生成。宿主报告排除了 `tests/host/src/lib.rs`，分母来自实际参与工具统计的宿主构建，不能外推到整个内核。

默认 SKT 包含 18 个标记，可用 `bash scripts/smoke-qemu.sh --print-required-patterns` 查看。里程碑统计只数出现过的标记，超时、致命日志和退出结果仍要看运行状态。SKT 失败时 `make coverage-st` 可能尚未刷新 HTML，可用以下命令从本轮日志单独生成诊断页。自定义了标记时，传入与运行时一致的 `SMROS_ST_REQUIRED_PATTERNS`。

```sh
bash scripts/write-smoke-html-report.sh target/coverage/st/smros-smoke-qemu.log target/coverage/st/diagnostic.html
```

## 3. 证明与模型检查怎么读

| 工具 | 入口 | 应检查的证据 |
|---|---|---|
| Verus | `make verus-kernel-objects` 等分模块入口 | 目标函数、前置条件、后置条件、生产逻辑与模型的对应关系 |
| 证明覆盖审计 | `make verus-coverage` | [文件分类](../VERUS_COVERAGE.md)、共享宏及最新证明日志是否一致 |
| 变异验证 | `make verus-mutation` | 故意破坏相关逻辑后，证明是否因预期性质而失败 |
| CBMC | `make cbmc-futex` | 记录循环展开和线程边界，核对修复模型及丢失唤醒反例 |
| CBMC 和 herd7 | `make signal-wake-model` | [信号模型](../../verification/signal/README.md)中的有界交错、ARM64 弱内存结果与错误对照组 |

`make verus` 运行五组证明、覆盖审计及变异等检查。现有 [CI](CI_ARM64.md) 的 Verus 任务与路线证据检查分开运行。`make verify` 组合 `test`、SKT、Verus、Futex 和信号模型。提交验收时分别核实需要的项目实际运行过，勿用一个总命令的名称替代具体用例或性质。

`make os-coverage` 只统计分类表中 `src/` 文件的标签。一个“已证明”标签有其共享逻辑范围，文件数量不能换算成内核正确率。汇编入口、TLBI 和设备寄存器等可信边界需要实际执行实验。CBMC 的结论受模型与展开范围限制。信号模型也不能自动证明管道协议，任务需要新模型时先补模型和反例，再记录结果。

## 4. 每次开发怎样同步

1. 用 `make os-task ID=P0-01` 阅读六类要求。任务中的文件是起点，已有测试入口不代表对应性质已经覆盖。增加实现文件、测试、共享宏、证明入口或 litmus 用例时，同步补充 `sources` 和相应 `verification.*.files`。
2. 新功能列出正常、边界、错误回滚及适用的并发场景。修复 Bug 先记录旧版本的失败，复用同一用例检查修复后行为，保留为回归用例。涉及模型时补一个能暴露原错误的对照。
3. 根据改动选择工具，核对源码、命令、平台、镜像和输出。涉及跨核发布或唤醒协议时重新评估并发模型。只有形式化证明和并发模型允许说明理由后标记为不适用。
4. 按[证据格式](roadmap/evidence/README.md)记录本轮部分结果或最终验收。源码、用例、证明、依赖文档及前置任务关联文件变化时，旧的通过结果按待复验计算。新增尚未登记的文件需要在评审时补齐。
5. 执行 `make os-update os-check learning-check`，修改工具时再执行 `make os-test`。CI 校验清单、证据格式、文件关联及两份看板的一致性，不会执行记录里填写的命令。

## 5. 第 0.5 轮交付索引

| 编号 | 可核对的交付 |
|---|---|
| V-01 | 本文第 2、3 节盘点工具和测量边界，`make os-coverage` 查看本地报告 |
| V-02、V-03 | [24 项任务的验证计划和文件依赖](roadmap/tasks.yml) |
| V-04 | [自动生成的验证看板](OS_VERIFICATION.md) |
| V-05、V-06 | [检查器](../../scripts/check-os-roadmap.py)、[回归用例](../../scripts/test-os-roadmap.py)和 CI 证据校验 |
| V-07、V-08 | [协作约定](../../AGENTS.md)与本文的句柄冲突学习案例 |
