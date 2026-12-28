---
title: EL2 与第二阶段缺页
chapter: "15"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: c854693
verified_platform: QEMU 8.2.2 / TCG / virt GICv4 / Cortex-A710 / 1 vCPU / 2 GiB / GDB 15.1（镜像标识见实验记录）
status: verified
---

# 第 15 课　EL2 与第二阶段缺页

[学习首页](README.md) · [上一课　虚拟化对照](14-virtualization.md) · [动手复现](#lab) · [手算页表](#walk) · [异常现场](#fault)

**CPU 读到一个还没映射的地址，谁来补上页表项？补好后，CPU 怎么知道该从哪条指令继续？**

这次用 SMROS 进入 EL1 后的第一条 `ldr` 做实验。先让它正常执行，再把它读取的数据换到另一物理页，最后故意留空一个页表项。三次都从同一个镜像冷启动，执行同一条指令。

| 实验 | 第二阶段配置 | 第一次执行 `ldr` | 最终 `x1` |
| --- | --- | --- | --- |
| A　原始启动 | 关闭 | 直接读到 BSS 起点 | `0x4a1f7000` |
| B　提前映射 | 开启，数据页已映射 | 直接读到另一页的标记值 | `0x1122334455667788` |
| C　缺页后补映射 | 开启，数据页表项无效 | 陷入 EL2，补表后重试 | `0x1122334455667788` |

在 C 中，CPU 把出错指令的地址保存在 `ELR_EL2`。实验里的 EL2 处理代码只补映射，保留这个地址。`eret` 返回 EL1 时，CPU 再执行一次原来的 `ldr`。这一次才读到数据。

**先分清代码归属。** A 直接运行 SMROS 的启动代码。B、C 由[配套 GDB 脚本](labs/stage2.py)向独立 QEMU 的临时 RAM 写入第二阶段页表和两小段 AArch64 指令，交给 QEMU TCG 模拟的 CPU 执行。SMROS 源码和磁盘上的镜像都保持原样。[上一课的 vm 命令](14-virtualization.md)没有调用这些实验代码。本课只运行到这条读指令完成，尚未实现一套可以启动完整客体的 Hypervisor。

<a id="lab"></a>

## 1. 先跑一遍

在 SMROS 仓库根目录执行。需要 `qemu-system-aarch64`、支持 Python 的 `gdb-multiarch` 和配套的 ARM64 镜像与 ELF。镜像准备方法见[学习首页](README.md)。本次沿用已有构建。

```bash
gdb-multiarch -nx -batch target/aarch64-unknown-none/release/smros -x docs/learning/labs/stage2.py
```

脚本会自动启动三台相互独立的 QEMU，逐台运行并结束。每台使用一个 vCPU、2 GiB RAM、`virtualization=on`，不挂磁盘和网卡。调试连接使用临时 Unix 套接字，无需另开终端或连接已有虚拟机。无需等待 Shell。看到三行 `PASS` 就完成了。每轮结束时 QEMU 可能打印 `terminating on signal 15`，这是脚本在收尾。

以下是本次输出节选，省略了反汇编和 GDB 的单步提示。

```text
[A]
  EL1 pc=0x40200124 HCR_EL2=0x80000000
  pc=0x40200128 x1=0x4a1f7000 PASS
[B]
  L3[0]=0x4020077f  L3[1]=0x7000477f
  EL1 pc=0x40200124 HCR_EL2=0x80000001
  pc=0x40200128 x1=0x1122334455667788 PASS
[C]
  L3[0]=0x4020077f  L3[1]=0x0
  EL1 pc=0x40200124 HCR_EL2=0x80000001
  EL2 pc=0x70003400 ESR=0x93c18007 ELR=0x40200124
  FAR=0x402015a0 HPFAR=0x402010 IPA=0x402015a0
  L3[1]=0x7000477f
  retry pc=0x40200124
  pc=0x40200128 x1=0x1122334455667788 PASS
```

先比较 B、C 的第一行。**两组只改动了 `L3[1]` 的初始内容。** B 已经填好了映射，C 从 0 开始。两组最终读出的值一致，C 多经历了一次异常。

## 2. 为什么选择这条指令？

从 [CPU0 启动代码](../../src/kernel_lowlevel/ARM64/boot.rs#L96 "line:msr     hcr_el2, x2") 往下读。SMROS 设置好 EL1 栈和返回状态，接着准备清零 BSS，也就是存放未显式初始化的静态变量等内容的区域。

<!-- source: src/kernel_lowlevel/ARM64/boot.rs -->
```asm
    ldr     x2, =8f
    msr     elr_el2, x2
    mov     x2, #0x3c5
    msr     spsr_el2, x2
    eret
8:

    // Clear BSS section
    ldr     x1, =__bss_start
    ldr     x2, =__bss_end
```

汇编源码中的 `ldr x1, =__bss_start` 是伪指令。它要把一个地址放进 `x1`。在这份 ELF 里，汇编器把这个地址作为一个 64 位常量放进了附近的内存。CPU 执行 `ldr` 时要到那里**读出地址值**。

<!-- trace -->
```asm
0x40200120    eret
0x40200124    ldr x1, 0x402015a0
0x40200128    ldr x2, 0x402015a8
```

| 数值 | 它回答的问题 |
| --- | --- |
| `0x40200124` | 从哪里取出这条 `ldr` 指令？ |
| `0x402015a0` | 指令要从哪里读 8 字节数据？ |
| `0x4a1f7000` | 这 8 字节原来存的是什么？即链接脚本定义的 [__bss_start](../../linker/kernel.ld#L38 "line:__bss_start = .;") |

这三个数里，前两个正好分属相邻的两个 4 KiB 页。我们可以让 CPU 顺利取到指令，同时让它读不到数据。这样触发的是**数据访问异常**，便于区分取指失败和读数据失败。

为什么每轮都要在 `0x40200128` 停下？B、C 已经把 `x1` 换成了教学用的标记值。后续启动代码还要用它作为 BSS 起点，实验也只为 EL1 映射了两页。继续启动无法得到有效的 SMROS 运行环境。

## 3. EL2 进入 EL1 之前，还要准备什么？

[第 14 课](14-virtualization.md#stage2)已经区分了两阶段转换。这里为了看清第二阶段，选在 SMROS 开启第一阶段 MMU 之前停下。脚本会检查 `SCTLR_EL1.M=0`，本机 GDB 把这个寄存器显示为 `SCTLR`。

```text
A    EL1 访问 0x402015a0   ──────────────────────→   PA 0x402015a0
B/C  EL1 访问 0x402015a0   →   IPA 0x402015a0   →   PA 0x700045a0
                             第一阶段关闭          第二阶段建立映射后
```

第一阶段关闭，地址数值直接成为第二阶段的输入。**关掉客体自己的地址转换，EL2 仍能决定客体最终访问哪一页。** 这也是 Hypervisor 能管理刚上电、尚未建立自己页表的客体的原因。参见 Arm [第二阶段地址转换](https://developer.arm.com/-/media/Arm%20Developer%20Community/PDF/Learn%20the%20Architecture/Armv8-A%20virtualization.pdf#page=10)。

在 [install_stage2](labs/stage2.py#L62 "line:def install_stage2(missing, vector=None):") 中，GDB 先准备页表和通用寄存器，再把 PC 临时指向 `0x70003800`。下面是实验 C 打印的初始化代码。

<!-- trace -->
```asm
0x70003800    dsb sy
0x70003804    msr vttbr_el2, x0
0x70003808    msr vtcr_el2, x1
0x7000380c    msr vbar_el2, x2
0x70003810    msr hcr_el2, x3
0x70003814    isb
0x70003818    br x6
```

| 寄存器 | 写入值 | 本课用途 |
| --- | --- | --- |
| [VTTBR_EL2](https://arm.jonpalmisc.com/latest_sysreg/AArch64-vttbr_el2) | `0x70000000` | 第二阶段根表的物理地址，本次 VMID 为 0 |
| [VTCR_EL2](https://arm.jonpalmisc.com/latest_sysreg/AArch64-vtcr_el2) | `0x80023559` | 规定硬件如何查表。本次使用 4 KiB 粒度、39 位 IPA、40 位输出地址宽度，从 L1 开始查找 |
| [VBAR_EL2](https://arm.jonpalmisc.com/latest_sysreg/AArch64-vbar_el2) | `0x70003000` | EL2 异常向量表基址。本实验只放置一个用得到的入口 |
| [HCR_EL2](https://arm.jonpalmisc.com/latest_sysreg/AArch64-hcr_el2) | `0x80000001` | 保留原有第 31 位，置第 0 位 `VM`，启用第二阶段转换 |

`x6` 里是 `0x40200120`。`br x6` 跳回 SMROS 自己的 `eret`，此时仍在 EL2。执行 `eret` 后才到达 EL1 的 `0x40200124`。脚本会检查每次跳转的 PC 和当前异常级别。

<a id="walk"></a>

## 4. 手算一次第二阶段查表

**页表是谁创建的，什么时候创建，存在哪里？** 本实验由脚本在 CPU0 第一次执行 `eret` 之前，把三页表写进 QEMU 模拟的物理 RAM。CPU 负责按配置查表。真正的 Hypervisor 会自行分配和管理这些页，不能随意照搬本课的固定地址。

每张表占 4096 字节，每项 8 字节，共 512 项。选择其中一项需要 9 位。`VTCR_EL2.T0SZ=25`，所以输入宽度为 `64 - 25 = 39` 位。用三组 9 位索引加上 12 位页内偏移，正好用完这 39 位。

```text
IPA 位段       [38:30]    [29:21]    [20:12]     [11:0]
                L1         L2         L3         页内偏移
取指 40200124    1          1          0          0x124
读数 402015a0    1          1          1          0x5a0
```

先用实验 B 的 `0x402015a0` 走一遍。每个索引都等于 1，表项地址都要在当前表基址上加 `1 × 8`。

| 查哪一项 | 表项所在 PA | 表项内容 | 下一步 |
| --- | --- | --- | --- |
| `L1[1]` | `0x70000008` | `0x70001003` | 去 `0x70001000` 找 L2 |
| `L2[1]` | `0x70001008` | `0x70002003` | 去 `0x70002000` 找 L3 |
| `L3[1]` | `0x70002008` | `0x7000477f` | 取输出页基址 `0x70004000` |

前两项指向下一级表。最后一项描述数据页。低 12 位里的 `0x77f` 含有效页标志、内存属性、只读权限、共享属性和访问标志。按本配置去掉这 12 位，再加回 IPA 的页内偏移。

```text
0x7000477f & ~0xfff  = 0x70004000
0x70004000 + 0x5a0   = 0x700045a0
内存中的 8 字节       = 0x1122334455667788
```

取指路径只在最后一级分开。`L3[0] = 0x4020077f`，输出页基址仍为 `0x40200000`。因此三轮都在执行原来的 `ldr`，只是它最终读到的物理位置发生了变化。

**再看实验 C。** 三张页表都已经存在，标记值也已写到物理 RAM，唯一缺少的是 `L3[1]` 的有效映射。异常处理中没有新建页表，也没有分配数据页。这里按需完成的是**填一条叶子表项**。这可以和[第 7 课](07-mmu-virtual-memory.md)里按需创建下级页表、按需分配数据页的讨论对照起来。

<a id="fault"></a>

## 5. 读懂 EL2 收到的异常

对照脚本的 [retry_fault](labs/stage2.py#L122 "line:def retry_fault():")。执行第一次 `ldr` 后，PC 没有前进到 `0x40200128`，而是到了 `0x70003400`。这是来自较低异常级别、以 AArch64 运行的同步异常入口，地址为 `VBAR_EL2 + 0x400`。参见 Arm [异常向量表](https://developer.arm.com/-/media/Arm%20Developer%20Community/PDF/Learn%20the%20Architecture/Exception%20model.pdf#page=16)。

### 第一个问题，哪里出了错？

从 [ESR_EL2](https://arm.jonpalmisc.com/latest_sysreg/AArch64-esr_el2) 的实测值 `0x93c18007` 中提取几个字段。

| 字段 | 本次值 | 含义 |
| --- | --- | --- |
| `EC = (ESR >> 26) & 0x3f` | `0x24` | 较低异常级别发生 Data Abort |
| `DFSC = ESR & 0x3f` | `0x07` | 第 3 级地址转换失败，与无效的 `L3[1]` 吻合 |
| `WnR`，第 6 位 | `0` | 读访问 |
| `S1PTW`，第 7 位 | `0` | 此次出错的是数据读取，未发生在第一阶段查表过程中 |
| `FnV`，第 10 位 | `0` | 本例可使用 `FAR_EL2` 中的地址 |

### 第二个问题，应该补哪一项？

`ELR_EL2=0x40200124` 指向那条需要重试的指令。`FAR_EL2=0x402015a0` 记录这次访问出错的地址。还要看 [HPFAR_EL2](https://arm.jonpalmisc.com/latest_sysreg/AArch64-hpfar_el2)，它在本次第二阶段转换异常中提供 IPA 页号。

```text
实测 HPFAR_EL2                     0x402010
取出本配置使用的 IPA 页号           (0x402010 >> 4) & 0x7ffffff = 0x40201
恢复页基址                         0x40201 << 12 = 0x40201000
从 FAR_EL2 取页内偏移              0x402015a0 & 0xfff = 0x5a0
合并得到 IPA                       0x40201000 + 0x5a0 = 0x402015a0
```

结果正是第 4 节查过的 `L3[1]`。这里 `FAR_EL2` 和 IPA 数值相同，原因是第一阶段没有开启。如果客体已经启用自己的页表，出错 VA 和 IPA 可以完全不同。上面的算法限于本次 39 位 IPA、4 KiB 页和已确认的普通读访问转换故障。处理其他异常前要重新核对故障类别和寄存器有效性。

### 第三个问题，谁补映射，谁重试？

GDB 负责检查寄存器并控制单步。**真正写入页表项的是 EL2 执行的第一条 `str`。** 为了只观察这个动作，脚本提前将 `x4` 设为表项地址 `0x70002008`，将 `x5` 设为新表项 `0x7000477f`。下面是这段临时异常处理代码的实测反汇编。

<!-- trace -->
```asm
0x70003400    str  x5, [x4]
0x70003404    dsb  sy
0x70003408    tlbi vmalls12e1is
0x7000340c    dsb  sy
0x70003410    isb
0x70003414    eret
```

1. **补表。** 第一次单步后，GDB 从物理地址 `0x70002008` 读回 `0x7000477f`。数据页本身没有变化。
2. **同步转换状态。** 实验采用范围较大的 [TLBI VMALLS12E1IS](https://www.df.lth.se/~getz/ARM/SysReg/AArch64-tlbi-vmalls12e1is.html)，针对当前 VMID 的 EL1/EL0 两阶段转换缓存做失效处理。前后的屏障让表项写入和失效操作按序完成。这里没有测量更小的必要失效范围。
3. **重试。** 处理代码没有修改 `ELR_EL2`。`eret` 使用异常保存的地址和状态，回到 EL1 的 `0x40200124`。再次执行 `ldr` 后，`x1` 得到标记值，PC 才变成 `0x40200128`。

如果处理程序直接给 `ELR_EL2` 加 4 会怎样？那就跳过了尚未完成的读取，`x1` 也得不到标记值。遇到异常时，应该先判断**原操作是否已经完成**。若 Hypervisor 已经模拟了整条 MMIO 读指令并写好了目标寄存器，重新执行反而可能重复访问设备。

## 6. 这离完整的 Hypervisor 还有多远？

本次实验实际执行了进入 EL1、异常返回 EL2、修改第二阶段页表和重新进入 EL1 的指令。为了能逐步看清这条路径，脚本替 Hypervisor 做了几件事。

| 本实验的简化 | 通用实现需要解决的问题 |
| --- | --- |
| 借用 `x0–x6` 传递已知参数 | 陷入时保存客体现场，切回去时恢复，避免破坏客体寄存器 |
| 只准备一个已知异常入口，由 GDB 在继续前检查故障 | 建立异常向量表和异常栈，区分取指、读写、权限错误、中断等原因 |
| 预先指定数据页和表项 | 根据故障 IPA 查找 VM 的内存区域，核对权限，决定分配、映射、模拟设备或拒绝访问 |
| 单个 vCPU，只验证一条指令 | 多核同步、VMID 和 TLB 管理、调度、定时器、虚拟中断等仍需独立验证 |

回到开头的问题。**CPU 检测这次缺页，EL2 软件补上映射，CPU 根据保存的返回地址重试。** 本课观察到了这个过程，也看到了为什么只创建一个 Guest 或 vCPU 句柄还不够。

## 7. 实验记录与复核

平台为 QEMU 8.2.2 TCG、`virt,gic-version=4,virtualization=on`、Cortex-A710、1 vCPU、2 GiB RAM，使用 GDB 15.1。源码审核基线为 `c854693`，本轮未重新编译。实验只覆盖模拟 CPU 的这条路径，未在实体 ARM64 开发板运行。

```bash
elf=target/aarch64-unknown-none/release/smros
sha256sum kernel8.img "$elf"
nm -n "$elf" | grep -E ' (_start|__bss_start|__stack_top)$'
gdb-multiarch -nx -batch "$elf" -ex 'x/3i 0x40200120' -ex 'x/gx 0x402015a0'
```

```text
a1d10dd50b5c8add873ee978b7e016a341793b3716e3115f8686dbf7976ef5cd  kernel8.img
a7577b661a71b95ac6479b99cfafdfb6f70167f860ad5f2d5b9b971052319160  target/aarch64-unknown-none/release/smros
0000000040200000 T _start
000000004a1f7000 B __bss_start
000000005a3ec000 B __stack_top
```

[运行前检查](labs/stage2.py#L27 "line:def preflight():") 会对照镜像中的指令、常量和 ELF 符号。若换了构建，先核对 [链接起点](../../linker/kernel.ld#L7 "line:KERNEL_BASE = 0x40200000;")、CPU0 的 `eret` 和后续 `ldr`。若指令地址或常量池移位，要重新计算索引和页内偏移，并确认临时 RAM 的位置。若取指和取数已经落在同一页，本课通过留空一项来单独触发数据异常的条件就不再成立。

**[下一课　vCPU 上下文保存与恢复](16-vcpu-context.md)**　这次 EL2 可以借用 `x4` 和 `x5`，因为我们只执行一条已知指令。如果客体原先正用这两个寄存器做计算，EL2 怎样保存现场、运行自己的处理代码，最后把客体寄存器原样恢复？
