---
title: vCPU 上下文保存与恢复
chapter: "16"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: c854693
verified_platform: QEMU 8.2.2 / TCG / virt GICv4 / Cortex-A710 / 1 vCPU / 2 GiB / GDB 15.1（镜像标识见实验记录）
status: verified
---

# 第 16 课　vCPU 上下文保存与恢复

[学习首页](README.md) · [上一课　EL2 与第二阶段缺页](15-el2-stage2.md) · [动手复现](#lab) · [栈帧布局](#frame) · [对照 SMROS](#smros)

**读指令已经重试成功，为什么客体还可能算错？** 沿用上一课的第二阶段缺页实验，我们让 EL2 调用一个函数补页表。返回 EL1 后，`ldr` 读到了正确的数据，但客体的 `x4`、`x5` 和 `x30` 都变了。

假设客体把一个数组的地址放在 `x4`，正准备在下一条指令里用它。EL2 借用 `x4` 存放页表项地址，返回前忘了恢复。客体接下来就会拿着页表项地址去找数组。错误可能出现在缺页已经处理完之后。

这一课要做到两件事。第一，补上缺失的映射。第二，**在原指令重试之前，让客体看见它陷入 EL2 前的寄存器值**。我们用三组实验分别检查。

| 实验 | EL2 做了什么 | 回到 EL1，尚未重试 | 重试结果 |
| --- | --- | --- | --- |
| A　故意省去保存 | 直接调用补表函数 | `x4、x5、x30` 改变 | 读取成功 |
| B　保存并恢复 | 先把现场压入 EL2 栈，补表后恢复 | 31 个通用寄存器全部一致 | 读取成功 |
| C　验证栈中副本 | 在 B 的基础上，恢复前主动清零寄存器 | 31 个通用寄存器全部一致，客体栈指针、PC 和状态正确 | 读取成功 |

这次只跟踪**同一个 vCPU 的一次异常往返**。SMROS 提供启动代码和触发缺页的指令。实验脚本把临时的 EL2 处理代码写入 QEMU 的 RAM，CPU 执行其中的保存、补表、恢复和返回指令。实验不改动内核镜像，也没有给 [SMROS 的 vm 命令](14-virtualization.md)增加硬件虚拟化功能。

<a id="lab"></a>

## 1. 动手复现

在 SMROS 仓库根目录执行以下命令。需要 `qemu-system-aarch64`、支持 Python 的 `gdb-multiarch` 和与[第 15 课](15-el2-stage2.md#lab)配套的 ARM64 镜像、ELF。无需先运行上一课。

```bash
gdb-multiarch -nx -batch target/aarch64-unknown-none/release/smros -x docs/learning/labs/vcpu_context.py
```

[本课脚本](labs/vcpu_context.py)复用[上一课的启动与缺页检查](labs/stage2.py)。每组自动启动独立的单核 QEMU，不挂磁盘和网卡，使用临时 Unix 套接字调试。每轮在重试结束后退出，不进入 Shell。QEMU 打印的 `terminating on signal 15` 来自脚本结束本轮虚拟机的操作。

先看这几行实测输出。B 组还会打印处理函数的完整反汇编，后文逐段解释。

```text
[A]
  before retry pc=0x40200124 changed=x4,x5,x30
  after retry pc=0x40200128 x1=0x1122334455667788 PASS
[B]
  frame=0x70007ef0 slots=34/34 saved_x30=0x160000000000001e
  before retry pc=0x40200124 changed=none
  after retry pc=0x40200128 x1=0x1122334455667788 PASS
[C]
  cleared x0..x30, SP_EL1, ELR_EL2, SPSR_EL2
  frame=0x70007ef0 slots=34/34 saved_x30=0x160000000000001e
  before retry pc=0x40200124 changed=none
  after retry pc=0x40200128 x1=0x1122334455667788 PASS
```

**为什么 A 也显示 PASS？** A 用来复现错误。脚本要求恰好这三个寄存器变成预期的临时值，其余寄存器不变。`PASS` 表示这一组的预测得到了验证。判断客体现场是否完好，先读 `before retry` 那一行。

## 2. CPU 进入 EL2 时，自动保存了什么？

上一课为了演示补表，在启动前就把表项地址和内容放进了 `x4`、`x5`。本课把这两个参数移到 EL2 的临时内存，给客体的每个通用寄存器都填上不同的标记值。标记由 `0x1600000000000000` 加寄存器编号得到，所以 `x30` 的末尾是十六进制 `1e`。

在 [experiment](labs/vcpu_context.py#L91 "line:def experiment(mode):") 里，GDB 等 CPU 进入 EL1，填好标记，再单步执行 SMROS 的 [ldr x1, =__bss_start](../../src/kernel_lowlevel/ARM64/boot.rs#L114 "line:ldr     x1, =__bss_start")。和上一课一样，取指页已经映射，数据页对应的 `L3[1]` 留空。

```text
EL1h    PC = 0x40200124    SP = 0x5a3ec000    执行 ldr，数据访问失败
           ↓ CPU 接收同步异常
EL2h    PC = 0x70003400    SP = 0x70008000    尚未执行向量入口的第一条指令
```

在这两个停点，脚本分别读取 `x0–x30`，结果全部相同。再看系统寄存器和栈指针。

| 状态 | 本次观测 | 谁负责 |
| --- | --- | --- |
| `ELR_EL2` | `0x40200124` | CPU 记录异常返回地址，本次需要重试原指令 |
| `SPSR_EL2` | `0x3c5` | CPU 保存异常发生前的 PSTATE，本例返回 EL1h |
| `ESR_EL2` | `0x93c18007` | CPU 记录异常原因，含义见[上一课的故障解码](15-el2-stage2.md#fault) |
| 当前 `sp` | 从客体的 `SP_EL1` 切换到 `SP_EL2` | 实验提前设好两边的栈指针，CPU 进入 EL2h 时选用 EL2 栈 |
| `x0–x30` | 仍是客体原值 | EL2 处理程序使用这些寄存器前，要保护仍需保留的值 |

CPU 记录了从哪里返回、返回时处于什么状态。通用寄存器还留在原处，**硬件没有把它们复制到栈上**。如果 EL2 的第一条指令就把 `x0` 改了，后面再保存 `x0` 也只能保存改过的值。参见 Arm [《Exception model》第 5 节](https://developer.arm.com/-/media/Arm%20Developer%20Community/PDF/Learn%20the%20Architecture/Exception%20model.pdf#page=13)。

## 3. 实验 A　为什么多坏了一个 x30？

EL2 向量入口先用 `b` 跳到 `0x70006000`。A 组省略了保存步骤，到达这里就用 `bl` 调用补表函数。函数的核心指令如下，省略了上一课讲过的屏障和 TLB 失效操作。

<!-- trace -->
```asm
0x70006400    ldr x4, 0x70006500
0x70006404    ldr x5, 0x70006508
0x70006408    str x5, [x4]
0x7000641c    ret
```

从这几行能看出 `x4` 和 `x5` 的用途。`x4` 指向 `L3[1]`，`x5` 是即将写入的有效页表项。代码里没有一行显式写 `x30`。它为什么也变了？

```text
  before fault x4=0x1600000000000004 x5=0x1600000000000005 x30=0x160000000000001e
  after ret x4=0x70002008 x5=0x7000477f x30=0x70006004
  after eret x4=0x70002008 x5=0x7000477f x30=0x70006004
```

关键在两个不同的返回地址。沿着 A 组的执行顺序看。

| 指令 | 控制流 | 返回地址在哪里 |
| --- | --- | --- |
| [bl](https://arm.jonpalmisc.com/latest_aarch64/bl) | 从 `0x70006000` 调用 `0x70006400` 的补表函数 | 把下一条指令地址 `0x70006004` 写进 `x30` |
| [ret](https://arm.jonpalmisc.com/latest_aarch64/ret) | 从补表函数回到 EL2 调用者 | 默认读取 `x30`，跳到 `0x70006004` |
| [eret](https://arm.jonpalmisc.com/latest_aarch64/eret) | 从 EL2 回到 EL1 | 根据 `ELR_EL2` 和 `SPSR_EL2` 恢复 PC 和状态，回到 `0x40200124` |

所以，即使客体的 `x30` 已被覆盖，`eret` 仍能回到正确的指令。若客体原来正用 `x30` 保存自己的函数返回地址，故障可能要等到客体稍后执行 `ret` 才暴露。本实验到重试完成就停止，没有让客体继续运行到那一步。

<a id="frame"></a>

## 4. 实验 B　把客体现场放到 EL2 栈上

这次在 `bl` 之前插入 [save_frame](labs/vcpu_context.py#L30 "line:def save_frame():")，在 `ret` 之后插入 [restore_frame](labs/vcpu_context.py#L42 "line:def restore_frame():")。这里的**栈帧**就是 EL2 在自己栈上留出的一段内存，保存这次进入异常前的状态。

### 先算大小

`x0–x30` 共 31 项，加上 `SP_EL1`、`ELR_EL2`、`SPSR_EL2`，合计 34 项。每项 8 字节，`34 × 8 = 272 = 0x110`，恰好是 16 的倍数。EL2 栈向低地址增长。

```text
栈顶       0x70008000
减去          0x110
新 sp      0x70007ef0
```

| 相对新 sp 的偏移 | 本次内存地址 | 保存的值 |
| --- | --- | --- |
| `0x000`、`0x008` | `0x70007ef0`、`0x70007ef8` | 客体 `x0`、`x1` |
| `0x020`、`0x028` | `0x70007f10`、`0x70007f18` | 客体 `x4`、`x5` |
| `0x0f0` | `0x70007fe0` | 客体 `x30 = 0x160000000000001e` |
| `0x0f8` | `0x70007fe8` | `SP_EL1 = 0x5a3ec000` |
| `0x100` | `0x70007ff0` | `ELR_EL2 = 0x40200124` |
| `0x108` | `0x70007ff8` | `SPSR_EL2 = 0x3c5` |

表中只列了部分通用寄存器，每个 `xN` 的位置都可以用 `sp + N × 8` 算出来。例如 `x19` 在 `0x70007ef0 + 0x98 = 0x70007f88`。脚本用 [check_frame](labs/vcpu_context.py#L84 "line:def check_frame(guest_sp, pstate):") 逐项读回全部 34 个值。

### 先保存，才能借用

下列反汇编节选自 B 组。`stp` 一次保存一对寄存器，中间省略了 `x6–x29` 的存储。

<!-- trace -->
```asm
0x70006000    sub sp, sp, #0x110
0x70006004    stp x0, x1, [sp]
0x70006008    stp x2, x3, [sp, #16]
0x7000600c    stp x4, x5, [sp, #32]
0x70006040    mrs x0, sp_el1
0x70006044    stp x30, x0, [sp, #240]
0x70006048    mrs x0, elr_el2
0x7000604c    mrs x1, spsr_el2
0x70006050    stp x0, x1, [sp, #256]
0x70006054    bl  0x70006400
```

这里有个先后顺序。第一对 `stp` 已经保护了客体的 `x0`、`x1`，后面才可以借它们读取系统寄存器。`bl` 改写 `x30` 之前，客体原来的 `x30` 也已经放进了 `sp + 0xf0`。

### 先用完临时寄存器，再恢复它们

`ret` 回到 `0x70006058`，此时仍在 EL2。`ldp` 一次取回两个值。下列节选省略了中间几组加载。

<!-- trace -->
```asm
0x70006058    ldp x0, x1, [sp, #256]
0x7000605c    msr elr_el2, x0
0x70006060    msr spsr_el2, x1
0x70006064    ldp x30, x0, [sp, #240]
0x70006068    msr sp_el1, x0
0x7000609c    ldp x4, x5, [sp, #32]
0x700060a4    ldp x0, x1, [sp]
0x700060a8    add sp, sp, #0x110
0x700060ac    eret
```

恢复系统寄存器时还要用到 `x0`、`x1`，所以最后才取回它们的客体原值。`add sp` 释放的是 EL2 的栈帧。等 `eret` 返回 EL1h，当前栈指针才重新变成 `0x5a3ec000`。

B 组函数返回后，`x30` 临时变成 `0x70006058`。回到客体时，它已经恢复为 `0x160000000000001e`。这正是我们想保护的两个不同的返回位置。

## 5. 实验 C　怎样证明恢复真的生效了？

B 组里，补表函数没有用到 `x19`。即使漏掉恢复 `x19`，它也可能恰巧保留原值。我们需要一种能发现这种遗漏的实验。

C 组在 `ret` 之后、恢复之前执行 [clear_state](labs/vcpu_context.py#L54 "line:def clear_state():")。临时 EL2 代码把 `x0–x30`、`SP_EL1`、`ELR_EL2`、`SPSR_EL2` 清零，再把 `SP_EL1` 读回 `x0` 供检查。此时 CPU 仍在 EL2h，用的是 `SP_EL2`，所以它还能找到刚才保存的栈帧。

```text
  frame=0x70007ef0 slots=34/34 saved_x30=0x160000000000001e
  after ret x4=0x70002008 x5=0x7000477f x30=0x70006058
  cleared x0..x30, SP_EL1, ELR_EL2, SPSR_EL2
  frame=0x70007ef0 slots=34/34 saved_x30=0x160000000000001e
  after eret x4=0x1600000000000004 x5=0x1600000000000005 x30=0x160000000000001e
  before retry pc=0x40200124 changed=none
  after retry pc=0x40200128 x1=0x1122334455667788 PASS
```

观察两次 `slots=34/34`。第一次确认保存的数据正确，第二次确认清零寄存器后栈帧仍然完整。恢复后，脚本先核对 EL2 栈已回到栈顶、返回地址和返回状态正确，才允许执行 `eret`。

**如果真的漏掉一对寄存器，脚本能发现吗？** 我们在临时副本中把恢复 `x18、x19` 的 `ldp` 换成一条 `nop`，保持其他指令地址不变。A、B 仍然通过，C 在重试前停下并报告 `x18 实测 0x0，预期 0x1600000000000012`。这说明只靠一次正常补表，确实会漏掉某些恢复错误。配套脚本保留完整的恢复指令。

### 为什么要在重试前后各检查一次？

拿 `x1` 举例。它既是客体正在使用的寄存器，又是这条 `ldr` 的目标寄存器。

| 时刻 | `PC` | `x1` 应该是多少 |
| --- | --- | --- |
| 触发异常前 | `0x40200124` | `0x1600000000000001`，客体标记 |
| `eret` 刚返回，尚未重试 | `0x40200124` | `0x1600000000000001`，仍是原值 |
| `ldr` 重试成功 | `0x40200128` | `0x1122334455667788`，从数据页读取的值 |

只检查最后一行会漏掉两类错误。其一，恢复时即使写坏了 `x1`，紧接着的 `ldr` 也会覆盖它。其二，A 组已经证明，即使目标寄存器正确，其他寄存器仍可能损坏。所以脚本在 `eret` 后先对照全部寄存器，再执行一次 `ldr`，只更新 `x1` 的预期值，重新检查全部通用寄存器。

<a id="smros"></a>

## 6. 回到 SMROS 源码，谁也在做类似的工作？

重读[第 9 课](09-system-calls.md)里的 [lower_sync_a64](../../src/kernel_lowlevel/ARM64/boot.rs#L552 "asm:lower_sync_a64") 和 [restore_lower_el_frame](../../src/kernel_lowlevel/ARM64/boot.rs#L640 "asm:restore_lower_el_frame")。它们负责从较低异常级别进入 SMROS 的 EL1，再返回。下面节选了系统调用路径中的几条指令。

<!-- excerpt: src/kernel_lowlevel/ARM64/boot.rs -->
```asm
lower_sync_a64:
    sub     sp, sp, #0x310
    stp     x0, x1, [sp, #0]
    stp     x4, x5, [sp, #32]
    stp     x30, xzr, [sp, #240]
    stp     q0, q1, [sp, #0x100]
    bl      handle_syscall_simple
    str     x0, [sp, #0]
restore_lower_el_frame:
    ldp     x0, x1, [sp, #0]
    ldp     x30, xzr, [sp, #240]
    add     sp, sp, #0x310
    eret
```

两个差别值得自己沿着代码走一遍。

- **为什么 SMROS 留了 `0x310` 字节？** 前 `0x100` 放通用寄存器与填充，接着用 `0x200` 放 32 个 128 位的 `q` 寄存器，再用 `0x10` 放 `FPCR` 和 `FPSR`。本课的 `0x110` 帧只覆盖演示所需的整数和返回状态。两种布局中 `sp + 0x100` 的含义完全不同。
- **为什么在 `bl` 后主动覆盖 `[sp, #0]`？** 这个位置原来保存用户的 `x0`。系统调用约定通过 `x0` 交付结果，所以内核把结果写回栈帧，稍后一起恢复给用户。缺页实验中，数据应由重试成功的 `ldr` 产生，处理程序只需让原指令有条件再次执行。

再对照[第 2 课的线程切换](02-thread-context.md)。[context_switch](../../src/kernel_lowlevel/ARM64/context_switch.S#L34 "asm:context_switch") 在切换路径里把 `x19–x30` 等寄存器放进线程控制块。它有明确的函数调用边界。客体触发数据异常时，当前指令没有主动调用 Hypervisor，也就没有事先为这次调用腾出临时寄存器。两处代码保存哪些状态，要结合它们从哪里接手执行来理解。

## 7. 这离两个 vCPU 轮流运行还有多远？

本课的 EL2 栈帧从异常入口开始存在，到 `add sp, sp, #0x110` 后就可以被下次异常复用。它适合处理完一次异常立即返回原客体。如果处理完 A 的异常后想先运行 B，就得保证 A 的现场在整个等待期间仍然有效。

一种做法是给每个 vCPU 单独保留上下文，把需要跨调度保存的状态写进去。再次选择 A 时，先找回 A 的上下文，再恢复执行。还要考虑本实验没有切换的状态，包括客体 EL1 系统寄存器、浮点和向量寄存器、虚拟定时器、中断状态，以及所属 VM 的第二阶段地址空间。详见[第 14 课的对照表](14-virtualization.md#vcpu)。

**实验记录。** 使用 QEMU 8.2.2 TCG、`virt,gic-version=4,virtualization=on`、Cortex-A710、1 vCPU、2 GiB RAM 和 GDB 15.1。使用与[第 15 课](15-el2-stage2.md)相同的已有文件，未重新编译，未在实体开发板验证。复核时可在仓库根目录执行以下命令。

```bash
sha256sum kernel8.img target/aarch64-unknown-none/release/smros
```

```text
a1d10dd50b5c8add873ee978b7e016a341793b3716e3115f8686dbf7976ef5cd  kernel8.img
a7577b661a71b95ac6479b99cfafdfb6f70167f860ad5f2d5b9b971052319160  target/aarch64-unknown-none/release/smros
```

脚本依赖当前镜像的启动布局。若[运行前检查](labs/stage2.py#L27 "line:def preflight():")报告不一致，先用第 15 课的命令核对 CPU0 的 `eret`、后续 `ldr` 与常量池的位置。本次还使用临时 RAM 中的 `0x70006000` 至 `0x70007fff` 存放实验指令、参数和 EL2 栈。

**下一课的问题**　让 A 和 B 共用一个模拟 CPU，各自反复对一个寄存器加 1。怎样从运行轨迹里看出每次恢复都取到了正确的 vCPU 现场？
