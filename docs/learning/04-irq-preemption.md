---
title: 从定时器中断到线程抢占
chapter: "04"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: c854693
verified_platform: QEMU 8.2.2 / virt GICv4 / Cortex-A710 / 4 vCPU / 2 GiB / c854693-dirty（镜像标识见实验记录）
status: verified
---

# 第 04 课　从定时器中断到线程抢占

[学习首页](README.md) · [上一课　调度器怎样选出下一个线程](03-scheduler.md) · [直接做 GDB 实验](#lab)

**定时器到期给了内核一次检查调度条件的机会。是否切换线程，还要看当时的调度条件。** 这次我们在 CPU0 上抓到了两次物理定时器中断，两次读出的中断号（INTID）都是 30，结果却不同。

| 观测点 | 实验 A，Shell 启动期间 | 实验 B，执行 `sched sample 5` |
| --- | --- | --- |
| GIC 确认的 INTID | 30 | 30 |
| 写给 `ICC_EOIR1_EL1` 的值 | 30 | 30 |
| 进入 `check_preemption` 后 | 原线程继续执行 | T2 被 T6 抢占 |
| 恢复原线程时 | 从异常现场直接返回 | 先恢复 T2 的调度现场，再从异常现场返回 |

实验 B 最值得注意的数值是 **时间片从 10 减到 9**。T2 还有 9 个 tick，为什么 CPU 已经切给了 T6？我们从中断源开始追。

## 1. 定时器到期，谁通知 CPU？

一次 IRQ 需要定时器、GIC 和 CPU 三处配合。这里跟踪的是 QEMU `virt` 平台上的 ARM 物理定时器。

```text
CNTPCT_EL0 达到 CNTP_CVAL_EL0
    ↓  定时器已启用，输出未被屏蔽
本核的定时器 PPI，INTID 30
    ↓  GIC 使能、分组和优先级允许递送
CPU 接受 IRQ
    ↓  本次中断发生在 EL1h，路由到 EL1
VBAR_EL1 + 0x280 → irq_handler_sp
```

### 定时器负责产生中断请求

[定时器初始化](../../src/kernel_lowlevel/ARM64/timer.rs#L136 "fn:init")读取计数频率，计算周期，把下一次比较值写入 `CNTP_CVAL_EL0`，再打开定时器。本次读到 `CNTFRQ_EL0 = 62,500,000 Hz`。它表示系统计数器的频率，不能据此推断 CPU 主频。

| 量 | 算法或实测值 |
| --- | --- |
| [周期计数](../../src/kernel_lowlevel/lowlevel_logic_shared.rs#L467 "line:macro_rules! smros_ll_timer_period_body {") | 62,500,000 ÷ 100 = 625,000 个计数 |
| 周期长度 | 625,000 ÷ 62,500,000 秒 = 10 ms |
| [默认线程时间片](../../src/kernel_objects/scheduler.rs#L53 "const:DEFAULT_TIME_SLICE_TICKS") | 10 个调度 tick，名义值 100 ms |

计数器每增加 1，硬件时间就往前走一个计数。调度 tick 是内核按固定周期换算出的时间单位。还有精确定时唤醒等场景会提前设置比较值，所以不能简单地把每一次定时器 IRQ 都计成一个调度 tick。

### GIC 决定能否递送

SMROS 为 QEMU virt 配置的[物理定时器 INTID 为 30](../../src/kernel_lowlevel/ARM64/drivers.rs#L38 "const:QEMU_VIRT_TIMER_IRQ")。它属于 PPI（Private Peripheral Interrupt），每个 CPU 都有本地的定时器中断。CPU0 的 INTID 30 和 CPU1 的 INTID 30 可以分别发生。

读启动代码时，容易先找到 [enable_timer_interrupt](../../src/kernel_lowlevel/ARM64/interrupt.rs#L326 "fn:enable_timer_interrupt")。这个函数在当前 ARM64 实现中只有注释。实际使能发生在 [init_gicv3_cpu_interface](../../src/kernel_lowlevel/ARM64/interrupt.rs#L211 "fn:init_gicv3_cpu_interface")，它会唤醒本核 Redistributor、设置 PPI 优先级和电平触发方式、写入 `GICR_ISENABLER0`，再配置 CPU 接口的优先级掩码和 Group 1。

### CPU 还有自己的 IRQ 屏蔽位

[unmask_timer_interrupts](../../src/kernel_lowlevel/ARM64/cpu.rs#L41 "fn:unmask_timer_interrupts")清除 `DAIF.I`，也就是位 7。它影响本核对 IRQ 的屏蔽状态。排查“定时器已经到期，为什么 CPU 没进中断”时，要分别确认定时器输出、GIC 递送和 CPU 屏蔽状态。

## 2. 同一类 IRQ 共用入口，内核怎样知道是谁发的？

[启动代码](../../src/kernel_lowlevel/ARM64/boot.rs#L7 "asm:_start")把 `exception_vectors` 的地址写到 `VBAR_EL1`。ARM64 根据异常类型、来源异常级别和栈指针选择[向量表](../../src/kernel_lowlevel/ARM64/boot.rs#L205 "asm:exception_vectors")中的入口。下面三项都可能处理 IRQ。

| 来源 | 向量偏移 | SMROS 入口 |
| --- | --- | --- |
| 当前 EL，用 SP0 | `0x080` | `irq_handler` |
| 当前 EL，用 SPx，本课的 EL1h | `0x280` | `irq_handler_sp` |
| 较低 EL，AArch64，例如 EL0 用户程序 | `0x480` | `irq_handler_lower` |

本次镜像的表基址是 `0x40200800`。在 GDB 直接看 `0x40200800 + 0x280` 的指令。

<!-- trace -->
```asm
0x40200a80:  b  0x40201040 <irq_handler_sp>
```

这个入口只能告诉我们 IRQ 是怎么进来的。**究竟是定时器还是其他中断源，要等内核向 GIC 确认后才知道。** 因此第三课在调用栈上看到 `irq_handler_sp` 时，还缺一条关键证据。

## 3. CPU 和汇编各自保存什么？

CPU 接受本次 IRQ 时，在 `ELR_EL1` 中保留异常返回地址，把异常前的处理器状态保存到 `SPSR_EL1`。接下来的通用寄存器和浮点现场由 [irq_handler_sp](../../src/kernel_lowlevel/ARM64/boot.rs#L282 "asm:irq_handler_sp") 在当前内核栈上保存。

<!-- excerpt: src/kernel_lowlevel/ARM64/boot.rs -->
```asm
irq_handler_sp:
    sub     sp, sp, #0x310
    stp     x0, x1, [sp, #0]
    // 省略 x2 到 x29
    stp     x30, xzr, [sp, #240]
    stp     q0, q1, [sp, #0x100]
    // 省略其余 SIMD 寄存器与浮点控制、状态寄存器
    bl      irq_interrupt_handler
    bl      check_preemption
    // 恢复寄存器
    ldp     x30, xzr, [sp, #240]
    add     sp, sp, #0x310
    eret
```

为什么正好是 `0x310` 字节？对照 [Aarch64ExceptionFrame](../../src/kernel_lowlevel/ARM64/context_shared.rs#L3 "struct:Aarch64ExceptionFrame") 可以直接算出来。

| 栈内偏移 | 内容 | 大小 |
| --- | --- | --- |
| `0x000–0x0ff` | `x0–x30` 和一个填零槽位 | 32 × 8 = 256 字节 |
| `0x100–0x2ff` | `q0–q31` | 32 × 16 = 512 字节 |
| `0x300–0x30f` | `FPCR` 和 `FPSR` | 2 × 8 = 16 字节 |
| 合计 | 一份异常帧 | 784 字节，即 `0x310` |

实验 A 在向量入口保存 SP，在 `check_preemption` 的第一条指令处再读 SP，差值正好为 `0x310`。此时检查 `[SP]`，也确实等于 IRQ 入口记录的 `x0`。如果断在 Rust 函数内部，编译器可能已经分配了额外栈帧，差值就会更大。

## 4. ACK、重新编程定时器、EOI 各做了什么？

[irq_interrupt_handler](../../src/main.rs#L852 "fn:irq_interrupt_handler")先调用 [acknowledge_interrupt](../../src/kernel_lowlevel/ARM64/interrupt.rs#L332 "fn:acknowledge_interrupt")。本次 GICv4 配置走系统寄存器接口，内核读取 `ICC_IAR1_EL1` 后由[本版实现](../../src/kernel_lowlevel/lowlevel_logic_shared.rs#L635 "line:macro_rules! smros_ll_gic_interrupt_id_body {")取低 10 位。我们停在该函数返回后的第一条指令，从 `w0` 读取返回值 30。

| 读出的 ID | 这版 SMROS 的分支 |
| --- | --- |
| 1023 | 当作伪中断，直接返回 |
| 0–15 | 作为 SGI 处理，调用 [handle_resched_sgi](../../src/kernel_lowlevel/ARM64/interrupt.rs#L463 "fn:handle_resched_sgi") 设置本核重调度标志，然后 EOI |
| 其余 | 进入 [service_timer_irq_acked](../../src/main.rs#L875 "fn:service_timer_irq_acked")，本次读到 30 |

这里有一个实现边界。分发代码把排除 1023 和 SGI 后的其他 ID 都送进定时器路径。仅观察到该函数被调用，无法证明来源就是定时器。调试时直接观察内核已经读出的 INTID，避免额外读取有确认副作用的 `ICC_IAR1_EL1`。

对本次 CPU0 的定时器 IRQ，顺序如下。

1. **ACK**。GIC 告诉 CPU 当前确认的是哪一个中断。
2. **处理源头**。[clear_interrupt](../../src/kernel_lowlevel/ARM64/timer.rs#L328 "fn:clear_interrupt")调用 [arm_next_tick](../../src/kernel_lowlevel/ARM64/timer.rs#L192 "fn:arm_next_tick")，结合周期边界和精确定时需求重新写入比较值。电平触发的定时器到期条件需要解除。
3. **处理时间相关的工作**。[process_timer_work](../../src/main.rs#L710 "fn:process_timer_work")检查到期任务、定时信号和调度 tick，必要时再调整比较值。
4. **EOI**。[end_of_interrupt](../../src/kernel_lowlevel/ARM64/interrupt.rs#L343 "fn:end_of_interrupt")写 `ICC_EOIR1_EL1`。此次初始化使用 `EOImode=0`，EOI 同时完成优先级下降和中断去激活。此时 CPU 还在内核中，随后仍可能发生调度。

实验 A 在向量入口读到 `CNTP_CTL_EL0=0x5`，写 EOI 前读到 `0x1`。两次 `ENABLE=1`、`IMASK=0`，变化的是 `ISTATUS` 从 1 降到 0。比较值也已向后移动。说明本次到期条件在写 EOI 之前就已解除。

## 5. 一次 IRQ 应该扣几个 tick？

CPU0 从物理计数器得到当前逻辑 tick，[claim_timer_tick](../../src/main.rs#L137 "fn:claim_timer_tick")将它和上次接受的值比较。当前值更大时，计算[经过的周期数](../../src/kernel_lowlevel/lowlevel_logic_shared.rs#L494 "line:macro_rules! smros_ll_timer_elapsed_ticks_body {")。只有拿到非零 `elapsed` 才进入 CPU0 的 [on_timer_tick](../../src/kernel_objects/scheduler.rs#L2358 "fn:on_timer_tick")。

假设上一次已处理到 tick 100，当前线程剩余 10 个 tick。下面各行都是从同一初始状态单独推演。

| 这次读到的 tick | elapsed | 扣减后剩余 | 含义 |
| --- | --- | --- | --- |
| 100 | 0 | 10 | 精确定时事件可能仍要处理，本周期不重复扣调度时间 |
| 101 | 1 | 9 | 正常经过一个周期 |
| 103 | 3 | 7 | 延迟处理时补计多个周期 |
| 112 | 12 | 0 | [饱和扣减](../../src/kernel_objects/scheduler_logic_shared.rs#L115 "line:macro_rules! smros_sched_time_slice_after_elapsed_body {")防止无符号下溢 |

副核走 [on_local_timeslice](../../src/kernel_objects/scheduler.rs#L2414 "fn:on_local_timeslice")，给本核线程计时。不能把所有核接收到的定时器 IRQ 数累加成系统经过的时间。本课的实测断点只设在 CPU0。

## 6. 还有 9 个 tick，为什么发生了抢占？

[check_preemption](../../src/main.rs#L936 "fn:check_preemption") 的关键代码很短。

<!-- source: src/main.rs -->
```rust
if crate::kernel_lowlevel::cpu_local::take_need_resched() || s.should_preempt() {
    schedule_on_cpu(cpu_id as usize);
}
```

先看两个边界。`kernel_dispatch_active()` 为真时，这个检查函数会提前返回。另外，精确定时唤醒任务后，`service_timer_irq_acked` 也有一条在 EOI 后直接调度的路径。因此，看到切换发生在 IRQ 处理中，还需要核实具体调用点。

这次实验 B 在优先级比较后的条件跳转处停下，读到了下面的值。

```text
ACK=30 EOI=30 elapsed=1 need=0 current=17 best=18
slice=10 -> 9
T2 -> T6 kernel_pc=0x4027f23c kernel_sp=0x4a406710 slice=9
```

沿执行顺序读这组数据。

- [take_need_resched](../../src/kernel_lowlevel/cpu_local.rs#L141 "fn:take_need_resched")用原子交换取走旧标志并清零。本次观察到的**旧值**是 0，所以逻辑或的右侧继续求值。只在事后读取内存里的 0 无法得出这个结论。
- [should_preempt](../../src/kernel_objects/scheduler.rs#L2447 "fn:should_preempt")先查[是否有更高优先级的就绪线程](../../src/kernel_objects/scheduler.rs#L2132 "fn:ready_higher_priority_exists")。T2 是 17，最高就绪优先级为 18，对应的无符号比较分支成立。
- 调度器选择了 T6。进入 [context_switch](../../src/kernel_lowlevel/ARM64/context_switch.S#L34 "asm:context_switch") 时再次读取 T2 的 TCB，剩余时间片仍为 9。

**本次抢占的直接判据是有更高优先级的就绪线程。** 定时器提供了检查时机。断点特意筛选了剩余时间片大于 0 的样本，不能据此估计各种抢占原因出现的频率。

## 7. 线程恢复时，为什么有两个返回地址？

这是第二课的上下文切换和本课的 IRQ 现场真正接在一起的地方。实验 B 中，T2 被中断的位置就在[新线程跳板](../../src/kernel_lowlevel/ARM64/context_switch.S#L205 "asm:thread_start_trampoline")。

<!-- source: src/kernel_lowlevel/ARM64/context_switch.S -->
```asm
thread_start_trampoline:
    msr     daifclr, #2
    br      x19
```

`msr daifclr, #2` 放开 IRQ 后，CPU 接受了中断。`ELR_EL1` 指向接下来的 `br x19`。本次 `x19` 指向 `sched_sample_worker`。也就是说，T2 刚刚获得 CPU，甚至还没有跳进自己的工作函数，就被 T6 抢占了。

在 T6 准备把 CPU 交还给 T2 时，GDB 从 T2 的 [CpuContext](../../src/kernel_lowlevel/ARM64/context_shared.rs#L12 "struct:CpuContext") 读出了下面四个值。

| TCB 偏移 | 字段 | 实测值 | 用途 |
| --- | --- | --- | --- |
| `+0x108` | `context.sp` | `0x4a406710` | 还在调度器内部的栈位置 |
| `+0x110` | `context.pc` | `0x4027f23c` | 恢复后先回到 `schedule_on_cpu` 中的切换调用之后 |
| `+0x128` | `context.elr_el1` | `0x402bb0d4` | 最终从 IRQ 返回到跳板的 `br x19` |
| `+0x130` | `context.spsr_el1` | `0x40000345` | IRQ 发生前的处理器状态 |

```text
T2 正准备执行 br x19                         SP 0x4a406b20
    ↓ IRQ，硬件记录 ELR_EL1
irq_handler_sp 保存异常帧                    SP 0x4a406810
    ↓ check_preemption → schedule_on_cpu
context_switch 保存 T2，切到 T6              SP 0x4a406710
    ⋮ T6 运行，T2 的调用栈留在内存
恢复 T2，br x16 → 0x4027f23c                 SP 0x4a406710
    ↓ 调度器完成，返回中断处理汇编
irq_handler_sp 恢复寄存器并释放异常帧
    ↓ eret → 0x402bb0d4                     SP 0x4a406b20
T2 继续执行 br x19，进入采样工作函数
```

中间的 `0x4a406810` 由入口 SP 减去 `0x310` 算出。两端的 SP 和两个返回点都用断点核对过。GDB 回溯中 `check_preemption` 可能不单独占一帧，本镜像在恢复自身栈帧后用 `b` 尾调用调度器。

如果要回答“线程原来在哪里被 IRQ 打断”，本例应查保存的 `ELR_EL1`。只查 `context.pc`，看到的会是调度器内部的同一个返回点。

<a id="lab"></a>

## 8. 动手复现

### 8.1 先核对镜像和断点

两组实验各从新的一次 QEMU 启动开始。沿用[学习首页](README.md)的 Bash 函数、快照磁盘和 4 核配置。调试会暂停虚拟 CPU，改变计时与调度时机。不要用单步调试估算 IRQ 延迟。实验 B 使用[第三课](03-scheduler.md)的采样命令，会重置原有采样线程和跟踪记录。

本课先在 `0a8705d` 上做了两组实验。复测时，工作区的镜像和符号文件已更换，串口显示 `c854693-dirty`。沿用旧断点的一轮出现了指令不匹配，未采纳该轮结果。重新反汇编后，在新镜像上又完成了两组实验。前文及下方命令以 **`c854693-dirty`** 为准。`last_verified_commit` 记录它的基线提交，不能据此认定该镜像与干净检出的构建产物完全相同。核对时两版的相关 `src/` 源码一致。

| 样本 | 实验 A 的中断号与切换次数 | 实验 B 的时间片与去向 | T2 调度返回点 / 异常返回点 |
| --- | --- | --- | --- |
| `0a8705d` | 30，0 次 | 10 → 9，T2 → T6 | `0x402bb348` / `0x40236be8` |
| `c854693-dirty` | 30，0 次 | 10 → 9，T2 → T6 | `0x4027f23c` / `0x402bb0d4` |

复测的 `kernel8.img` 的 SHA-256 为 `a1d10dd50b5c8add873ee978b7e016a341793b3716e3115f8686dbf7976ef5cd`。在仓库根目录核对镜像和对应的 ELF 符号文件。

```bash
sha256sum kernel8.img
elf=target/aarch64-unknown-none/release/smros
gdb-multiarch -nx -batch "$elf" \
    -ex 'disassemble irq_interrupt_handler' \
    -ex 'disassemble check_preemption' \
    -ex 'x/80i irq_handler_sp' \
    -ex 'x/24i 0x40264054' |
    grep -Ei 'bl[[:space:]].*(acknowledge_interrupt|end_of_interrupt)|icc_eoir1_el1|#888|w27|ldaxr|stlxr|cbz.*w9|uxtb|[[:space:]]b[.]cc|eret|#0x3ff'
```

下表偏移均为**十进制字节**，绝对地址标为十六进制。最后一个 `-ex` 中的地址是本次 `end_of_interrupt` 的入口，其他构建先从 `irq_interrupt_handler` 中的 `bl` 目标找它。断点停在所列指令执行前。

| 观察量 | `0a8705d` | `c854693-dirty` | 如何确认 |
| --- | --- | --- | --- |
| ACK 返回值 | `irq_interrupt_handler+28` | 同左 | `bl acknowledge_interrupt` 后的 `cmp w0, #0x3ff` |
| CPU0 扣减时间片 | `irq_interrupt_handler+908` | `irq_interrupt_handler+968` | `str w11, [x8, #888]`，核对前面的减法使用 `w27` |
| EOI 参数 | `0x4029fb00` | `0x40264090` | `msr icc_eoir1_el1, x8` |
| 取出的重调度标志 | `check_preemption+76`，读 `x0 & 1` | `check_preemption+96`，读 `w9` | 旧版在函数调用后测试返回值，新版在原子交换循环成功后执行 `cbz w9` |
| 优先级比较 | `check_preemption+212` | `check_preemption+244` | `cmp w8, w19, uxtb` 后的 `b.cc` |
| 异常返回 | `irq_handler_sp+304` | 同左 | `eret` |

如果指令或寄存器分配与表中不同，先重新定位。可以只做实验 A 的向量入口、异常帧和返回点检查，跳过不匹配的内部断点。切勿把旧地址上碰巧读到的数值解释为新镜像的调度状态。

每组实验都在终端 A 启动 QEMU。

```bash
run_smros_lesson -S -gdb tcp:127.0.0.1:1234
```

终端 B 从仓库根目录启动 GDB。

```bash
gdb-multiarch -nx target/aarch64-unknown-none/release/smros
```

以下 `thread 1` 代表 GDB 中的 CPU#0，在 `info threads` 中确认。它和 SMROS 的 T1 是两个不同的编号。若本机编号不同，替换所有 `thread 1`。本次 QEMU 向 GDB 导出的系统寄存器名使用大写。

### 8.2 实验 A　一次没有切换线程的 IRQ

终端 A 无需输入命令。终端 B 先等到第一个线程启动，再捕获下一次来自 EL1h 的 IRQ。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
info threads
tbreak *context_switch_start thread 1
continue
x/gx $x0
tbreak *(exception_vectors+0x280) thread 1
continue
x/i $pc
info registers sp ELR_EL1 SPSR_EL1 cpsr CNTFRQ_EL0 CNTP_CTL_EL0 CNTP_CVAL_EL0
set $irq_sp = $sp
set $ret_pc = $ELR_EL1
set $old_pstate = $SPSR_EL1
set $old_x0 = $x0
x/i $ret_pc
```

记录入口时的返回地址、SP 和被中断的寄存器。接着设置一个计数断点，统计这次 IRQ 到原栈执行 `eret` 之间 CPU0 经过多少次普通上下文切换。确认 `p/d $x0` 读到 30 再继续本例。

```gdb
set $sw = 0
break *context_switch thread 1
commands
  silent
  set $sw = $sw + 1
  continue
end
tbreak *(irq_interrupt_handler+28) thread 1
continue
p/d $x0
```

在 EOI 前读取 `x8` 和定时器状态。到 `check_preemption` 的函数入口量栈深，再跟到同一个栈上的 `eret`，单步执行一次。

```gdb
tbreak *0x40264090 thread 1
continue
x/i $pc
p/d $x8
info registers CNTP_CTL_EL0 CNTP_CVAL_EL0
tbreak *check_preemption thread 1
continue
p/x $irq_sp-$sp
p *(unsigned long *)$sp == $old_x0
tbreak *(irq_handler_sp+304) thread 1 if $sp == $irq_sp
continue
x/i $pc
p $sw
p $x0 == $old_x0
si
info registers pc sp cpsr
p $pc == $ret_pc && $sp == $irq_sp
p ($cpsr & 0x3cf) == ($old_pstate & 0x3cf)
detach
quit
```

本次 `$sw = 0`。向量入口记录到的 `ELR_EL1 = 0x40245164`，`SP = 0x4a3b7fb0`。执行 `eret` 后，PC 和 SP 分别回到这两个值，`cpsr` 恢复为 `0x80000345`。最后的掩码 `0x3cf` 只比较 DAIF 和模式低四位。实际中断发生在哪条指令上会变化。如果 `$sw` 非零，说明捕获到的这一轮发生过切换。

在终端 A 按 **Ctrl+A**，松开后按 **X**，退出 QEMU。

### 8.3 实验 B　抓住时间片还有剩余的优先级抢占

重新启动 QEMU 和 GDB，使用默认 RR 策略和新启动的 Shell。本例沿用第三课中 T1 为 Shell、T2 和 T6 为 CPU0 采样线程的分配。先在终端 B 设置进入 T6 的断点。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *context_switch thread 1 if *(unsigned long *)$x1 == 6
continue
```

终端 A 出现 Shell 提示符后输入一次 `sched sample 5`。等终端 B 停在 `context_switch`，再粘贴下面的 GDB 命令。每次进入 `irq_handler_sp` 都重新记录现场和清空观测值，防止把前一次 IRQ 的结果混入这一次。

```gdb
break *irq_handler_sp thread 1
commands
  silent
  set $irq_sp = $sp
  set $ret_pc = $ELR_EL1
  set $saved_p = $SPSR_EL1
  set $old_x0 = $x0
  set $old_x19 = $x19
  set $intid = -1
  set $eoi_id = -1
  set $need = -1
  set $elapsed = 0
  set $next_slice = 0
  continue
end
break *(irq_interrupt_handler+28) thread 1
commands
  silent
  set $intid = $x0
  continue
end
break *(irq_interrupt_handler+968) thread 1
commands
  silent
  set $elapsed = $x27
  set $prev_slice = *(unsigned int *)($x8+888)
  set $next_slice = $x11 & 0xffffffff
  continue
end
break *0x40264090 thread 1
commands
  silent
  set $eoi_id = $x8
  continue
end
break *(check_preemption+96) thread 1
commands
  silent
  set $need = $x9 & 0xffffffff
  continue
end
tbreak *(check_preemption+244) thread 1 if ($x8 & 255) < ($x19 & 255) && $intid == 30 && $need == 0 && $elapsed > 0 && $next_slice > 0
continue
```

这个条件断点只选择 INTID 30、重调度标志为 0、发生了 tick 扣减、剩余时间片大于 0 且最高就绪优先级更高的样本。如果 Shell 已经显示采样结束，GDB 却仍在等待，按 **Ctrl+C**，执行 `detach` 和 `quit`。这轮没有捕获目标条件，不能当成抢占失败。重新启动或换一轮再观察。

断点命中后，检查 EOI 参数、中断返回点、优先级和实际切出方向。此处的 `disable breakpoints` 仅用于本课新开的 GDB 会话，停止更新已捕获的数据。

```gdb
printf "ACK=%d EOI=%d elapsed=%lu need=%d current=%u best=%u\n", $intid,$eoi_id,$elapsed,$need,$x8 & 255,$x19 & 255
if $elapsed
  printf "slice=%u -> %u\n", $prev_slice,$next_slice
end
p/x $ret_pc
p/x $irq_sp
p/x $saved_p
x/i $ret_pc
info symbol $old_x19
x/i $pc
disable breakpoints
tbreak *context_switch thread 1
continue
bt 3
set $t = $x0
set $kpc = $x30
set $ksp = $sp
printf "T%lu -> T%lu kernel_pc=%#lx kernel_sp=%#lx slice=%u\n", *(unsigned long *)$t, *(unsigned long *)$x1, $kpc, $ksp, *(unsigned int *)($t+888)
```

核对 `ACK=30`、`EOI=30`、`need=0`，并确认回溯经过 `irq_handler_sp`。注意 `info symbol $old_x19` 只有在中断落在跳板的 `br x19` 上时才适合用来判断线程入口。其他位置的 `x19` 可以是普通临时数据。

最后等被切出的线程重新成为 `next`。从它的 TCB 读取两份返回地址，依次观察恢复到调度器、IRQ 尾部和被打断指令的过程。

```gdb
tbreak *context_switch thread 1 if $x1 == $t
continue
printf "T%lu -> T%lu\n", *(unsigned long *)$x0, *(unsigned long *)$x1
x/2gx $t+0x108
x/2gx $t+0x128
p *(unsigned long *)($t+0x110) == $kpc && *(unsigned long *)($t+0x128) == $ret_pc
tbreak *$kpc thread 1 if $sp == $ksp
continue
p $ELR_EL1 == $ret_pc
tbreak *(irq_handler_sp+304) thread 1 if $sp == $irq_sp
continue
p $ELR_EL1 == $ret_pc && $x0 == $old_x0 && $x19 == $old_x19
si
info registers pc sp cpsr
p $pc == $ret_pc && $sp == $irq_sp
p ($cpsr & 0x3cf) == ($saved_p & 0x3cf)
detach
quit
```

本次 T6 切回 T2 时，TCB 中的两个 PC 与切出前保存的值吻合。执行 `eret` 前 `x0`、`x19` 已恢复，单步后 PC、SP、DAIF 和模式检查均为真。终端 A 最终显示 `sched sample workers=5 result=PASS`，再按 **Ctrl+A**、松开、按 **X** 退出。命令完成只说明采样工作结束，抢占原因需要以上断点证据。

## 9. 用三个问题自测

1. **在 `irq_handler_sp` 里断住，能确认发生的是定时器 IRQ 吗？** 还需要看 GIC 确认返回的 INTID。同一个向量也能接收其他 IRQ。
2. **写完 EOI 后，CPU 就回到被打断的线程了吗？** EOI 是给 GIC 的完成通知。内核之后还会做调度判断，真正恢复异常前的执行状态要等 `eret`。
3. **在调度器里读到 `context.pc`，能据此还原线程被中断的位置吗？** 本例还要读 `context.elr_el1`，并核对它属于同一线程、同一次异常。

**[下一课　多核调度、跨核通知与线程迁移](05-smp.md)**　假设 CPU1 唤醒了一个只能在 CPU0 运行的线程，CPU0 怎样尽快得知需要重新调度？我们将沿着 [send_resched_ipi](../../src/kernel_lowlevel/ARM64/interrupt.rs#L455 "fn:send_resched_ipi")、SGI 和每核的 `need_resched` 继续追踪。
