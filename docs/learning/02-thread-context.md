---
title: 线程的诞生与上下文切换
chapter: "02"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: 0a8705d
verified_platform: QEMU 8.2.2 / virt / Cortex-A710 / 4 vCPU / 2 GiB
status: verified
---

# 第 02 课　线程的诞生与上下文切换

[学习首页](README.md) · [上一课　从开机到 Hello, World!](01-boot-to-hello.md) · [直接做 GDB 实验](#lab)

**线程被切走时，它的调用栈仍然留在内存里。** SMROS 把栈指针、恢复地址和一组寄存器存入线程控制块（TCB）。等它再次获得 CPU，切换汇编装回这些值，线程就能从上一次调用 `context_switch` 的下一条指令继续执行。

上一课看到第一个线程用上了自己的栈。这次让两个线程在 CPU0 上交替执行。先看一个看似矛盾的实测结果。

| CPU0 恢复谁 | 恢复时的 PC | 恢复时的 SP | GDB 回溯里上一层函数 |
| --- | --- | --- | --- |
| A，Shell | `0x402bb348` | `0x4a36eff0` | `wait_for_progress` |
| B，采样线程 | `0x402bb348` | `0x4a3bd9e0` | `poll_runnable` |

**同一条指令，怎么会有两个不同的调用者？** 先想一想，如果把 A 和 B 的 SP 对调，CPU 执行到函数返回时会沿着谁的调用栈往回走？

## 1. 用一条 Shell 命令制造两次切换

按[学习首页](README.md)启动 ARM64 虚拟机，在新启动的 Shell 中输入下面的命令。想边读边打断点，可以直接从[实验部分](#lab)开始。

```text
sched sample 1
```

`1` 表示申请创建一个采样线程。加上正在执行命令的 Shell，正好有两个我们想观察的线程。实验使用 4 个 vCPU。Shell [绑定 CPU0](../../src/user_level/services/user_shell.rs#L15105 "fn:start_user_shell")，调度器[按槽位分配采样线程](../../src/kernel_objects/scheduler.rs#L1514 "fn:start_sample_workers")，第一个槽位的 `0 % online_cpus` 也是 0。两者在同一颗 CPU 上轮流执行。

> 用新启动的实验虚拟机操作。[这条命令](../../src/user_level/services/user_shell.rs#L14194 "fn:run_sched_sample_command")会清理已有的 `sched_sample` 线程，创建新一批采样线程时会清空调度跟踪记录。不要在需要保留上一轮跟踪数据时执行。

下面是这次观察到的顺序。每一列代表一块独立的线程栈，时间向下。

```text
A  Shell                                   B  采样线程
cmd_sched                                  刚创建，尚未执行
  wait_for_progress
    schedule_on_cpu
      context_switch(A, B) ─────────────►  thread_start_trampoline
        暂停                                 sched_sample_worker
                                               poll_runnable
                                                 schedule_on_cpu
      从调用后面继续 ◄──────────────────────        context_switch(B, A)
    返回 wait_for_progress                         暂停
    再次进入调度器
      context_switch(A, B) ─────────────►        从调用后面继续
                                               返回 poll_runnable
                                             继续下一轮工作
```

A 在 [wait_guest_progress](../../src/user_level/services/user_shell.rs#L13836 "fn:wait_guest_progress") 中等待工作完成。这里的“等”有具体含义。[wait_for_progress](../../src/kernel_objects/scheduler.rs#L2769 "fn:wait_for_progress") 发现本核还有可运行线程时，会主动调用 `schedule()`。A 在这次切换中仍可再次被选中。

B 的入口是 [sched_sample_worker](../../src/kernel_objects/scheduler.rs#L526 "fn:sched_sample_worker")。它做一小段计算后调用 [poll_runnable](../../src/kernel_objects/scheduler.rs#L2750 "fn:poll_runnable")，有其他本地工作时也会主动进入调度器。两条调用路径在 [schedule_on_cpu](../../src/kernel_objects/scheduler.rs#L2895 "fn:schedule_on_cpu") 汇合。

## 2. 创建线程时，内核准备了哪两块内存？

[创建线程的代码](../../src/kernel_objects/scheduler.rs#L998 "fn:create_thread_with_state_locked")在已有的 TCB 数组中找空槽，另行申请一块栈内存。把这两处内存分开看，就能理解切换为什么不需要搬动整块栈。

| 所在位置 | 保存的内容 | 什么时候使用 |
| --- | --- | --- |
| [ThreadControlBlock](../../src/kernel_lowlevel/ARM64/thread.rs#L203 "struct:ThreadControlBlock") | ID、状态、栈基址与大小、时间片、CPU 亲和性、`on_cpu` 等 | 调度器判断线程能否运行，管理它的生命周期 |
| TCB 内嵌的 [CpuContext](../../src/kernel_lowlevel/ARM64/context_shared.rs#L12 "struct:CpuContext") | `sp`、`pc`、通用寄存器槽位、系统寄存器、浮点与 SIMD 状态 | 切出时保存，切入时恢复 |
| 独立的内核栈 | 嵌套调用形成的栈帧、保存的返回地址、编译器放到内存中的局部数据 | CPU 沿当前 SP 使用，暂停期间内容保留 |

本版 [默认线程栈](../../src/kernel_lowlevel/ARM64/thread.rs#L28 "const:DEFAULT_STACK_SIZE") 为 256 KiB。[TCB 初始化](../../src/kernel_lowlevel/ARM64/thread.rs#L270 "fn:init")把栈基址加上大小得到初始栈顶。栈向低地址增长。实测 B 刚进入跳板时 SP 为 `0x4a3bdb20`，进入切换函数时为 `0x4a3bd9e0`，相差 `0x140`，即 320 字节。这是两个观测点的栈深差，不能用它推断最大栈用量。

如果 A 和 B 交替使用同一片活跃栈空间，B 的函数调用就可能覆盖 A 尚未返回的栈帧。A 即便记住了原来的 SP，也无法凭地址重建已经被覆盖的内容。独立内核栈让每个暂停的调用链都能保留下来。

## 3. 第一次运行和再次运行，PC 从哪里来？

第一次运行 B 时，[CpuContext::new](../../src/kernel_lowlevel/ARM64/thread.rs#L71 "line:pub fn new(entry: extern &quot;C&quot; fn() -> !, stack_top: u64) -> Self {") 已经替它填好了初始现场。以后每次切出，汇编重新填写现场。

| 字段 | B 尚未运行 | B 第一次切出后 |
| --- | --- | --- |
| `context.pc` | `0x40236be4`，公共跳板 | `0x402bb348`，调度器里的返回点 |
| `context.sp` | `0x4a3bdb20`，初始栈顶 | `0x4a3bd9e0`，调用链仍在栈上 |
| `context.lr` | `thread_exit_wrapper` 的地址 | 切出时的 `x30` |
| `x19` | 预填的入口 `sched_sample_worker` | 按普通寄存器保存，已不再专门表示入口 |

这里容易把两个“第一次”混在一起。上一课 CPU0 从启动代码进入 Shell，调用的是 [context_switch_start](../../src/kernel_lowlevel/ARM64/context_switch.S#L142 "asm:context_switch_start")，只需要装入新现场。这一课 B 虽然也是第一次运行，但 A 需要回来，所以 A → B 必须调用会保存旧现场的 [context_switch](../../src/kernel_lowlevel/ARM64/context_switch.S#L34 "asm:context_switch")。

## 4. 逐条看 ARM64 怎样切换

### 4.1 调度器选好 B，CPU 还在 A 的栈上

[schedule_on_cpu](../../src/kernel_objects/scheduler.rs#L2895 "fn:schedule_on_cpu") 屏蔽本核中断，在调度锁内选择下一线程。若仍选中自己，就不必换栈。本次选中 B，内核把 B 标为 `Running`，设置 B 的 `on_cpu`，把仍为 `Running` 的 A 转为 `Ready`，更新本核当前线程。已阻塞或已终止的线程不会因为切出就自动变回 `Ready`。

退出调度锁作用域后，Rust 调用 [switch_context](../../src/kernel_lowlevel/ARM64/thread.rs#L408 "fn:switch_context")。此刻调度器的当前线程记录已经指向 B，CPU 仍在使用 A 的 SP。汇编收到的三个参数是辨认切换方向最直接的证据。

| 入口寄存器 | 含义 | 本次 A → B |
| --- | --- | --- |
| `x0` | 当前要保存的 A 的 TCB | `0x49f72670`，ID 1 |
| `x1` | 接下来要恢复的 B 的 TCB | `0x49f72a30`，ID 2 |
| `x2` | A 的 `on_cpu` 字段地址 | `0x49f72a24`，指向一个 32 位值 |

### 4.2 用 x30 记住 A 要回到哪里

在本次 release 镜像里，反汇编显示了下面两条指令。为方便阅读，简写了 Rust 符号名。

<!-- trace -->
```asm
0x402bb344:  bl  context_switch
0x402bb348:  bl  SchedLock::lock_global
```

ARM64 的 `bl` 把下一条指令地址写入链接寄存器 `x30`（LR），再跳到目标。于是刚进入 `context_switch` 时，`x30` 已经是 `0x402bb348`。读[保存现场的汇编](../../src/kernel_lowlevel/ARM64/context_switch.S#L34 "asm:context_switch")就能找到上一课留下的问题的答案。

<!-- source: src/kernel_lowlevel/ARM64/context_switch.S -->
```asm
add     x16, x0, #0x10
stp     x19, x20, [x16, #0x98]
stp     x21, x22, [x16, #0xA8]
stp     x23, x24, [x16, #0xB8]
stp     x25, x26, [x16, #0xC8]
stp     x27, x28, [x16, #0xD8]
stp     x29, x30, [x16, #0xE8]
mov     x17, sp
str     x17, [x16, #0xF8]
str     x30, [x16, #0x100]
```

- `add` 跳过 TCB 开头的 `0x10` 字节。Rust 里有[编译期偏移断言](../../src/kernel_lowlevel/ARM64/thread.rs#L247 "line:const _: () = assert!(core::mem::offset_of!(ThreadControlBlock, context) == 0x10);")核对这个值。
- `stp` 每次存一对 64 位寄存器。最后一对中的 `x30` 写到 `context + 0xF0`，即 `lr` 槽。
- `mov` 和第一条 `str` 把当前 SP 写进 `context.sp`。最后一条 `str` 又把 `x30` 写入 `context.pc`。将来恢复时，PC 槽决定跳转目标，LR 槽恢复链接寄存器。新线程第一次运行时，这两个值可以不同。

从 TCB 指针读内存时要把两段偏移相加。后面的 GDB 实验会直接用到这些数值。

| 字段 | 相对 CpuContext | 相对 TCB |
| --- | --- | --- |
| `x19` | `0x98` | `0xA8` |
| `lr` | `0xF0` | `0x100` |
| `sp` | `0xF8` | `0x108` |
| `pc` | `0x100` | `0x110` |

### 4.3 为什么已经 Ready，还要等 on_cpu 清零？

此时 A 可能已在就绪位图中，汇编还要保存 `SP_EL0`、`ELR_EL1`、`SPSR_EL1`、`TPIDR_EL0`、`TTBR0_EL1`、浮点控制与状态寄存器及 `q0–q31`。其他 CPU 若抢先装入这份现场，就有可能读到新旧混合的值。

在最后一对 SIMD 寄存器保存之后，汇编执行下面两条指令。

<!-- source: src/kernel_lowlevel/ARM64/context_switch.S -->
```asm
cbz     x2, 1f
stlr    wzr, [x2]
```

`x2` 非空时，`stlr` 以 release 语义把 0 写到 A 的 `on_cpu`。[candidate_can_run](../../src/kernel_objects/scheduler.rs#L2083 "fn:candidate_can_run") 用 acquire 语义读取该标记，并将它交给[候选线程过滤条件](../../src/kernel_objects/scheduler_logic_shared.rs#L29 "line:macro_rules! smros_sched_pick_allowed_body {")。还要满足就绪、CPU 亲和性等条件，线程才有资格被选中。

这次沿着同一个 `x2` 地址观察 A 的标记，切出入口为 1，B 到达跳板时为 0，B 即将切回 A 时又变为 1。第三个观测点说明，调度器已经为 A 占用了运行位置，换栈指令稍后才执行。

### 4.4 装回 B 的栈，跳到 B 的 PC

恢复阶段改用 `x1 + 0x10` 找 B 的上下文。汇编写回系统寄存器，设置 `TTBR0_EL1` 并执行 TLB 维护和屏障，再恢复浮点与 SIMD 寄存器。下面节选换栈和分支部分。

<!-- excerpt: src/kernel_lowlevel/ARM64/context_switch.S -->
```asm
add     x16, x1, #0x10
// 省略系统寄存器、TLB 和浮点状态的处理
ldr     x17, [x16, #0xF8]
mov     sp, x17
ldp     x19, x20, [x16, #0x98]
// 省略 x21 到 x28
ldp     x29, x30, [x16, #0xE8]
ldr     x16, [x16, #0x100]
br      x16
```

`mov sp, x17` 换栈，`br x16` 改变取指位置。首次运行 B 时，目标是[公共跳板](../../src/kernel_lowlevel/ARM64/context_switch.S#L205 "asm:thread_start_trampoline")，它解除 IRQ 屏蔽，再用 `br x19` 进入工作函数。恢复旧线程时，目标是先前保存的返回点，IRQ 保持屏蔽，随后由调用路径[恢复原来的中断状态](../../src/kernel_lowlevel/ARM64/cpu.rs#L23 "fn:restore_interrupts")。

## 5. 为什么 A 和 B 能从同一个 PC 回到不同函数？

两者都经过同一个 `schedule_on_cpu` 调用点，所以这次保存的 `x30` 恰好相同。观察恢复后的 `bt 3`，按 GDB 从当前帧到调用者的顺序排列。

```text
A  schedule_on_cpu  ←  wait_for_progress  ←  cmd_sched
B  schedule_on_cpu  ←  poll_runnable      ←  sched_sample_worker
```

同一段调度器代码可以同时存在于两条尚未完成的调用链中。A 恢复后沿着 A 的栈完成调度器剩余工作，再退回 Shell 的等待循环。B 恢复后则沿着 B 的栈回到工作循环。**代码地址说明正在执行哪条指令，自己的栈和寄存器让每个线程延续各自的调用过程。**

这也解释了栈的生命周期。B 完成任务时先调用 [finish_current_without_stack_free](../../src/kernel_objects/scheduler.rs#L2519 "fn:finish_current_without_stack_free") 标记终止。如果此时释放正在使用的栈，随后的调度函数就可能踩到已经被复用的内存。[延迟回收路径](../../src/kernel_objects/scheduler.rs#L1577 "fn:reap_deferred_thread_for_cpu")会在切走后检查回收条件和 `on_cpu`，再决定是否释放栈。

## 6. 只保存部分通用寄存器，遇到抢占怎么办？

先区分两个暂停位置。

| 场景 | CPU 在哪里停下 | 谁保护现场 | 继续执行的地址 |
| --- | --- | --- | --- |
| 本次主动调度 | 已知的函数调用边界 | 调用者按约定保护仍需使用的临时值，切换汇编保存 `x19–x29`、LR、SP 等 | `context.pc` 指向切换调用后的指令 |
| EL1h 收到 IRQ | 可能在普通代码任意两条指令之间 | IRQ 汇编先在当前栈上保存通用寄存器和浮点现场。若发生调度，再叠加上一行的切换过程 | 先继续内核调度路径，最终由 `eret` 按 `ELR_EL1` 返回 |

虽然 `CpuContext` 里也有 `x0–x18` 的槽位，普通 `context_switch` 没有逐一写它们。以 `x0` 为例，刚进切换函数时它已经用来传递 A 的 TCB 地址。调用者若仍需要调用前的临时值，编译器必须在调用前安排好保存位置。

IRQ 则可能发生在代码刚算出一个值、下一条指令就要使用它的时候。查看 [EL1h 的 irq_handler_sp](../../src/kernel_lowlevel/ARM64/boot.rs#L282 "asm:irq_handler_sp")，入口先从栈上划出 `0x310` 字节保存寄存器，再调用中断处理与 [check_preemption](../../src/main.rs#L936 "fn:check_preemption")。若此处切走，异常现场会留在旧线程栈上，切换汇编还会保存对应的 `ELR_EL1` 和 `SPSR_EL1`。以后恢复，才有条件先退出调度器，再恢复异常现场。

本次回溯显示的是两条主动调度路径。IRQ 部分来自源码阅读，尚未用这组断点验证定时器抢占。

<a id="lab"></a>

## 7. 动手复现 A → B → A → B

实测镜像为 `0a8705d`，源码核对到 `c854693`，本课关联源码在两版间一致。使用 QEMU 8.2.2、Cortex-A710、4 vCPU、2 GiB RAM 和快照磁盘。地址和线程 ID 可能随构建与运行变化，比较同一次运行中的值即可。

### 准备两个终端

先按[学习首页](README.md)准备内核、符号文件、实验磁盘和 Bash 函数。退出先前的 QEMU。终端 A 在定义过函数的 Bash 中运行以下命令，等待 GDB 接管。

```bash
run_smros_lesson -S -gdb tcp:127.0.0.1:1234
```

终端 B 在仓库根目录打开 GDB。

```bash
gdb-multiarch -nx target/aarch64-unknown-none/release/smros
```

### 步骤一　盯住 CPU0 上的 Shell

以下命令在终端 B 的 GDB 中分组执行。`info threads` 列出的是 QEMU 的虚拟 CPU。本次编号 1 对应 CPU#0。如果显示不同，按输出替换所有 `thread 1`。SMROS 线程 ID 要另从 TCB 取出。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
info threads
tbreak *context_switch_start thread 1
continue
set $a = $x0
x/gx $a
tbreak *context_switch thread 1 if $x0 == $a && *(unsigned long *)($x1+0x110) == (unsigned long)&thread_start_trampoline
continue
```

第一次暂停时，`context_switch_start` 的 `x0` 是 Shell 的 TCB，把它记作 `$a`。第二个断点要求旧线程是 A，下一线程的初始 PC 是跳板。最后的 `continue` 会让终端 A 出现 Shell 提示符。

**现在到终端 A 输入一次** `sched sample 1`。后面都在终端 B 操作。

### 步骤二　A 切出前，预测它将来回到哪里

```gdb
set $b = $x1
set $flag = $x2
set $saved_sp_a = $sp
set $saved_pc_a = $x30
set $saved_x19_a = $x19
info registers x0 x1 x2 sp x19 x30
x/gx $b
x/2i $saved_pc_a-4
x/wx $flag
x/3gx $b+0x100
info symbol *(unsigned long *)($b+0xa8)
bt 4
```

`x/2i` 查看调用和返回点。`x/3gx` 从 B 的 TCB 连续读取三个 64 位值，依次为 LR、SP 和 PC。`info symbol` 应显示 `sched_sample_worker`。保存 `$flag` 是为了稍后继续观察 A 的同一字段，即使 CPU 已把 `x2` 用作其他用途。

### 步骤三　B 到达跳板时，回看 A 的 TCB

```gdb
tbreak *thread_start_trampoline thread 1
continue
info registers sp pc x19
x/3gx $a+0x100
x/wx $flag
p *(unsigned long *)($a+0x108) == $saved_sp_a && *(unsigned long *)($a+0x110) == $saved_pc_a
```

最后一个表达式应为真（`1`）。这说明 A 在入口时的 SP 和 LR 已分别写入 A 的 `context.sp` 和 `context.pc`。此刻 CPU 自己的 SP 则已是步骤二中读到的 B 的初始栈顶。

### 步骤四　捕捉反向切换

```gdb
tbreak *context_switch thread 1 if $x0 == $b && $x1 == $a
continue
set $saved_sp_b = $sp
set $saved_pc_b = $x30
set $saved_x19_b = $x19
info registers x0 x1 sp x19 x30
x/wx $flag
bt 4
p $saved_pc_a == $saved_pc_b && $saved_sp_a != $saved_sp_b
```

此时 `x0` 和 `x1` 交换了角色。对照 `bt 4`，这次进入调度器的是 B。最后的表达式检验两者返回地址相同而栈不同，本次为真。不同构建可能使用不同调用点，返回地址相同并非线程切换的必要条件。

### 步骤五　同一个地址分别断两次

先用 A 的 SP 限定断点，避免把 B 的返回误认成 A 的返回。

```gdb
tbreak *$saved_pc_a thread 1 if $sp == $saved_sp_a
continue
info registers pc sp x19
p $pc == $saved_pc_a && $sp == $saved_sp_a && $x19 == $saved_x19_a
bt 3
x/3gx $b+0x100
```

检查 A 的恢复结果，并从 B 的 TCB 读出它刚保存的 LR、SP 和 PC。再观察 B 下一次回来。

```gdb
tbreak *$saved_pc_b thread 1 if $sp == $saved_sp_b
continue
info registers pc sp x19
p $pc == $saved_pc_b && $sp == $saved_sp_b && $x19 == $saved_x19_b
bt 3
detach
quit
```

本次两条恢复检查都返回 1。断点条件已经限定了 PC 和 SP，额外核对的 `x19` 两次都为 `0x3c0`。真正区分两条执行路径的是 TCB、SP 和上层调用栈。解除调试后，终端 A 的关键输出如下。

```text
scheduler sample workers: created 1/1 across 4 logical CPUs
[sched-sample] worker 0 start
[sched-sample] worker 0 done
sched sample workers=1 result=PASS
```

`worker 0` 是采样槽位，本次线程 ID 为 2。`PASS` 说明命令在期限内观察到工作完成。寄存器和调用链是否恢复正确，需要结合前面的断点判断。退出 QEMU 时先按 **Ctrl+A**，松开后按 **X**。

如果断点没命中，先检查是否从新启动的 Shell 开始、CPU#0 的 GDB 编号是否匹配、内核镜像与符号文件是否配套。若回溯出现 IRQ 处理路径，说明这次切换时机与示例不同，先保留回溯再判断原因。release 优化也可能让部分 Rust 调用帧不可见。

## 8. 用三个问题自测

1. **B 第一次获得 CPU 时，为什么 A 不能调用 `context_switch_start` 直接跳过去？** A 还要回来，必须先保存 A 的现场。
2. **如果只恢复 PC，不恢复 SP，会怎样？** CPU 可以取到预期指令，但随后的栈访问可能读写另一个线程的栈帧，甚至取走错误的返回地址。
3. **如果 B 在循环中被 IRQ 抢占，TCB 里 `context.pc` 一定指向被打断的循环吗？** 调度器返回点和异常返回点分开保存。恢复调度器之后，还要沿中断返回路径回到原来的循环。

**[下一课　调度器怎样选出下一个线程](03-scheduler.md)**　现在我们已经知道如何切换。把命令改成 `sched sample 5`，在 4 个在线 CPU 的配置下，槽位 0 和 4 都会分到 CPU0。加上 Shell，调度器如何决定下一个运行谁？从 [schedule_next_filtered](../../src/kernel_objects/scheduler.rs#L1956 "fn:schedule_next_filtered") 开始追。
