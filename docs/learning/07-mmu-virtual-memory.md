---
title: MMU、虚拟地址与写时复制
chapter: "07"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: c854693
verified_platform: QEMU 8.2.2 / virt GICv4 / Cortex-A710 / 4 vCPU / 2 GiB / c854693-dirty（文件标识见实验记录）
status: verified
---

# 第 07 课　MMU、虚拟地址与写时复制

[学习首页](README.md) · [上一课　物理内存管理](06-physical-memory.md) · [实验 A　手算一条指令的地址](#lab) · [实验 B　比较父子进程](#fork)

**只给出一个虚拟地址，无法确定它对应的物理内存。还要知道 CPU 正在用哪张页表，以及这次访问是读、写还是取指。** 前者决定去哪里查映射，后者决定是否允许访问。

先看实验 B 中父子进程同时存在时的两次查表。每一行都用相同的虚拟地址分别查两张表。

| 查哪块内存 | 虚拟地址 VA | 父进程物理地址 PA | 子进程物理地址 PA |
| --- | --- | --- | --- |
| 用户栈上的一个位置 | `0x1fffeb30` | `0x5a467b30` | `0x5a490b30` |
| 共享计数器 | `0x121ce000` | `0x5a462000` | `0x5a462000` |

第一行解释了为什么子进程改自己的栈不会覆盖父进程的栈。第二行解释了为什么子进程能通过一块共享内存把进度告诉父进程。先从[第六课](06-physical-memory.md)已经找到的根页表出发，学会自己算出这张表。

## 1. 先找到 CPU 使用的页表

程序的 PC 和指针给出虚拟地址（VA）。内核在 RAM 中建立页表，把根页表的物理地址写入寄存器。内存管理单元（MMU）根据这些设置把虚拟地址转换为物理地址（PA），并检查访问权限。硬件可以从 TLB 缓存取得已有的转换结果。下面手工查表是为了还原映射关系，实际执行每条指令时未必都要读取三级页表。

### 启动时建立的映射

[mmu::init](../../src/kernel_lowlevel/mmu.rs#L739 "fn:init") 创建启动地址空间，[install_stage1_translation](../../src/kernel_lowlevel/ARM64/cpu.rs#L148 "fn:install_stage1_translation") 设置转换参数并启用 MMU。本次 ARM64 镜像在启动 `hello.elf` 前读到以下寄存器。

| 寄存器 | 观测值 | 本课用到的含义 |
| --- | --- | --- |
| `SCTLR_EL1`，GDB 显示 `SCTLR` | `0x30c5183d` | 位 0 即 M 为 1，地址转换已启用 |
| `TCR_EL1` | `0x200803519` | `T0SZ=25`，低地址区使用 `64 - 25 = 39` 位 VA。`TG0=00`，粒度为 4 KiB。`EPD1=1`，禁用 TTBR1 的页表遍历 |
| `MAIR_EL1` | `0x4ff` | 属性索引 0 对应普通内存，索引 1 对应设备内存 |
| `TTBR0_EL1` | `0x5a3f4000` | 切换前的页表根 |
| `HCR_EL2` | `0x80000000` | 位 0 即 VM 为 0，本次没有启用 EL2 的 Stage-2 转换 |

本课只讨论这里的 Stage-1。QEMU 参数 `virtualization=on` 让虚拟 CPU 支持 EL2，是否启用第二阶段转换还要看运行时配置。下文的物理地址都在 QEMU 模拟的机器内，不代表宿主机的物理地址。

### 页表由谁创建，保存在什么地方？

**内核负责建表，MMU 负责用表。** 页表占用普通物理 RAM。这里的每张表占一个 4 KiB 页帧，装有 512 个 8 字节描述符。CPU 的 `TTBR0_EL1` 保存当前根表的物理基址等信息。下级表可以分散在不同页帧里，上级表项记录去哪里找下一张表。

| 时机 | 谁做什么 |
| --- | --- |
| CPU0 启动 | [kernel_main](../../src/main.rs#L587 "fn:kernel_main") 先初始化物理内存，再进入 `mmu::init`。[PageTableManager::new](../../src/kernel_lowlevel/mmu.rs#L401 "line:pub fn new() -> Option<Self> {") 创建带 RAM、串口、GIC 等映射的启动地址空间。副核在 [secondary_cpu_entry](../../src/kernel_lowlevel/ARM64/smp.rs#L579 "fn:secondary_cpu_entry") 中装入同一个启动根 |
| Shell 执行 `run` | 启动线程调用 [register_root](../../src/syscall/linux_process_memory.rs#L1751 "fn:register_root")，[install_process_memory](../../src/syscall/linux_process_memory.rs#L1766 "fn:install_process_memory") 为这个进程新建带内核映射的地址空间，登记到进程内存记录中。此时 CPU 仍可以用旧表执行内核代码 |
| 映射主程序、解释器、用户栈 | 内核沿着目标 VA 的索引查表，缺哪一级就补哪一级，填好映射后再切换到新根 |
| 地址空间回收 | 页表核心的 [Drop](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L1266 "fn:drop") 遍历记录的页表页帧号，逐个释放引用。[release_table](../../src/kernel_lowlevel/memory.rs#L515 "fn:release_table") 在最后一个引用释放时归还页帧 |

两条创建路径最终都会进入 [Aarch64AddressSpaceCore::new](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L219 "line:pub(crate) fn new(mut backend: B) -> Result<Self, Aarch64AddressSpaceCoreError> {")。它先申请 L1 根表。[allocate_table](../../src/kernel_lowlevel/ARM64/user_address_space.rs#L29 "fn:allocate_table") 调用 [alloc_table](../../src/kernel_lowlevel/memory.rs#L479 "fn:alloc_table") 取得页帧，清零表项。`root_pfn` 和 `table_pfns` 供内核管理这些页，硬件查表时沿着内存里的描述符走。

### 三级页表是一次分配完的吗？

**三级描述的是查找深度。实际分配多少张表，取决于映射覆盖了哪些地址范围。** 本版用 [ensure_level_two_table](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L1188 "fn:ensure_level_two_table") 建立内核块映射所需的 L2 表，用 [ensure_leaf_table](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L1141 "fn:ensure_leaf_table") 为普通用户页找到 L3 表。沿途遇到空表项就分配子表并把地址写回父表项，遇到已有的有效子表就复用。

```text
本次 hello.elf 的进程页表，进入 EL0 之前
L1 根表 0x5a3f8000
├─ [0] → L2 0x5a3fb000，包含设备映射和用户页表入口
│        ├─ [128] → L3 0x5a3fd000，主程序所在范围
│        ├─ [136] → L3 0x5a427000，解释器所在范围
│        └─ [255] → L3 0x5a44c000，用户栈所在范围
├─ [1] → L2 0x5a3f9000，覆盖第一段 1 GiB RAM
└─ [2] → L2 0x5a3fa000，覆盖第二段 1 GiB RAM
```

每张 L3 表可覆盖 `512 × 4 KiB = 2 MiB`。例如，已经映射 `0x10000000` 后，再映射同一地址空间的 `0x10001000`，只需使用同一张 L3 表的下一个槽位。换到 `0x10200000` 就跨过 2 MiB 边界，若对应的 L2 槽位为空，才需新建一张 L3 表。新建表页和分配存放程序内容的数据页是两笔独立的内存开销。

**补充实测。** 用 7.1 的镜像在 `PageFrameAllocator::alloc_table`（`0x40271f74`）入口计数。到 `context_switch_start` 时，启动地址空间已申请 4 张表。在这里清零调试器计数，重新统计 `run /shared/hello.elf` 这条路径。

| 观察点 | 新地址空间累计申请的表页 | 主程序对应的 L2[128]，地址 `0x5a3fb400` |
| --- | ---: | --- |
| 第一次进入 `map_elf_image`，主程序尚未映射 | 4 | `0` |
| 第二次进入 `map_elf_image`，主程序已映射，准备装解释器 | 5 | `0x5a3fd003`，指向新分配的 L3 表 |
| `switch_to_el0` 入口 | 7 | 同一张 L3 表，解释器和用户栈各有另一张 L3 表 |

复查时可在 `map_elf_image`（本镜像 `0x402b1ecc`）两次命中时分别执行 `x/gx 0x5a3fb400`。这两个断点在 EL1，当前内核映射允许读取这段 RAM。第三个断点仍能看到旧的 `TTBR0_EL1=0x5a3f4000`，新根已准备在 `x2` 中。这里的“按需”发生在内核建立映射时。主程序入口的 L3 表在第一次取指前就已存在。后续动态加载和其他映射仍可能增加表页，7 张也不包含程序数据页。

### 启动程序时换了什么？

[ELF 启动线程](../../src/user_level/services/run_elf.rs#L261 "fn:run_elf_launcher_entry")调用 [switch_to_el0](../../src/user_level/apps/user_process.rs#L507 "fn:switch_to_el0")。传入的 `x0` 是动态加载器入口，`x1` 是用户 SP，`x2` 是新的页表根。[switch_to_user](../../src/kernel_lowlevel/ARM64/cpu.rs#L283 "fn:switch_to_user") 先装入非零的新根，再准备异常返回现场。

| 断点 | 当前模式 | `TTBR0_EL1` | 此时准备执行什么 |
| --- | --- | --- | --- |
| `switch_to_el0` 入口 | EL1h | `0x5a3f4000` | `x2=0x5a3f8000`，还没换根 |
| `eret` 前 | EL1h | `0x5a3f8000` | `ELR_EL1=0x1101aa00` |
| 动态加载器入口 | EL0t | `0x5a3f8000` | PC 为 `0x1101aa00` |
| 主程序入口 | EL0t | `0x5a3f8000` | PC 为 `0x10000640` |

**页表根已换，CPU 仍能继续执行内核代码。** 原因是新地址空间也保留了[内核的特权映射](../../src/kernel_lowlevel/ARM64/user_address_space.rs#L186 "fn:new_with_kernel_map_backend")。`eret` 才让本次执行从 EL1 返回 EL0。加载器和主程序在同一个地址空间里运行。

## 2. 用纸笔查出 hello.elf 第一条指令的位置

### 确认要查的是哪个入口

`readelf` 显示这份 `hello.elf` 是动态 PIE，文件中的入口值为 `0x640`。SMROS 以 [LINUX_MAIN_BASE](../../src/syscall/linux_process_memory_logic_shared.rs#L4 "const:LINUX_MAIN_BASE") 为主程序装载基址。内核在[初始栈](../../src/user_level/services/run_elf.rs#L822 "fn:build_initial_stack")的辅助向量 `AT_ENTRY` 中写入两者之和。

```text
主程序运行入口 = 0x10000000 + 0x640 = 0x10000640
```

[prepare_dynamic_loader](../../src/user_level/services/run_elf.rs#L502 "fn:prepare_dynamic_loader") 还会把解释器装到 [LINUX_INTERPRETER_BASE](../../src/syscall/linux_process_memory_logic_shared.rs#L5 "const:LINUX_INTERPRETER_BASE")。这解释了[第一课](01-boot-to-hello.md)里为何先看到 `0x1101aa00`。本次在两个入口都下断点，确认真正执行到主程序后才开始手算。

### 拆开地址

一张表占 4096 字节，每个描述符占 8 字节，所以一张表有 512 个槽位，选中一个需要 9 位。4 KiB 页内偏移需要 12 位。剩下的 `39 - 12 = 27` 位正好分成三组，分别用来索引 L1、L2 和 L3。

```text
   38            30 29            21 20            12 11             0
  ┌────────────────┬────────────────┬────────────────┬────────────────┐
  │   L1 索引 9 位  │   L2 索引 9 位  │   L3 索引 9 位  │ 页内偏移 12 位  │
  └────────────────┴────────────────┴────────────────┴────────────────┘
          0                128               0               0x640
```

与 [aarch64_table_indices](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L74 "fn:aarch64_table_indices") 对照，先右移使目标字段落到最低位，再用 `511`（即 `0x1ff`）取低 9 位。

<!-- source: src/kernel_lowlevel/aarch64_vm_logic_shared.rs -->
```rust
Some([
    (vaddr >> 30) & (AARCH64_TABLE_ENTRIES - 1),
    (vaddr >> 21) & (AARCH64_TABLE_ENTRIES - 1),
    (vaddr >> 12) & (AARCH64_TABLE_ENTRIES - 1),
])
```

39 位是这套页表的寻址配置。SMROS 给普通用户映射另设了[地址窗口](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L85 "fn:aarch64_user_range_valid")，范围为 `[0x10000000, 0x20000000)`。能拆出三个索引，不代表内核已为该地址建立映射。

### 先算表项地址，再读表项内容

这两个量最容易混淆。访问某一层时，用 `表基址 + 索引 × 8` 找到存放描述符的地址。读出 8 字节，检查类型后才知道应该进入下一张表，还是已经找到了数据。

| 层级 | 表项存放地址的计算 | GDB 读到的 64 位描述符 | 从描述符中提取的地址 |
| --- | --- | --- | --- |
| L1 | `0x5a3f8000 + 0 × 8 = 0x5a3f8000` | `0x000000005a3fb003` | L2 表基址 `0x5a3fb000` |
| L2 | `0x5a3fb000 + 128 × 8 = 0x5a3fb400` | `0x000000005a3fd003` | L3 表基址 `0x5a3fd000` |
| L3 | `0x5a3fd000 + 0 × 8 = 0x5a3fd000` | `0x002000005a3fc7c3` | 代码页基址 `0x5a3fc000` |

第六课留下的问题可以回答了。`0x5a3fb003` 末尾的 `003` 来自[表描述符](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L18 "fn:aarch64_table_descriptor")的两个低位。位 0 为 1 表示有效，L1 或 L2 的低两位为 `11` 表示下一张表。在 L3，同样的 `11` 表示一个 4 KiB 页。要结合层级判断。

对这份 L3 描述符使用本版的[地址掩码](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L15 "const:AARCH64_DESC_ADDR_MASK")。如果只清最低 12 位，最高部分的权限位会残留在结果里。

```text
    0x002000005a3fc7c3   L3 描述符
  & 0x0000fffffffff000   取物理页基址
  = 0x000000005a3fc000
  +              0x640   页内偏移保持不变
  = 0x000000005a3fc640   指令的物理地址
```

### 拿三个来源互相核对

本次 ELF 第一个可执行 `LOAD` 段的文件偏移和段内起始虚拟地址都为 0，故入口对应文件偏移也是 `0x640`。其他 ELF 需要用 `p_offset + (e_entry - p_vaddr)` 计算，并确认该位置在段的文件内容范围内。

| 读取位置 | 前 16 字节 |
| --- | --- |
| 宿主机 `host_shared/hello.elf` 偏移 `0x640` | `1f 20 03 d5 1d 00 80 d2 1e 00 80 d2 e5 03 00 aa` |
| QEMU 物理地址 `0x5a3fc640` | `1f 20 03 d5 1d 00 80 d2 1e 00 80 d2 e5 03 00 aa` |
| EL0 虚拟地址 `0x10000640` | `1f 20 03 d5 1d 00 80 d2 1e 00 80 d2 e5 03 00 aa` |

三处一致。GDB 将第一条指令反汇编为 `nop`，单步后 PC 从 `0x10000640` 前进到 `0x10000644`。程序始终使用虚拟 PC。

## 3. 为什么有时只查两级？

在实验 B 中，切到带有用户映射的父进程页表后，我们还查了内核入口 `0x40200000`。L2 就读到了 `0x0040000040200701`。低两位为 `01`，这是一个[内核块描述符](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L59 "fn:aarch64_supervisor_block_descriptor")。本版 [map_supervisor_range](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L703 "fn:map_supervisor_range") 用 2 MiB 块映射这段 RAM。

| L2 低两位 | 下一步 |
| --- | --- |
| `11` | 进入 L3，取 4 KiB 页基址并拼入 VA 的低 12 位 |
| `01` | 到达 2 MiB 块，取 `描述符 & 0x0000ffffffe00000`，再拼入 VA 的低 21 位 |
| 位 0 为 0 | 无效，停止查表 |

本例得到 `VA 0x40200000 → PA 0x40200000`。虚拟地址和物理地址数值相等，称为**恒等映射**。此时 MMU 仍然开启，权限检查照常生效。内核保留这段映射，就能在不同进程页表下访问相同的内核代码和栈。

### 如果没有 MMU，还能运行操作系统吗？

可以。物理内存分配、时钟中断、线程切换和调度都能在没有地址转换的系统中实现。下面假定没有其他地址转换层，讨论的是一种移植设计，本课没有关闭 SMROS 的 MMU 运行实验。

| 要解决的问题 | 无 MMU 系统的一种做法 |
| --- | --- |
| 代码和数据放在哪里 | 链接脚本把代码放到可执行的 Flash 或 RAM，把可写数据、堆和栈分配在 RAM。启动代码按布局复制已初始化数据，清零 BSS |
| 多个任务如何同时存在 | 同一地址空间里运行多个线程，各自保存寄存器并使用独立栈。若要分别装入独立程序，给它们划出不重叠的区域，用位置无关代码或装载时重定位处理地址 |
| 怎样限制越界访问 | 若芯片提供 MPU（内存保护单元），可以设置允许访问的地址区间及读、写、执行权限。MPU 通常不重映射地址。没有硬件保护时，可以限制为可信任务或使用受检查的运行环境，仅划分内存范围无法阻止任意指针越界 |
| 怎样处理进程私有数据 | 可显式分配并复制独立的缓冲区。这里利用只读页异常和重映射实现的写时复制依赖 MMU，移植时需要调整进程模型或复制策略 |

**为什么不能把当前 SMROS 的 MMU 直接关掉？** 本例主程序入口 VA 是 `0x10000640`，而指令实际放在 `0x5a3fc640`。在没有地址转换、没有其他重映射的条件下，CPU 会直接向 `0x10000640` 取指，甚至落在本机 RAM 起点 `0x40000000` 之前。移植时必须让链接或重定位后的入口、数据指针和栈地址与实际存放位置一致。内核某些区域使用恒等映射，不能据此推断整个用户程序也能原样运行。

## 4. 一条表项怎样控制读、写和执行？

[map_elf_page_runs](../../src/user_level/services/run_elf.rs#L666 "fn:map_elf_page_runs") 先创建可读写的临时映射。[map_elf_image](../../src/user_level/services/run_elf.rs#L616 "fn:map_elf_image") 复制段内容，再用 `sys_mprotect` 设置最终权限。来看看[用户页描述符](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L27 "fn:aarch64_user_page_descriptor")如何编码。

| 字段 | `hello.elf` 入口代码 | 普通可写用户栈 | 含义 |
| --- | --- | --- | --- |
| `AP[7:6]` | `11` | `01` | 前者允许 EL0 读，后者允许 EL0 读写 |
| `PXN[53]` | 1 | 1 | 禁止特权级从这些用户页取指 |
| `UXN[54]` | 0 | 1 | EL0 可以从入口代码取指，不能从这里的栈取指 |
| `AF[10]` | 1 | 1 | 访问标志，构造描述符时已设置 |

如果同时请求写和执行，本版会用 `executable && !writable` 决定最终执行权限。对内核块，`AP=00` 限制 EL0 访问。因此，一张根页表中可以既有用户代码又有内核代码。**映射存在和允许当前访问要分开判断。**

## 5. 同一个栈地址为什么能写出两份数据？

实验 B 使用仓库的 [g1_stopcont.c](../../tests/guest/g1_stopcont.c#L8 "line:int main(void)")。它在 `fork()` 前申请一个 [MAP_SHARED 匿名页](../../tests/guest/poc_common.h#L48 "line:static volatile unsigned *poc_shared_progress(void)")。子进程循环递增页内的计数器，父进程检查子进程暂停和恢复后计数是否继续增加。这给我们提供了两个同时存活的地址空间和一个已知的共享地址。

### 两个进程，两张根页表

父进程的根是 `0x5a3f8000`，子进程的根是 `0x5a463000`。[clone_for_fork](../../src/syscall/linux_process_memory.rs#L2140 "line:pub(crate) fn clone_for_fork(") 准备子进程地址空间，[子进程启动汇编](../../src/kernel_lowlevel/ARM64/context_switch.S#L235 "asm:start_linux_process_child") 在返回 EL0 前装入它的根。下面固定查询虚拟地址 `0x1fffeb30`，即本次创建子进程时保存的用户 SP。之后即使 SP 移动，仍然比较同一个虚拟地址。

| 观察时刻 | 父进程查到的 PA | 子进程查到的 PA |
| --- | --- | --- |
| 父进程刚进入 `clone` 系统调用 | `0x5a44cb30`，可写 | 尚未创建 |
| 子进程即将第一次返回 EL0 | `0x5a467b30`，可写 | `0x5a44cb30`，只读 |
| 子进程完成下述写操作后 | `0x5a467b30`，可写 | `0x5a490b30`，可写 |

这是写时复制（Copy-on-Write，COW）的一个实际例子。内核可以先让私有映射引用同一份内容，暂时去掉页表中的写权限。某一方需要写入时，再给它一份可写副本。本次在子进程第一次返回用户态前，父进程的映射已经改变。表中没有采到双方同时指向旧栈页的瞬间，下面跟踪的是**子进程这一次写入**。

### 哪条指令引发了异常？

在子进程的 [lower_sync_a64](../../src/kernel_lowlevel/ARM64/boot.rs#L552 "asm:lower_sync_a64") 入口，GDB 读到下面的现场。

```text
TTBR0_EL1 = 0x5a463000
ESR_EL1   = 0x9200004f
FAR_EL1   = 0x1fffec50
ELR_EL1   = 0x120d17ec
SP_EL0    = 0x1fffeb40
0x120d17ec    stp x23, x24, [sp, #272]
```

`stp` 要把两个 64 位寄存器依次写到内存。自己算一次目标地址，`0x1fffeb40 + 272 = 0x1fffec50`，和报告故障地址的 `FAR_EL1` 完全一致。它和上一张表中的 `0x1fffeb30` 都位于 `0x1fffe000` 这一页。

从 [异常解码函数](../../src/kernel_lowlevel/aarch64_exception_logic_shared.rs#L50 "fn:aarch64_lower_el_sync") 看 `ESR_EL1` 的三个字段。

| 字段 | 提取结果 | 如何解释 |
| --- | --- | --- |
| `EC = (ESR >> 26) & 0x3f` | `0x24` | 来自较低异常级别的数据访问异常 |
| `WnR = (ESR >> 6) & 1` | 1 | 写入触发 |
| `DFSC = ESR & 0x3f` | `0x0f` | L3 权限故障。有效页表项存在，但当时不允许写入 |

### 内核怎样让这条指令继续？

1. [非 SVC 同步异常入口](../../src/kernel_lowlevel/ARM64/boot.rs#L632 "asm:lower_sync_a64_non_svc")传入异常现场、ESR、FAR 和返回 PC。[Rust 分发函数](../../src/syscall/syscall_dispatch.rs#L150 "fn:handle_aarch64_lower_el_sync")确认异常来源和访问类型。
2. [内存故障处理](../../src/syscall/syscall.rs#L7566 "fn:deliver_linux_synchronous_memory_fault")在符合条件的写异常上尝试处理 COW。[materialize_cow_page](../../src/syscall/linux_process_memory.rs#L3656 "fn:materialize_cow_page")检查内核记录的后备页类型与映射的逻辑写权限。普通只读代码页不会因此自动获得写权限。
3. 内核向[第六课的页帧分配器](../../src/kernel_lowlevel/memory.rs#L452 "fn:alloc")申请新页，复制 4096 字节，再用 [replace_page](../../src/syscall/linux_process_memory.rs#L3637 "fn:replace_page") 替换映射并更新记录。
4. [restore_lower_el_frame](../../src/kernel_lowlevel/ARM64/boot.rs#L640 "asm:restore_lower_el_frame") 恢复现场。此次 `eret` 回到触发异常的同一条 `stp`，重新执行成功后才到 `0x120d17f0`。若跳过这条指令，两个寄存器的值就没有写入栈。

| 子进程故障地址 `0x1fffec50` | 返回的 PA | AP | GDB 验证 |
| --- | --- | --- | --- |
| 异常入口 | `0x5a44cc50` | `11`，只读 | 保存旧页全部 4096 字节 |
| `eret` 前 | `0x5a490c50` | `01`，可写 | 新页与旧页快照逐字节相同 |
| 单步执行 `eret` 和 `stp` 后 | 新映射生效 | 可写 | 目标地址和后 8 字节处的值分别等于原来的 `x23`、`x24` |

最后再查共享计数器。两张页表都把 `0x121ce000` 映射到 `0x5a462000`，两边都是可读写、不可执行。父进程看到了计数增长，测试打印 `PASS continued` 并以 0 退出。**私有页按需分开，共享页继续共享。** 是否允许共享，由内核设置的映射和后备页关系决定。

## 6. 改过页表，为什么还要处理 TLB？

TLB（Translation Lookaside Buffer）缓存近期的地址转换结果和权限。若旧结果仍有效，CPU 可能继续使用旧页帧或旧权限。对照两个实际路径。

- **换根。** [线程切换汇编](../../src/kernel_lowlevel/ARM64/context_switch.S#L34 "asm:context_switch")恢复 `TTBR0_EL1` 并执行 `tlbi vmalle1is` 和屏障。这里的用户页描述符保留 `nG=0`，属于全局映射。理解这版实现时，不能只靠 ASID 不同来解释隔离。
- **替换一页。** [ARM64 地址空间后端](../../src/kernel_lowlevel/ARM64/user_address_space.rs#L285 "fn:replace_user_page")调用页表核心，必要时先[分离共享的页表路径](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L856 "fn:ensure_private_existing_path")。随后[将旧表项写为 0](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L513 "line:let replacement_paddr = self.user_page_physical(pfn)?;")，调用 [invalidate_user_page](../../src/kernel_lowlevel/ARM64/cpu.rs#L126 "fn:invalidate_user_page")，写入新描述符，最后[完成更新](../../src/kernel_lowlevel/ARM64/cpu.rs#L141 "fn:complete_user_page_update")。这里的表页和上节复制的用户数据页是两类不同的内存。

<!-- source: src/kernel_lowlevel/ARM64/cpu.rs -->
```rust
"dsb ishst",
"tlbi vae1is, {page}",
"dsb ish",
"isb",
```

这里 `page = vaddr >> 12`。第一条屏障让之前的存储按要求完成，`tlbi` 请求按地址失效，后两条等待完成并同步指令执行。实验 B 验证了映射变化和指令重试的结果。上面的失效顺序来自源码，未测量 TLB 命中率或刷新成本。

<a id="lab"></a>

## 7. 实验 A　从一次取指手算物理地址

### 7.1 准备环境

两组实验都复用四核快照镜像 `c854693-dirty`，页首记录其基线提交。核对时 `src/` 和 `tests/guest/` 与该提交一致。以下地址、寄存器名和偏移对应本次构建。先在宿主机仓库根目录检查 ELF、文件内容和三个返回点。

```bash
elf=target/aarch64-unknown-none/release/smros
sha256sum kernel8.img "$elf" host_shared/hello.elf
readelf -lW host_shared/hello.elf | head -12
od -Ax -tx1 -j 1600 -N 16 host_shared/hello.elf
gdb-multiarch -nx -batch "$elf" \
    -ex 'x/13i switch_to_el0' \
    -ex 'x/i (restore_lower_el_frame+148)' \
    -ex 'x/i (start_linux_process_child+204)'
```

```text
a1d10dd50b5c8add873ee978b7e016a341793b3716e3115f8686dbf7976ef5cd  kernel8.img
a7577b661a71b95ac6479b99cfafdfb6f70167f860ad5f2d5b9b971052319160  target/aarch64-unknown-none/release/smros
6f81c44925881cd94df6fa8d93000acbe96006b7a74c89a12afa228d5e664531  host_shared/hello.elf
```

`od` 的十进制偏移 1600 等于 `0x640`。确认 `switch_to_el0+48`、`restore_lower_el_frame+148`、`start_linux_process_child+204` 都是 `eret`。换镜像后先重新定位。实验 B 还需要镜像中有 `/shared/g1_stopcont.elf`，并且 GDB 支持 Python。它是仓库的客体测试程序，可在 Shell 中用 `ls /shared` 核对。

每组实验使用新的一次启动。在终端 A 定义[学习首页](README.md)的 Bash 函数，再运行下面一行。

```bash
run_smros_lesson -S -gdb tcp:127.0.0.1:1234
```

终端 B 从仓库根目录打开 GDB。

```bash
gdb-multiarch -nx target/aarch64-unknown-none/release/smros
```

**调试器的读地址方式也会影响观察。** 停在 EL0 时，直接用 GDB 默认模式读 `0x5a3f8000`，本次得到 `Cannot access memory`。实验用 QEMU 的 `Qqemu.PhyMemMode:1` 让调试器按物理地址读 RAM，用 `:0` 恢复虚拟地址读取。这只改变调试器读取方式，客体的 MMU 设置保持不变。每次都要确认收到 `OK`，恢复默认模式后再单步或继续。若目标不支持该命令，停止物理读取部分。若断点一直不命中，按 **Ctrl+C**，恢复默认读取模式后执行 `detach` 和 `quit`。退出 QEMU 用 **Ctrl+A**，松开后按 **X**。

### 7.2 先换页表，再进入 EL0

在终端 B 依次执行以下 GDB 命令。第一段等待启动线程准备进入用户态。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *switch_to_el0
continue
```

终端 A 出现 Shell 提示符后输入 `run /shared/hello.elf`。等终端 B 停下，保存加载器入口和新页表根，观察 `eret` 两侧的模式，最后断在主程序的 PIE 入口。

```gdb
info registers x0 x1 x2 TTBR0_EL1 TCR_EL1 SCTLR MAIR_EL1 HCR_EL2
set $target = $x2
set $entry = $x0
tbreak *(switch_to_el0+48)
continue
info registers TTBR0_EL1 ELR_EL1 SP_EL0
p $TTBR0_EL1 == $target
p/x $cpsr & 15
tbreak *$entry
continue
p/x $pc
p/x $cpsr & 15
tbreak *0x10000640
continue
info registers pc sp TTBR0_EL1
p/x $cpsr & 15
```

三次模式低四位依次为 `5、0、0`。当前停在 `0x10000640`，仍未执行第一条 `nop`。

### 7.3 手动读取三级页表

先拆分虚拟地址，核对索引是 `0、128、0` 和偏移 `0x640`。GDB 将 PC 视为指针，先转成无符号整数再移位。

```gdb
set $va = (unsigned long)$pc
set $mask = 0x0000fffffffff000
set $root = $TTBR0_EL1 & $mask
set $i1 = ($va >> 30) & 511
set $i2 = ($va >> 21) & 511
set $i3 = ($va >> 12) & 511
set $off = $va & 4095
printf "L1=%lu L2=%lu L3=%lu offset=%#lx\n",$i1,$i2,$i3,$off
maintenance packet Qqemu.PhyMemMode:1
```

下面每四行查一层，请逐组执行。每组最后一条 `p` 应返回 1。如果返回 0，先按第 3 节检查描述符类型，不能继续把读出的值当作下一级表地址。`$slot1` 等是自定义变量，避免用可能与 ARM64 寄存器重名的 `$p1` 或 `$d1`。

```gdb
set $slot1 = $root + 8*$i1
set $desc1 = *(unsigned long *)$slot1
x/gx $slot1
p ($desc1 & 3) == 3
set $slot2 = ($desc1 & $mask) + 8*$i2
set $desc2 = *(unsigned long *)$slot2
x/gx $slot2
p ($desc2 & 3) == 3
set $slot3 = ($desc2 & $mask) + 8*$i3
set $desc3 = *(unsigned long *)$slot3
x/gx $slot3
p ($desc3 & 3) == 3
```

最后从物理页基址加上页内偏移，比较两种读取模式下的内容。切回虚拟模式收到 `OK` 后，再执行 `x/4i` 和后面的命令。

```gdb
set $pa = ($desc3 & $mask) | $off
p/x $pa
x/16bx $pa
maintenance packet Qqemu.PhyMemMode:0
x/4i $va
x/16bx $va
printf "AP=%lu PXN=%lu UXN=%lu AF=%lu\n",($desc3>>6)&3,($desc3>>53)&1,($desc3>>54)&1,($desc3>>10)&1
si
p/x $pc
detach
quit
```

输出应与第 2 节中的三份字节一致。本次权限为 `AP=3 PXN=1 UXN=0 AF=1`。等终端 A 打印 `Hello, World!` 和退出码 0 后退出 QEMU。

<a id="fork"></a>

## 8. 实验 B　用父子进程的两张页表查同一地址

### 8.1 在 GDB 中定义查表命令

按 7.1 重新启动 QEMU 和 GDB。下面定义的 `smros_walk 根地址 虚拟地址` 只处理本课使用的低 39 位地址、L2 块和 L3 页。它要求已切到物理读取模式，把结果放在 `$found_pa` 中。打印 `stop` 表示这条路径不适用，先检查原因。本实验中的 RAM 起点大于 0，可以用 0 表示未得到有效物理地址。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
define smros_walk
  set $base = ((unsigned long)$arg0) & 0x0000fffffffff000
  set $addr = (unsigned long)$arg1
  set $found_pa = 0
  set $tab1 = *(unsigned long *)($base + 8*(($addr>>30)&511))
  printf "root=%#lx va=%#lx ", $base, $addr
  if ($tab1 & 3) != 3
    printf "stop L1=%#lx\n", $tab1
  else
    set $tab2 = *(unsigned long *)(($tab1 & 0x0000fffffffff000) + 8*(($addr>>21)&511))
    if ($tab2 & 3) == 1
      set $found_pa = ($tab2 & 0x0000ffffffe00000) | ($addr & 0x1fffff)
      printf "block=%#lx pa=%#lx\n", $tab2, $found_pa
    else
      if ($tab2 & 3) != 3
        printf "stop L2=%#lx\n", $tab2
      else
        set $leaf = *(unsigned long *)(($tab2 & 0x0000fffffffff000) + 8*(($addr>>12)&511))
        if ($leaf & 3) == 3
          set $found_pa = ($leaf & 0x0000fffffffff000) | ($addr & 4095)
          printf "page=%#lx pa=%#lx AP=%lu PXN=%lu UXN=%lu\n", $leaf, $found_pa, ($leaf>>6)&3, ($leaf>>53)&1, ($leaf>>54)&1
        else
          printf "stop L3=%#lx\n", $leaf
        end
      end
    end
  end
end
```

### 8.2 记录共享地址和父进程的原始栈页

先在终端 B 等待 [mmap 系统调用](../../src/syscall/syscall.rs#L498 "const:ARM64_SYS_MMAP")。筛选 AArch64 SVC，长度为 4096、标志包含 `MAP_SHARED | MAP_ANONYMOUS` 的申请。

```gdb
tbreak *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 222 && $x1 == 4096 && ($x3 & 0x21) == 0x21
continue
```

现在在终端 A 输入 `run /shared/g1_stopcont.elf`。终端 B 停住后检查 `x2=3`、`x3=0x21`，在该系统调用返回前取 `x0`，即共享页地址。本机的 `fork()` 通过 [clone 系统调用](../../src/syscall/syscall.rs#L496 "const:ARM64_SYS_CLONE")进入内核。下段最后顺便查一次内核入口，观察 L2 块映射。

```gdb
info registers x0 x1 x2 x3 x8 ELR_EL1
set $return_pc = $ELR_EL1
tbreak *(restore_lower_el_frame+148) if $ELR_EL1 == $return_pc
continue
set $shared_va = $x0
set $parent_root = $TTBR0_EL1
p/x $shared_va
p/x $parent_root
tbreak *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 220
continue
set $pre_sp = $SP_EL0
maintenance packet Qqemu.PhyMemMode:1
smros_walk $parent_root $pre_sp
set $old_page = $found_pa & ~4095UL
smros_walk $parent_root 0x40200000
maintenance packet Qqemu.PhyMemMode:0
```

### 8.3 对照两张根页表

在 [linux_fork_child_entry](../../src/syscall/linux_process.rs#L1680 "fn:linux_fork_child_entry") 进入的汇编返回点停住，记录子进程的页表根和用户栈指针。比较两次查表的 `pa` 和 `AP`。本次 `$stack_va` 与 `$pre_sp` 都是 `0x1fffeb30`。

```gdb
tbreak *(start_linux_process_child+204)
continue
set $child_root = $TTBR0_EL1
set $stack_va = $SP_EL0
p/x $child_root
p/x $stack_va
maintenance packet Qqemu.PhyMemMode:1
smros_walk $parent_root $stack_va
smros_walk $child_root $stack_va
maintenance packet Qqemu.PhyMemMode:0
```

### 8.4 停在子进程的栈写异常上

用三项条件筛选，当前根等于子进程的根，异常类别为来自较低异常级别的数据访问异常，故障地址与用户栈指针在同一页。先核对 `ESR_EL1` 和反汇编，再保存旧页快照。若发生的是其他访问，请按实际指令分析，不要套用后面的寄存器比较。

```gdb
tbreak *lower_sync_a64 if $TTBR0_EL1 == $child_root && (($ESR_EL1 >> 26) & 63) == 0x24 && ($FAR_EL1 >> 12) == ($stack_va >> 12)
continue
info registers ESR_EL1 FAR_EL1 ELR_EL1 TTBR0_EL1
set $faultpc = $ELR_EL1
set $badva = $FAR_EL1
info registers SP_EL0
x/i $faultpc
maintenance packet Qqemu.PhyMemMode:1
smros_walk $child_root $badva
p ($found_pa & ~4095UL) == $old_page
python old_data = bytes(gdb.selected_inferior().read_memory(int(gdb.parse_and_eval("$old_page")),4096))
maintenance packet Qqemu.PhyMemMode:0
```

本次故障指令是 `stp x23, x24, [sp, #272]`。下面在内核处理完、即将返回相同 PC 时，查询新的物理地址，比较新页和此前保存的旧页。这里读取的是故障前的快照，旧物理页以后可能被回收。

```gdb
tbreak *(restore_lower_el_frame+148) if $TTBR0_EL1 == $child_root && $ELR_EL1 == $faultpc
continue
maintenance packet Qqemu.PhyMemMode:1
smros_walk $child_root $badva
set $new_page = $found_pa & ~4095UL
p $new_page != $old_page
python print(old_data == bytes(gdb.selected_inferior().read_memory(int(gdb.parse_and_eval("$new_page")),4096)))
maintenance packet Qqemu.PhyMemMode:0
```

预期物理页基址发生变化，且内容比较为 `True`。恢复虚拟读取后第一次 `si` 执行 `eret`，第二次 `si` 重试 `stp`。最后检查内存中的两个值。

```gdb
si
p $pc == $faultpc
set $saved_x23 = $x23
set $saved_x24 = $x24
si
p/x $pc
p *(unsigned long *)$badva == $saved_x23 && *(unsigned long *)($badva+8) == $saved_x24
```

### 8.5 在两个地址空间都还存在时做最后对照

在测试程序的父进程发起最后一次 [kill 系统调用](../../src/syscall/syscall.rs#L417 "const:ARM64_SYS_KILL")、尚未处理参数 9 时停住。该调用是测试程序自身的清理步骤。此时子进程仍存在，适合同时查询两张表。先检查当前根确实属于父进程，再分别比较栈和共享计数器。

```gdb
tbreak *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 129 && $x1 == 9
continue
info registers TTBR0_EL1 SP_EL0 x0 x1 x8
p $TTBR0_EL1 == $parent_root
maintenance packet Qqemu.PhyMemMode:1
smros_walk $parent_root $stack_va
set $parent_pa = $found_pa
smros_walk $child_root $stack_va
p $parent_pa != 0 && $found_pa != 0 && $parent_pa != $found_pa
smros_walk $parent_root $shared_va
set $parent_pa = $found_pa
smros_walk $child_root $shared_va
p $parent_pa != 0 && $parent_pa == $found_pa
maintenance packet Qqemu.PhyMemMode:0
detach
quit
```

本次最后三项布尔检查都为 1，串口输出 `PASS continued`，退出码为 0。若换了测试程序、动态库或调度时序，物理页号、栈偏移和最先写入的进程都可能改变。优先核对根、表项、故障指令和实际写入结果。

## 9. 用三个问题自测

1. **根表项 `0x5a3fb003` 指向代码页吗？** 在本例 L1，低两位 `11` 指向下一级表，表基址为 `0x5a3fb000`。继续查到 L3 才能找到代码页。
2. **用户态看到了权限异常，能直接断定地址非法吗？** 不能。先分辨地址是否映射，再对照指令、当前权限和内核的映射记录。本次有合法的写时复制处理路径。
3. **父子进程的根页表不同，所有物理页都不同吗？** 两张表可以让私有栈映射到各自的物理页，同时把同一个共享页映射到双方地址空间。

**[下一课　进程与用户态](08-process-user-mode.md)**　子进程有自己的页表根，线程切换时也会恢复 `TTBR0_EL1`。如果改成同一个进程里的两个线程，哪些状态应当相同，哪些必须独立？第八课沿着进程、线程和用户态入口继续追。
