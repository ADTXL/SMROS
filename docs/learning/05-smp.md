---
title: 多核调度、跨核通知与线程迁移
chapter: "05"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: c854693
verified_platform: QEMU 8.2.2 / virt GICv4 / Cortex-A710 / 4 vCPU / 2 GiB / c854693-dirty（镜像标识见实验记录）
status: verified
---

# 第 05 课　多核调度、跨核通知与线程迁移

[学习首页](README.md) · [上一课　从定时器中断到线程抢占](04-irq-preemption.md) · [直接做 GDB 实验](#lab)

**每个 CPU 自己执行上下文切换。** 在 SMROS 里，一个 CPU 可以通过中断提醒另一个 CPU 重新调度。多个 CPU 共同选线程时，用全局调度锁保护选择过程，用 `on_cpu` 保护旧线程尚未保存完的现场。

先看一条看似矛盾的 GDB 记录。

```text
cpu=2 T3 -> T6 old.state=1 on_cpu=1 off=0x3b4 current=6
```

CPU2 正要从 T3 切到 T6。调度器已把 T3 标成 `Ready`，本核当前线程也已改成 T6。**此刻 CPU1 能拿走 T3 吗？** 如果只看 `Ready` 就去恢复 T3，可能读到上一次留下的栈指针。我们会跟到 CPU1 真正接手 T3 的那条指令。

## 1. 先确认有几个 CPU 在工作

SMP（Symmetric Multi-Processing，对称多处理）允许多个 CPU 共享内存、执行同一份内核代码。每个 CPU 都有自己的寄存器、栈和中断状态。一个核执行 Shell 时，其他核可以同时运行工作线程，或用 `wfi` 等待中断。

按[学习首页](README.md)的四核快照配置启动 QEMU。在新启动的 SMROS Shell 里依次执行这三条命令。最后一条会清理名为 `smp` 的旧测试线程，建议在专用实验环境运行。

```text
smp stat
ipi ping 1 8
smp -cores 0 -round 64
```

本次输出如下，省略了提示符。

```text
smp stat cpu=0 online=1
smp stat cpu=1 online=1
smp stat cpu=2 online=1
smp stat cpu=3 online=1
ipi ping cpu=1 sent=8 recv=8 lost=0
smp cores=4 round=64 threads=8 violations=0 result=PASS
```

| 命令 | 能验证什么 | 怎样读结果 |
| --- | --- | --- |
| [smp stat](../../src/user_level/services/user_shell.rs#L13801 "fn:cmd_smp") | 内核记录的在线数量 | 按 `0..online` 打印连续编号。要确认每核真正执行了代码，还可以查看后面的每核寄存器和断点 |
| [ipi ping](../../src/user_level/services/user_shell.rs#L13930 "fn:cmd_ipi") | 目标核的接收计数是否增加 | 每发一次，等待接收计数达到预期或超时。计数按目标核累计，其他来源也能增加它。`recv` 不统计线程切换次数 |
| [smp 压力测试](../../src/user_level/services/user_shell.rs#L13842 "fn:run_smp_test") | 工作线程受检查的代码段有没有出现重复占用 | `-cores 0` 取在线核数，本次创建 8 个未绑核线程，每个做 64 轮。`-cores` 影响线程数，不限制它们只能跑在哪些核上 |

### 四核在线，程序就一定在四核上运行吗？

用[冷启动回归](../fork/CI_ARM64.md#p0-06-冷启动回归)对照 `1-cpu0`、`4-cpu0` 和 `4-rr`。前两组只改变 QEMU 提供的核数，后两组只改变 EL0 线程放置方式。[sched place](../../src/user_level/services/user_shell.rs#L13305 "fn:cmd_sched") 决定新建 EL0 线程的放置方式。`sched set rr` 改变调度策略，不能替代这个命令。

四核固定放置时，`Online CPUs: 4/4` 和 `cpus_mask=1` 可以同时成立。前者表示四核在线，后者表示 S1 的让出 CPU 测试只采样到 CPU0。S3 的管道收发使用另一批线程，不能用 S1 的掩码证明 S3 跨核运行。

若日志停在 `SMPSTRESS S2 ok`，先看超时前的串口，再看 [ps](../../src/user_level/services/user_shell.rs#L11659 "fn:cmd_ps") 和 [sched stat](../../src/user_level/services/user_shell.rs#L13434 "fn:cmd_sched_stat")。即使副核仍收到定时器中断，也可能有线程一直处于 `Blocked`。这时需要追踪每对管道的进度、读写等待和父线程的 join 才能判断原因。

### 从 CPU0 到四核在线

串口曾打印 `[SMP] Hardware-online CPUs: 4/8`。分母是这份镜像的 [MAX_CPUS](../../src/kernel_lowlevel/ARM64/smp.rs#L13 "const:MAX_CPUS")，分子是在线数量。QEMU 只提供了四个核，四个都上线了。

1. CPU0 在 [kernel_main](../../src/main.rs#L587 "fn:kernel_main") 里调用 [boot_all_cpus](../../src/kernel_lowlevel/ARM64/smp.rs#L440 "fn:boot_all_cpus")，按平台提供的核数和编译上限取较小值。
2. [boot_secondary_cpu](../../src/kernel_lowlevel/ARM64/smp.rs#L339 "fn:boot_secondary_cpu") 先发布 `Booting`，再通过 PSCI 的 `CPU_ON` 请求启动目标核，传入入口地址和该核的栈顶。为什么先写 `Booting`？副核可能在这次调用返回前就已经把自己标成了 `Online`。
3. 副核在 [secondary_entry](../../src/kernel_lowlevel/ARM64/boot.rs#L153 "asm:secondary_entry") 用 `x0` 建栈。如果从 EL2 进入，就配置好返回现场，降到 EL1h。随后 [secondary_cpu_entry](../../src/kernel_lowlevel/ARM64/smp.rs#L579 "fn:secondary_cpu_entry") 启用启动页表、绑定每核数据、设置异常向量，初始化本核中断接口和定时器。
4. 本版 [SECONDARY_SCHED_ENABLED](../../src/kernel_lowlevel/ARM64/smp.rs#L20 "const:SECONDARY_SCHED_ENABLED") 为真。副核进入 [start_first_thread_for_cpu](../../src/kernel_objects/scheduler.rs#L3039 "fn:start_first_thread_for_cpu")，登记在线，进入空闲循环。IRQ 返回前能检查抢占，`wfi` 返回后循环也会调用 `schedule_on_cpu`。用调用栈可以区分这两处入口。

## 2. 四个核执行同一行代码，怎样知道“我是谁”？

看 `current_thread` 时，先问它属于哪个核。SMROS 里有两类数据。

| 作用范围 | 代表数据 | 需要解决的问题 |
| --- | --- | --- |
| 每核一份 | [CpuLocal](../../src/kernel_lowlevel/cpu_local.rs#L13 "struct:CpuLocal") 中的 `cpu_id`、`current_thread`、`need_resched` 和定时器比较值 | 本核当前是谁，有没有重新调度请求 |
| 各核共享 | [Scheduler](../../src/kernel_objects/scheduler.rs#L323 "struct:Scheduler") 中的线程表、就绪位图、调度策略，以及 `SCHED_LOCK` | 哪些线程已经就绪，哪个 CPU 有资格接手 |

[install](../../src/kernel_lowlevel/cpu_local.rs#L52 "fn:install") 为每个 CPU 填好自己的槽位，[bind_cpu_local](../../src/kernel_lowlevel/ARM64/cpu.rs#L322 "fn:bind_cpu_local") 把槽位地址写入本核的 `TPIDR_EL1`。[here](../../src/kernel_lowlevel/cpu_local.rs#L60 "fn:here") 检查这个地址是否指向表中的有效槽位，必要时按 CPU 编号查表。

在实验 A 的同一次暂停中，四个虚拟 CPU 的寄存器值如下。

| QEMU CPU | GDB 线程号 | `TPIDR_EL1` |
| --- | --- | --- |
| CPU0 | 1 | `0x4a1f7480` |
| CPU1 | 2 | `0x4a1f74c0` |
| CPU2 | 3 | `0x4a1f7500` |
| CPU3 | 4 | `0x4a1f7540` |

相邻槽位差 `0x40`，符合本版 `#[repr(C, align(64))]` 的布局。每核数据也在共享内存里，其他核可以按下标访问。寄存器让各核能快速找到自己的那一份。

多个核都显示 T0 也不一定有问题。T0 是空闲标记。CPU0 用自己的空闲 TCB，副核通过 [secondary_idle_tcb](../../src/kernel_objects/scheduler.rs#L145 "fn:secondary_idle_tcb") 保存各自的空闲现场。

## 3. CPU1 唤醒只能在 CPU0 运行的线程，谁来切换？

接着上一课的问题。假设 T7 已阻塞，`cpu_affinity=Some(0)`、`current_cpu=Some(0)`，CPU1 上的线程成功唤醒它。下图是按源码推演的路径。实验 A 单独验证相反方向的通知，实验 B 观察未绑核线程迁移。

```text
CPU1                                       CPU0
wake_step(T7)
  持调度锁，把 T7 改为 Ready
  更新就绪位图
  send_resched_ipi(0) ──── SGI 0 ────────→ irq_handler_sp
  退出临界区                                 ACK → handle_resched_sgi
                                             need_resched = 1 → EOI
                                             check_preemption
                                             取走标志，进入 schedule_on_cpu(0)
                                             持调度锁，按当前条件选线程
                                             若选中 T7，在 CPU0 恢复 T7 的现场
```

**IPI**（Inter-Processor Interrupt）是处理器间中断。**SGI**（Software Generated Interrupt）是这里使用的 GIC 软件生成中断。发出通知时只指定目标和中断号，T7 的状态和优先级已在共享内存中。若 CPU0 先到了调度锁，它需要等 CPU1 放锁。等 CPU0 真正选择时，就绪线程集合可能又变了。

### 同样是通知，发送前做的事有区别

| 来源 | 怎样确定目标 | 谁置位 `need_resched` |
| --- | --- | --- |
| [wake_step](../../src/kernel_objects/scheduler.rs#L1176 "fn:wake_step") 成功把阻塞线程变为就绪 | 本版取 TCB 的 `current_cpu`，缺省为 CPU0。目标不同于本核且 [remote_wake_sends_ipi](../../src/kernel_objects/scheduler.rs#L33 "fn:remote_wake_sends_ipi") 为真时发送 | 这条路径直接发 IPI，由接收核置位。只投递唤醒令牌的分支不走这里 |
| 新线程就绪时的 [kick_ready_thread](../../src/kernel_objects/scheduler.rs#L1889 "fn:kick_ready_thread") | 绑核时通知指定的远端核，未绑核时扫描其他核，找首个当前 ID 为 T0 的槽位 | [request_cpu_resched](../../src/kernel_objects/scheduler.rs#L2879 "fn:request_cpu_resched") 先写目标核标志再发 IPI，接收端还会置位 |
| Shell 的 `ipi ping` | 参数直接指定目标核 | 直接发 IPI，接收核置位，不额外创建就绪线程 |

要分清 [TCB](../../src/kernel_lowlevel/ARM64/thread.rs#L203 "struct:ThreadControlBlock") 的三个字段。`cpu_affinity` 限制允许在哪些核运行，`current_cpu` 记录调度位置等信息，离开 CPU 后也可能保留旧值。判断旧现场能否接手，还要检查 `on_cpu`。

### 跟着一次真实的 SGI 走

在本次四核配置上，[发送函数](../../src/kernel_lowlevel/ARM64/interrupt.rs#L455 "fn:send_resched_ipi") 使用 [SGI_RESCHED](../../src/kernel_lowlevel/ARM64/interrupt.rs#L28 "const:SGI_RESCHED")，值为 0。[gic_sgi1r](../../src/kernel_lowlevel/lowlevel_logic.rs#L194 "fn:gic_sgi1r") 读取目标 MPIDR 的低四位，按[编码公式](../../src/kernel_lowlevel/lowlevel_logic_shared.rs#L652 "line:macro_rules! smros_ll_gic_sgi1r_body {")生成目标位图。本机发给 CPU1 时，位图为 `1 << 1 = 0x2`，发给 CPU0 时为 `0x1`。这套计算依赖本平台的 CPU 编号和拓扑。

[send_sgi](../../src/kernel_lowlevel/ARM64/interrupt.rs#L427 "fn:send_sgi") 在写 `ICC_SGI1R_EL1` 前执行 `dsb ishst`，让先前的共享存储按要求完成。CPU1 仍走[第四课](04-irq-preemption.md)的向量入口。这次 [irq_interrupt_handler](../../src/main.rs#L852 "fn:irq_interrupt_handler") 读到 INTID 0，走 SGI 分支，跳过定时器计时。

| CPU1 断点 | 这次看到的值 |
| --- | --- |
| GIC 确认返回 | `x0=0`，本核 `need_resched=0` |
| [handle_resched_sgi](../../src/kernel_lowlevel/ARM64/interrupt.rs#L463 "fn:handle_resched_sgi") 后，写 EOI 前 | `x8=0`，本核 `need_resched=1` |
| [take_need_resched](../../src/kernel_lowlevel/cpu_local.rs#L141 "fn:take_need_resched") 完成原子交换后 | 旧值 `w9=1`，内存变回 0 |
| `schedule_on_cpu` 入口 | `x0=1`，回溯有 `irq_handler_sp` |
| 同一返回地址的 `eret` 前 | 普通 `context_switch` 计数为 0，本核仍是 T0 |

[check_preemption](../../src/main.rs#L936 "fn:check_preemption") 在 `kernel_dispatch_active()` 为真时会提前返回。本次通过了这个检查，取到 1 后直接请求调度。这个标志只表示有工作要检查，重复写 1 也只留下一个 1。**收到一次 IPI、进入一次调度器、切换一次线程，是三件可以分开观察的事。**

## 4. 两个核同时看中 T3，谁能运行它？

先把问题拆成两个时刻。**选线程时**，两个核可能都想取同一个候选。**切出线程时**，另一个核可能过早读取尚未保存完的现场。SMROS 分别在这两处做了处理。

### 选线程时，谁能改共享状态？

[schedule_on_cpu](../../src/kernel_objects/scheduler.rs#L2895 "fn:schedule_on_cpu") 先比较参数和实际执行的 CPU。若目标是别的核，它请求远端重新调度，然后返回。实际在本核选线程时，它先屏蔽本地中断，再进入调度临界区。

| 机制 | 保护范围 | 换成只有这一项会怎样 |
| --- | --- | --- |
| 屏蔽本核 IRQ | 防止本核在持锁期间被 IRQ 打断后重入同一把锁 | CPU1 仍能同时访问 CPU2 正在修改的线程表 |
| [全局调度锁](../../src/kernel_objects/scheduler.rs#L89 "fn:lock_global") | 各核通过原子比较交换竞争同一把锁，串行修改调度状态 | 若允许同核 IRQ 重入，处理程序可能一直等待被它打断的持锁代码放锁 |

虽然有个函数叫 [lock_cpu](../../src/kernel_objects/scheduler.rs#L113 "fn:lock_cpu")，这一版它直接调用 `lock_global()`。四个核可以并行执行各自的线程，进入这段选线程的临界区时才需要排队。

以默认 RR 策略为例，[pick_round_robin](../../src/kernel_objects/scheduler.rs#L2143 "fn:pick_round_robin") 按优先级和扫描顺序找候选，[candidate_can_run](../../src/kernel_objects/scheduler.rs#L2083 "fn:candidate_can_run") 还要检查下面这些条件。

<!-- source: src/kernel_objects/scheduler_logic_shared.rs -->
```rust
$ready && !$on_cpu && $affinity_ok && !$is_local_current
```

这里的 `$ready` 已通过[普通线程检查](../../src/kernel_objects/object_logic_shared.rs#L204 "line:macro_rules! smros_ko_scheduler_can_run_body {")，排除了空闲线程、本核当前线程和非 Ready 线程。`$affinity_ok` 则检查[绑核约束](../../src/kernel_objects/scheduler_logic_shared.rs#L36 "line:macro_rules! smros_sched_task_allowed_on_cpu_body {")。

如果 CPU2 先拿到锁并选中 T6，它在放锁前就把 T6 设为 `Running`、清就绪位、记录目标核并置 `on_cpu=1`。CPU1 随后拿锁时，T6 已经不符合候选条件。

### 切出线程时，为什么还需要 on_cpu？

回到开头的 CPU2。T6 已被选定，但 T3 的寄存器仍在 CPU2 中。假设 CPU2 把 T3 改为 `Ready` 后就允许其他核恢复它，会出现什么问题？

```text
CPU2                                         CPU1
持锁选中 T6
将 T3 改为 Ready，T3.on_cpu 仍为 1
本核 current_thread 改成 T6，放锁
                                             现在可以拿到调度锁
进入 context_switch，开始保存 T3             看到 T3.on_cpu 为 1，跳过 T3
保存 T3 的 SP、PC 和其他寄存器
stlr wzr, [x2]，T3.on_cpu 变成 0
                                             下次选线程时，若其他条件满足
                                             可在锁内选中 T3，置 on_cpu 为 1
恢复 T6                                      恢复 T3
```

图中 CPU1 在保存途中扫描是为了说明潜在竞争。实验抓到了释放前后和接手时的状态，没有要求 CPU1 恰好在中间扫描一次。

调度锁在进入 [context_switch](../../src/kernel_lowlevel/ARM64/context_switch.S#L34 "asm:context_switch") **之前**就已释放。此时 `x0` 是旧 TCB，`x1` 是新 TCB，`x2` 指向旧 TCB 的 `on_cpu`。对照[第二课](02-thread-context.md)再看这几条指令。

<!-- excerpt: src/kernel_lowlevel/ARM64/context_switch.S -->
```asm
    mov     x17, sp
    str     x17, [x16, #0xF8]
    str     x30, [x16, #0x100]
    // 省略其余系统寄存器和 SIMD 保存
    stp     q30, q31, [x16, #0x330]
    cbz     x2, 1f
    stlr    wzr, [x2]
1:
    add     x16, x1, #0x10
```

`stlr` 用 Release 语义写入 0。另一核在候选检查时用 Acquire 语义读取 `on_cpu`。当它读到这次发布的 0，后续恢复就可以看到清零之前保存的现场。这里既要等到保存完成，也要让另一个核按正确顺序看到数据。

### 实测一次 CPU2 → CPU1 的迁移

| 断点 | T3 状态 | 当时能确认的事 |
| --- | --- | --- |
| CPU2 进入 `context_switch` | `Ready`，`on_cpu=1` | 本核 `current_thread=6`，T6 已是 `Running` 且 `on_cpu=1` |
| CPU2 即将执行 `stlr` | `on_cpu=1` | T3 保存的 SP 等于当前 SP，保存的 PC 等于 `x30` |
| 单步执行 `stlr` 后 | `on_cpu=0` | T3 的旧现场已保存完，具备再次被选择的条件 |
| CPU1 进入 `context_switch` | `Running`，`on_cpu=1` | `x1` 与刚才 CPU2 的 `x0` 指向同一个 TCB |
| CPU1 执行 `br x16` | 本核当前线程为 T3 | SP 与 CPU2 保存的值相等，跳到保存的 `0x4027f23c`，位于 `schedule_on_cpu` 内 |

因此，`on_cpu=1` 也可能表示即将恢复或尚未保存完。切换途中两个 TCB 可以同时为 1。判断是否重复执行，应追踪**同一个线程**在各核上的现场。

## 5. 怎样理解 violations=0？

[测试线程 smp_worker](../../src/user_level/services/user_shell.rs#L13859 "fn:smp_worker") 给每个线程 ID 分配一个检测槽位。每轮先用原子交换把槽位置为 `CPU 编号 + 1`，保留 0 表示无人占用。若读出的旧值非零，累加一次 `violations`。短暂自旋后清零，再主动让出 CPU。

一个线程本轮在 CPU2、下一轮在 CPU1，只要两次占用没有重叠，就不会计为违规。测试中的 `SMP_OWNERS` 只是检测工具，调度器自己用的是 TCB 的 `on_cpu`。

本次 8 个线程共完成 512 轮，检查区间内未检测到重叠。`PASS` 还要求创建数大于零、已完成数达到实际创建数。它不保证每个核都运行过每个线程，也不能证明任何时序下都没有并发问题。命令输出中的 `threads` 需要单独核对。

<a id="lab"></a>

## 6. 动手复现

### 6.1 先核对版本和断点

本课复用已有镜像，串口标识为 `c854693-dirty`。页首的实测提交记录基线，工作区的 `src/` 与该提交一致。以下 SHA-256 和地址只对应这组文件。

```text
a1d10dd50b5c8add873ee978b7e016a341793b3716e3115f8686dbf7976ef5cd  kernel8.img
a7577b661a71b95ac6479b99cfafdfb6f70167f860ad5f2d5b9b971052319160  target/aarch64-unknown-none/release/smros
```

在仓库根目录执行下面的核对命令。

```bash
elf=target/aarch64-unknown-none/release/smros
sha256sum kernel8.img "$elf"
nm "$elf" | grep -E 'send_resched_ipi|schedule_on_cpu|smp_worker|end_of_interrupt'
gdb-multiarch -nx -batch "$elf" \
    -ex 'x/3i 0x402641d0' -ex 'x/i (irq_interrupt_handler+28)' \
    -ex 'x/i 0x40264090' -ex 'x/i (check_preemption+96)' \
    -ex 'x/i (irq_handler_sp+304)' -ex 'x/i (context_switch+176)' \
    -ex 'x/i (context_switch+356)'
```

| 位置 | 本镜像的定位依据 |
| --- | --- |
| `0x402641d4` | `send_resched_ipi` 内的 `msr icc_sgi1r_el1, x8`，前后是 `dsb ishst` 和 `isb` |
| `irq_interrupt_handler+28`、`0x40264090` | ACK 返回后的 `cmp w0, #0x3ff` 和写 `icc_eoir1_el1` 的 `msr` |
| `check_preemption+96`、`0x4027e7bc`、`irq_handler_sp+304` | 原子交换后的 `cbz w9`、`schedule_on_cpu` 入口和 `eret` |
| `0x402b839c` | `run_smp_test` 内的 `smp_worker` 入口 |
| `context_switch+176`、`context_switch+356` | `stlr wzr, [x2]` 和 `br x16` |

换镜像后需要对照符号、反汇编和数据布局重新定位。偏移中带 `0x` 的是十六进制，其余是十进制。断点会让其他核也暂停，影响时序，不能用这组实验测量跨核延迟。

每组实验从一次全新的启动开始。在终端 A 定义[学习首页](README.md)的 Bash 函数后执行下面这行，等待调试器连接。

```bash
run_smros_lesson -S -gdb tcp:127.0.0.1:1234
```

终端 B 在仓库根目录启动 GDB。

```bash
gdb-multiarch -nx target/aarch64-unknown-none/release/smros
```

每次实验结束，等终端 A 打印结果后按 **Ctrl+A**，松开后按 **X** 退出 QEMU。如果未命中目标断点且测试已经结束，可在 GDB 按 **Ctrl+C**，执行 `detach` 和 `quit`，核对镜像后重新开始。

### 6.2 实验 A　让 CPU0 发一次 IPI，观察 CPU1

先在终端 B 运行第一段。确认 `info threads` 中的 1 和 2 对应 CPU0 和 CPU1，若不同要替换后续的 GDB 线程号。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
info threads
tbreak *0x402641d4 thread 1 if $x8 == 2
continue
```

等终端 A 显示 Shell 提示符，输入 `ipi ping 1 1`。GDB 停下后，先确认发送者的调用栈包含 `cmd_ipi`，`x8` 为 `0x2`。随后切到 CPU1，读取 `CpuLocal` 中偏移 0 的 CPU 编号、偏移 8 的当前线程 ID、偏移 48 的标志位。

```gdb
x/i $pc
bt 2
p/x $x8
thread apply all info registers TPIDR_EL1
thread 2
set $local = $TPIDR_EL1
p/d *(unsigned int *)$local
p/d *(unsigned long *)($local+8)
set $flag = (unsigned int *)($local+48)
p/d *$flag
```

`thread 2` 只改变 GDB 正在查看的核。下面的 `continue` 会让所有核继续运行。等 CPU1 确认 INTID 0，沿着 EOI、取标志、进入调度器这三步核对第 3 节的表格。不要额外读有确认副作用的 `ICC_IAR1_EL1`。

```gdb
tbreak *(irq_interrupt_handler+28) thread 2 if $x0 == 0
continue
p/d $x0
set $resume = $ELR_EL1
p/d *$flag
tbreak *0x40264090 thread 2
continue
p/d $x8
p/d *$flag
tbreak *(check_preemption+96) thread 2
continue
p/d $x9
p/d *$flag
tbreak *0x4027e7bc thread 2
continue
p/d $x0
bt 3
```

最后从调度器入口数到本次异常返回前。本次 `$switches` 和当前线程 ID 都为 0，说明 CPU1 调用过调度器，仍然继续空闲。

```gdb
set $switches = 0
break *context_switch thread 2
commands
  silent
  set $switches = $switches+1
  continue
end
tbreak *(irq_handler_sp+304) thread 2 if $ELR_EL1 == $resume
continue
p/d $switches
p/d *(unsigned long *)($local+8)
detach
quit
```

若单步时 Shell 显示超时或计数不符，另开一次不挂调试器的实验，核对 `ipi ping 1 8` 的输出。命令有等待期限，调试期间应分别检查发送指令、ACK 和接收端标志。

### 6.3 实验 B　盯住一个 TCB，跟到它下一次恢复

重新启动 QEMU 和 GDB。终端 B 先下条件断点，筛出正以 `Ready` 状态切出的测试线程。这里对照本镜像的 [ThreadControlBlock](../../src/kernel_lowlevel/ARM64/thread.rs#L203 "struct:ThreadControlBlock") 和 [ThreadState](../../src/kernel_lowlevel/ARM64/thread.rs#L33 "enum:ThreadState")，TCB 开头是 ID，`+8` 是状态字节，`+0x370` 是入口函数指针。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *context_switch if *(unsigned long *)$x0 >= 2 && *(unsigned long *)($x0+0x370) == 0x402b839c && *(unsigned char *)($x0+8) == 1
continue
```

终端 A 显示 Shell 后输入 `smp -cores 0 -round 64`。GDB 停住后记录旧线程地址，并直接用 `x2 - x0` 求出 `on_cpu` 偏移。先预测新旧线程的 `on_cpu` 值，再看输出。

```gdb
set $prev = $x0
set $next = $x1
set $old = (unsigned int *)$x2
set $off = $x2-$x0
set $src = *(unsigned int *)$TPIDR_EL1
set $tid = *(unsigned long *)$prev
printf "cpu=%u T%lu -> T%lu old.state=%u on_cpu=%u off=%#lx current=%lu\n", $src,$tid,*(unsigned long *)$next,*(unsigned char *)($prev+8),*$old,$off,*(unsigned long *)($TPIDR_EL1+8)
p/d *(unsigned int *)($next+$off)
p/d *(unsigned char *)($next+8)
```

本次旧线程 T3，状态为 1，新线程 T6，状态为 2。两者 `on_cpu` 都是 1。接着停在旧线程的 `stlr` 前，核对保存的 SP、PC，再单步看标志是否从 1 变成 0。

```gdb
tbreak *(context_switch+176) if $x0 == $prev
continue
x/i $pc
set $saved_sp = *(unsigned long *)($prev+0x108)
set $saved_pc = *(unsigned long *)($prev+0x110)
p $saved_sp == $sp
p $saved_pc == $x30
p/d *$old
si
p/d *$old
```

最后让**所有核**竞争。下一次以这个 TCB 为目标时断住，核对恢复后的栈和返回地址。这里故意不限定 CPU，若同一个核再次选中它，现场恢复同样能验证，想观察跨核迁移可以再跑一轮。

```gdb
tbreak *context_switch if $x1 == $prev
continue
printf "cpu=%u incoming=T%lu state=%u on_cpu=%u\n", *(unsigned int *)$TPIDR_EL1,*(unsigned long *)$x1,*(unsigned char *)($x1+8),*$old
tbreak *(context_switch+356) if $x1 == $prev
continue
x/i $pc
p $sp == $saved_sp && $x16 == $saved_pc
si
p $pc == $saved_pc
p/d *(unsigned int *)$TPIDR_EL1
p/d *(unsigned long *)($TPIDR_EL1+8)
detach
quit
```

本次两条 `printf` 的输出如下。执行 `br x16` 前后的两项比较都为真，最后两条 `p/d` 依次读到 1 和 3，表明 CPU1 已经在 T3 的栈上继续执行。终端 A 最终报告 `threads=8 violations=0 result=PASS`。

```text
cpu=2 T3 -> T6 old.state=1 on_cpu=1 off=0x3b4 current=6
cpu=1 incoming=T3 state=2 on_cpu=1
```

## 7. 用三个问题自测

1. **CPU1 把 T7 唤醒后，能直接在 CPU1 上替 CPU0 切换寄存器吗？** 不能。CPU1 发布就绪状态并通知目标核，CPU0 自己选择线程、保存和恢复寄存器。
2. **CPU2 屏蔽了 IRQ，CPU1 还能改线程表吗？** 可以。本地屏蔽只影响 CPU2，跨核访问共享数据需要共同遵守的同步机制。
3. **如果把清零 `on_cpu` 提前到释放调度锁之前，会发生什么？** 另一核可能在拿到锁后立即选中 T3，而 CPU2 尚未把新 SP 和 PC 写入 TCB。即使两次选线程没有同时持锁，也可能恢复到过期的现场。

**[下一课　物理内存管理、页帧与线程栈](06-physical-memory.md)**　T3 从 CPU2 迁到 CPU1，栈指针还是同一个值。这块栈内存是从哪里分配的？线程退出时，什么时候才能安全地把它交还给内存分配器？第六课从这个问题进入物理内存管理。
