---
title: 物理内存管理、页帧与线程栈
chapter: "06"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: c854693
verified_platform: QEMU 8.2.2 / virt GICv4 / Cortex-A710 / 4 vCPU / 2 GiB / c854693-dirty（镜像标识见实验记录）
status: verified
---

# 第 06 课　物理内存管理、页帧与线程栈

[学习首页](README.md) · [上一课　多核调度](05-smp.md) · [直接做 GDB 实验](#lab)

**SMROS 把 RAM 分给了不同的分配器。** 本版 ARM64 内核按 4 KiB 页帧管理一段物理内存，另有一块 256 MiB 的内核堆，按字节分配。上一课迁移的工作线程用的是堆上的内核栈。创建用户地址空间所需的页表则占用页帧。

先按[学习首页](README.md)用 `-m 2G -smp 4` 启动快照，在 SMROS Shell 中执行下面三条命令。`smp` 会清理同名测试线程，请用新启动的实验环境。

```text
meminfo
smp -cores 0 -round 64
meminfo
```

本次共创建 8 个线程，`violations=0 result=PASS`。两次 [meminfo](../../src/user_level/services/user_shell.rs#L12676 "fn:cmd_meminfo") 的关键数字如下。

| 输出字段 | 启动后 | 测试完成后 |
| --- | ---: | ---: |
| Total Memory，页 | 416788 | 416788 |
| Used Memory，页 | 12 | 12 |
| Free Memory，页 | 416776 | 416776 |
| Kernel heap，allocated 字节 | 317392 | 317472 |
| Kernel heap，peak 字节 | 341072 | 2414800 |

先试着解释三个现象。配了 2 GiB，为什么只显示约 1628 MiB？内核已经运行，怎么只用了 12 页？8 个线程各有 256 KiB 的栈，为什么没有多出 512 个已用页帧？

## 1. 从 2 GiB RAM 算到 416788 页

### 先画地址范围

物理地址是 CPU 经过地址转换后访问物理内存所用的地址。把一段 RAM 按固定大小切开，每一块叫一个**页帧**。本版 [PAGE_SIZE](../../src/kernel_lowlevel/memory.rs#L63 "const:PAGE_SIZE") 是 `0x1000`，即 4096 字节。为方便做减法，下文区间都包含起点、不含终点。

启动时，[平台驱动](../../src/kernel_lowlevel/ARM64/drivers.rs#L389 "fn:init_from_fdt") 优先读设备树，无法解析时走内置配置。[memory_reg](../../src/kernel_lowlevel/ARM64/drivers.rs#L485 "fn:memory_reg") 返回驱动缓存的起点和长度。实验 A 直接读到 `base=0x40000000`、`size=0x80000000`，所以 RAM 终点是 `0xc0000000`。

将这两个值与本次 ELF 的[链接脚本](../../linker/kernel.ld#L7 "line:KERNEL_BASE = 0x40200000;")和符号对在一起。

```text
0x40000000  RAM 起点
            内核镜像以前的空间，启动时为设备树等留出位置
0x40200000  KERNEL_BASE
            .text / .rodata / .data / .bss
0x4a36b7d0  __kernel_image_end
            对齐空隙
0x4a36c000  __heap_start
            内核堆 256 MiB，动态内核线程栈从这里分配
0x5a36c000  __heap_end = __stack_bottom
            链接脚本预留的启动栈 512 KiB
0x5a3ec000  __stack_top = __kernel_end = 本次页帧池起点
            416788 个 4 KiB 页帧
0xc0000000  RAM 终点
```

这里最容易混淆的两个符号是 `__kernel_image_end` 和 `__kernel_end`。前者之后还有 [.heap](../../linker/kernel.ld#L48 "line:.heap (NOLOAD) : ALIGN(4K)") 和 [.stack](../../linker/kernel.ld#L56 "line:.stack (NOLOAD) : ALIGN(16)")。`NOLOAD` 让镜像文件无需携带这两段的初始内容，运行时仍然要为它们留出空间。若从镜像末尾就开始分配页帧，可能把正在使用的堆或栈分配给别人。

### 让源码决定哪些页帧可用

[kernel_main](../../src/main.rs#L587 "fn:kernel_main") 调用 [memory::init](../../src/kernel_lowlevel/memory.rs#L857 "line:pub fn init() {")。ARM64 在初始化位图前做了三步筛选。

1. [aarch64_frame_range](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L96 "fn:aarch64_frame_range") 将内核末尾向上按页对齐，与 RAM 起点取较大值，将 RAM 终点向下按页对齐。
2. 如果与本版保留的用户地址窗口 `[0x10000000, 0x20000000)` 相交，就选窗口两侧较长的一段，长度相同优先选高地址。本机 RAM 全在窗口之上。
3. [aarch64_frame_range_cap](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L124 "fn:aarch64_frame_range_cap") 按位图容量截断。当前位图有 8192 个 64 位字，共 65536 字节，能表示 524288 页，即最多 2 GiB 的**页帧池**。本次剩余范围未触及上限。

```text
池大小 = 0xc0000000 - 0x5a3ec000 = 1707163648 字节
总页数 = 1707163648 / 4096       = 416788 页
容量   = 416788 × 4 KiB          = 1628.078125 MiB
```

这就解释了 Shell 的 `Total Memory`。约 419.92 MiB 位于页帧池之前，其中还包含堆内尚未分配的空间。把这部分全部算成“已用内存”会高估实际用量。

## 2. 为什么启动后已经用了 12 页？

从启动第一条页帧分配指令开始记录调用栈，到首次启动线程为止，本镜像共命中 12 次。

| 池内下标 | 数量 | GDB 调用栈和源码对应关系 |
| --- | ---: | --- |
| 0–7 | 8 | [ProcessManager 初始化](../../src/kernel_lowlevel/memory.rs#L651 "line:pub fn init(&mut self) {")创建 PID 1 的 `init`，通过 [add_segment](../../src/kernel_lowlevel/memory.rs#L288 "fn:add_segment") 为代码、数据、堆、栈分别申请 1、1、4、2 页 |
| 8–11 | 4 | [MMU 初始化](../../src/kernel_lowlevel/mmu.rs#L739 "fn:init") 建立启动地址空间，调用 [allocate_table](../../src/kernel_lowlevel/ARM64/user_address_space.rs#L29 "fn:allocate_table") 和 [alloc_table](../../src/kernel_lowlevel/memory.rs#L479 "fn:alloc_table") 申请页表页 |

实验 A 还读了 `TABLE_REFERENCES` 的前 12 项，恰好是 8 个 0 和 4 个 1。这个数组记录的是**页表页引用数**。前 8 项为 0，只说明那些页不作为页表使用。它们的分配位仍为 1。

所以 `Used Memory = 12 × 4 KiB = 48 KiB` 只说明页帧池里有 12 页被占用。正在执行的内核代码、静态数据、启动栈和内核堆都在池外。

## 3. 用一位表示一页

先分清三个量。以第一次运行 `run /shared/hello.elf` 时分配的根页表为例。

| 量 | 算法 | 实测值 |
| --- | --- | --- |
| 物理页帧号 PFN | 物理页起点 ÷ 页大小 | `0x5a3f8` |
| 池内下标 index | `PFN - base_pfn` | `0x5a3f8 - 0x5a3ec = 12` |
| 物理页起点 PA | `PFN × 4096` | `0x5a3f8000` |

位图从池内下标 0 开始。下标 12 对应 `bitmap[12 / 64]` 中的第 `12 % 64` 位，位号从 0 起算，掩码为 `0x1000`。

```text
                   bit 12
                   ↓
before 0x0fff = 0000 1111 1111 1111
after  0x1fff = 0001 1111 1111 1111
```

[PageFrameAllocatorCore](../../src/kernel_lowlevel/lowlevel_logic_shared.rs#L142 "struct:PageFrameAllocatorCore") 还保存池的起始 PFN、总页数、已分配数和下一次搜索位置。它的[分配函数](../../src/kernel_lowlevel/lowlevel_logic_shared.rs#L249 "fn:alloc")从游标出发，逐页检查，走到末尾后绕回开头。找到空位后执行下面四行。

<!-- source: src/kernel_lowlevel/lowlevel_logic_shared.rs -->
```rust
self.bitmap[word_index] |= mask;
self.allocated_pages += 1;
self.next_search_page = (page_index + 1) % self.total_pages;
return self.base_pfn.checked_add(page_index as u64);
```

最多检查 `total_pages` 个位置，满池返回 `None`。调用一次取一页，多次申请得到的物理页不保证连续。要申请一个段时，[add_segment](../../src/kernel_lowlevel/memory.rs#L288 "fn:add_segment") 会在中途失败时归还本次为该段取得的页。

**两个 CPU 同时看到同一个 0 怎么办？** [PageFrameAllocator::alloc](../../src/kernel_lowlevel/memory.rs#L452 "fn:alloc") 先通过 [AllocatorGuard](../../src/kernel_lowlevel/memory.rs#L607 "fn:acquire") 屏蔽本核中断并获取页帧分配锁，搜索、置位、更新计数都在锁内完成。释放页帧也使用这把锁。它与[第五课](05-smp.md)的调度锁各自保护不同的数据。

## 4. 跟踪同一个页帧的两次使用

一个页表本身也需要物理内存。[Aarch64AddressSpaceCore::new](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L219 "line:pub(crate) fn new(mut backend: B) -> Result<Self, Aarch64AddressSpaceCoreError> {") 通过后端分配根页表。`alloc_table` 先取普通页帧，再将引用数置为 1，ARM64 后端会清空表项。共享时 [retain_table](../../src/kernel_lowlevel/memory.rs#L491 "fn:retain_table") 增加计数，[release_table](../../src/kernel_lowlevel/memory.rs#L515 "fn:release_table") 在最后一个引用释放时才归还页帧。

在本次实验中，程序退出后的[延迟地址空间回收](../../src/syscall/linux_process_memory.rs#L2090 "fn:reclaim_deferred_address_space")触发了根页表释放。盯住 `PFN 0x5a3f8`，观察到下面的过程。

| 时刻 | 第一个位图字 | 已用页数 | 观察结果 |
| --- | --- | ---: | --- |
| 第一次申请前 | `0x0fff` | 12 | 搜索游标在下标 12 |
| 第一次申请后 | `0x1fff` | 13 | 返回 `0x5a3f8`，游标变为 13 |
| 退出清理中，整页已清零，尚未清位 | `0x080000000002ffff` | 21 | 页表引用已为 0，位图仍保留第 12 位 |
| 该页归还后 | `0x080000000002efff` | 20 | 仅第 12 位变为 0，游标回到 12 |
| 本轮清理完成 | — | 12 | Shell 再次显示 416776 页空闲 |
| 第二次运行，根页表分配后 | — | 13 | 同一个 PFN 再次分配给根页表 |

为什么中间变成了 21 页？加载程序的过程中还申请了其他页，退出时也要逐一释放。不能把整段运行期间的总数变化归因于这一页。比较同一次释放前后两个位图字，异或结果恰好是 `0x1000`。

再看两个容易忽略的细节。

- **先清内容，再清占用位。** ARM64 的 [PageFrameAllocator::free](../../src/kernel_lowlevel/memory.rs#L464 "fn:free") 在锁内确认页已分配，清空 4096 字节，再调用[位图释放函数](../../src/kernel_lowlevel/lowlevel_logic_shared.rs#L285 "fn:free")。后者拒绝池外 PFN 和已经空闲的页，避免重复扣减。这个检查无法判断一个旧 PFN 是否已被重新分配，调用者仍须管理好所有权。
- **释放会调整搜索起点。** `next_search_page = min(next_search_page, page_index)` 让较早出现的空洞有机会尽快复用。本次确实复用了同一页。若有别的申请穿插进来，下次分配可能得到不同的 PFN。

## 5. 线程的 256 KiB 栈去了哪里？

### 从调度器追到内核堆

[创建线程](../../src/kernel_objects/scheduler.rs#L998 "fn:create_thread_with_state_locked")时，调度器先用 [try_reserve_thread](../../src/kernel_lowlevel/kernel_budget.rs#L133 "fn:try_reserve_thread") 检查预算并登记申请，再调用 [ThreadStack::alloc](../../src/kernel_lowlevel/ARM64/thread.rs#L475 "fn:alloc")。申请大小取自 [DEFAULT_STACK_SIZE](../../src/kernel_lowlevel/ARM64/thread.rs#L28 "const:DEFAULT_STACK_SIZE")，要求 16 字节对齐。分配失败时会撤销预算登记。

```text
创建普通内核线程
  → ThreadStack::alloc(0x40000)
  → alloc::alloc::alloc(layout)
  → KernelAllocator::alloc
  → alloc_from_free_list
  → TCB.stack 保存低地址，初始 SP 取栈顶
```

这里的[全局分配器](../../src/main.rs#L495 "fn:alloc")管理链接脚本留出的堆。[第一次初始化](../../src/main.rs#L192 "fn:init_kernel_allocator")将可用区域组织为空闲块。[分配时](../../src/main.rs#L346 "fn:alloc_from_free_list")对大请求优先尝试缓存的大块，必要时扫描空闲链表。[切分块时](../../src/main.rs#L248 "fn:alloc_from_known_block")为对齐、块头和有效载荷留空间，前后剩余空间足以容纳空闲块结构时才单独保留。

[TCB 初始化](../../src/kernel_lowlevel/ARM64/thread.rs#L270 "fn:init")保存栈地址和大小。创建成功后，调度器使用 `core::mem::forget(stack)`，避免局部变量离开作用域就把正在使用的栈释放掉。之后由调度器负责归还。

实验 B 抓到 T9 退出时的实际内存布局。

```text
0x4a586b80  AllocationHeader.block_start = 0x4a586b80
0x4a586b88  AllocationHeader.block_size  = 0x40010
0x4a586b90  TCB.stack，栈的低地址
            ↑ 栈向低地址增长
0x4a5c6a60  切出时的 SP
0x4a5c6b90  栈顶，低地址 + 0x40000
```

本次申请 `0x40000` 字节，连同 16 字节的 [AllocationHeader](../../src/main.rs#L78 "struct:AllocationHeader")，堆实际记账 `0x40010 = 262160` 字节。其他布局还可能包含对齐填充或不足以切分的碎片。栈起点以 `0xb90` 结尾，也能看出它只满足这里要求的 16 字节对齐，并未按 4 KiB 页边界对齐。

### 什么时候才可以释放当前栈？

试想 T9 在自己的退出函数里立即释放这块栈。分配器可能把它交给新线程，而 T9 还在用相同的内存保存局部变量和返回地址。SMROS 为此把退出和释放分开。

1. [smp_worker](../../src/user_level/services/user_shell.rs#L13859 "fn:smp_worker") 完成工作后调用 [finish_current_without_stack_free](../../src/kernel_objects/scheduler.rs#L2519 "fn:finish_current_without_stack_free")。[终止逻辑](../../src/kernel_objects/scheduler.rs#L1255 "fn:terminate_thread_locked")对当前线程或仍在远端 CPU 上的线程先标记 `Terminated`，保留栈。已离开 CPU 的非当前线程有直接回收路径。
2. [切换前](../../src/kernel_objects/scheduler.rs#L1569 "fn:defer_terminated_thread_before_switch")记录待回收的线程 ID。[context_switch](../../src/kernel_lowlevel/ARM64/context_switch.S#L34 "asm:context_switch") 保存旧现场，清除旧 `on_cpu`，再恢复新线程的栈和寄存器。**清零的那条指令执行时，SP 还没换。**
3. [延迟回收函数](../../src/kernel_objects/scheduler.rs#L1577 "fn:reap_deferred_thread_for_cpu")通过 [confirm_after_switch](../../src/kernel_objects/scheduler_logic_shared.rs#L415 "fn:confirm_after_switch") 检查待回收 ID 与当前线程不同，再取出记录，复查 `on_cpu`。若仍为 1，就重新登记等待。符合条件后，先处理关联的延迟地址空间，再归还旧栈、撤销预算登记并重置线程槽位。
4. [dealloc](../../src/main.rs#L509 "fn:dealloc") 从指针前的块头找回实际分配范围，[insert_free_block](../../src/main.rs#L384 "fn:insert_free_block") 按地址顺序插回空闲链表，合并相邻空闲块。这样能减少碎片，但隔着在用块的两段空闲空间仍无法合成一块。

| 实验 B 断点 | 退出线程的 `on_cpu` | SP | 页帧池已用 |
| --- | ---: | --- | ---: |
| CPU3 切出已终止的 T9 | 1 | `0x4a5c6a60`，在 T9 栈内 | 12 |
| CPU0 调用 `dealloc` 前 | 0 | `0x4a4462f0`，已在该栈之外 | 12 |
| `dealloc` 返回后 | — | 堆已用字节减少 262160 | 12 |

这里按栈指针匹配释放调用，未假定回收代码一定运行在原核。开头的两次 `meminfo` 是前后快照，单靠它们看不到中途的申请和释放。跟踪到同一块栈、核对块头和实际计数变化，才能解释这笔内存去了哪里。

### 回到第五课，迁移为什么不需要复制栈？

CPU2 把 T3 的 SP 保存在 TCB 中，CPU1 可以从同一个地址继续读写这块 RAM。副核启动时[装入启动页表](../../src/kernel_lowlevel/ARM64/smp.rs#L579 "fn:secondary_cpu_entry")，本版创建[带内核映射的地址空间](../../src/kernel_lowlevel/ARM64/user_address_space.rs#L186 "fn:new_with_kernel_map_backend")时，也会为 RAM 建立特权映射。[映射代码](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L703 "fn:map_supervisor_range")用同一地址计算页表索引和物理块描述符，覆盖这里的内核堆。两核访问同一个内核栈地址时，能找到相同的物理内存。下一课再看用户地址为何可以有不同的映射。

## 6. 怎样读 meminfo 排查内存问题？

| 现象 | 优先检查 |
| --- | --- |
| `Free Memory` 很大，创建内核线程仍失败 | 检查线程槽位、[内核堆预算](../../src/kernel_lowlevel/kernel_budget.rs#L103 "fn:heap_room_for")、栈所需的连续空闲块。空闲页帧不会自动扩展这里的固定堆 |
| 堆还有余量，申请页表却失败 | 查页帧池是否耗尽、页表引用是否释放，并核对地址空间元数据的分配结果 |
| `peak` 升高，`allocated` 又回落 | [peak](../../src/main.rs#L485 "fn:kernel_heap_peak") 是启动以来的峰值。等程序退出和延迟回收完成，重复同一负载比较当前占用 |
| 看到 Shell 提示符时已用页数仍高 | 先确认 `run: process finished` 和退出码。提示符可能比程序结束更早出现。一次调试中在提示符后读到 580 页。另一次等退出和清理完成后读到 12 页 |

`meminfo` 分别读取几项计数，其他核可能在读取间隔改变内存状态。开头两次堆当前占用相差 80 字节，这组快照无法确定差值来自哪个对象，也不足以判定泄漏。

<a id="lab"></a>

## 7. 动手复现

### 7.1 确认镜像和符号

实验使用现有的 `c854693-dirty` 镜像。页首记录基线提交，核对时工作区 `src/` 和链接脚本与该提交一致。以下 SHA-256 与[第五课](05-smp.md#lab)相同。GDB 需支持 Python 才能运行整页比较。

```text
a1d10dd50b5c8add873ee978b7e016a341793b3716e3115f8686dbf7976ef5cd  kernel8.img
a7577b661a71b95ac6479b99cfafdfb6f70167f860ad5f2d5b9b971052319160  target/aarch64-unknown-none/release/smros
```

在宿主机仓库根目录核对。下面的绝对地址、结构偏移和寄存器分配只适用于本次构建。换镜像时先按符号和指令重新定位，也可以先做第 1 节的地址计算和开头的 Shell 实验。

```bash
elf=target/aarch64-unknown-none/release/smros
sha256sum kernel8.img "$elf"
nm "$elf" | grep -E '__kernel_|__heap_|__stack_|MEMORY_(BASE|SIZE)|9ALLOCATOR[.]|TABLE_REFERENCES|HEAP_ALLOCATED|PageFrameAllocatorCore|smp_worker|reap_deferred_thread_for_cpu'
gdb-multiarch -nx -batch "$elf" \
    -ex 'x/i 0x402054e0' -ex 'x/i 0x40205514' -ex 'x/i 0x40272258' \
    -ex 'x/i 0x40205444' -ex 'x/i 0x40205460' -ex 'x/2i 0x40278dd8'
```

| 位置 | 应看到的操作 |
| --- | --- |
| `0x402054e0` | 分配置位前的 `str x10, [x0, x8, lsl #3]`，`x0` 指向位图，`x11` 是池内下标 |
| `0x40205514` | 成功路径跳向函数尾部，`x1` 已是返回的 PFN |
| `0x40272258` | 调用清零函数前，`x0` 为页起点，`x2` 为长度 |
| `0x40205444`、`0x40205460` | 释放清位的 `str x11, [x0, x8, lsl #3]`，以及更新计数后的 `ret` |
| `0x40278dd8`、`0x40278ddc` | 延迟回收函数调用 `KernelAllocator::dealloc` 的 `bl` 和下一条指令 |

两组实验各用一次全新启动。在终端 A 定义[学习首页](README.md)的 Bash 函数后执行下面这行。

```bash
run_smros_lesson -S -gdb tcp:127.0.0.1:1234
```

终端 B 启动调试器。

```bash
gdb-multiarch -nx target/aarch64-unknown-none/release/smros
```

以下命令均在终端 B 中分段执行，按提示在终端 A 输入 Shell 命令。每次结束后等串口结果打印完，再按 **Ctrl+A**，松开后按 **X** 退出 QEMU。若断点因镜像或执行顺序差异一直未命中，用 **Ctrl+C** 中断 GDB，执行 `detach`、`quit` 后检查版本和断点。

### 7.2 实验 A　观察页帧分配、清零和复用

**第一步，统计启动阶段的分配。** 这份 QEMU 配置的 GDB 线程 1 对应 CPU0。先为每次分配打印下标和 4 层栈帧，在首次启动线程时停下。此处 `disable breakpoints` 只用于刚启动的独立调试会话。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
break *0x402054e0
commands
  silent
  printf "index=%lu ", $x11
  bt 4
  continue
end
tbreak *context_switch_start thread 1
continue
disable breakpoints
x/2gx 0x47d593c8
x/4gx 0x47d3f910
x/12uh 0x4a20c372
```

三次内存读取分别查看驱动缓存的 RAM 起点和长度、位图后面的四个字段，以及页表引用数。对照第 2 节，用调用栈解释下标 0–7 与 8–11 的区别。`0x47d3f910` 来自 `ALLOCATOR` 基址 `0x47d2f910` 加 `8192 × 8` 字节，四个字段依次是 `base_pfn`、`total_pages`、`allocated_pages`、`next_search_page`。这是本次二进制的布局。

**第二步，捕获下一次申请。** 先让终端 B 继续运行。

```gdb
tbreak *0x402054e0
continue
```

等终端 A 出现提示符，执行 `run /shared/hello.elf`。终端 B 停住后，检查栈上有 `alloc_table` 和 `Aarch64AddressSpaceCore::new`，再算出目标 PFN。`$map` 指向 64 位字，所以 `+8192` 会越过整个位图。下面的数字 4096 和 8192 用十进制表示。

```gdb
bt 6
set $map = (unsigned long *)$x0
set $meta = $map+8192
set $idx = $x11
set $word = $map+($idx/64)
set $mask = 1UL << ($idx%64)
set $pfn = *$meta+$idx
set $pa = $pfn*4096
printf "base=%#lx total=%lu used=%lu cursor=%lu index=%lu pfn=%#lx pa=%#lx\n", *$meta,$meta[1],$meta[2],$meta[3],$idx,$pfn,$pa
x/gx $word
tbreak *0x40205514 if $x1 == $pfn
continue
p/x $x1
x/gx $word
p/d $meta[2]
p/d $meta[3]
```

本次 `$idx=12`，返回的 `x1` 与计算出的 `$pfn` 相同。若下一次分配属于别的对象，不应将它解释成根页表。请重新启动并只运行本例的命令。

**第三步，跟踪同一页的释放。** 第一个条件断点按物理页起点筛选，等程序退出清理时再停。这里能直接用地址读取 RAM，依赖本版内核的同址映射。第二个断点按 PFN 筛选，此时已经清空内容，位图尚未写回。

```gdb
tbreak *0x40272258 if $x0 == $pa
continue
bt 3
x/4gx $pa
p/d $x2
p/d *((unsigned short *)0x4a20c372+$idx)
tbreak *0x40205444 if $x1 == $pfn
continue
python print(bytes(gdb.selected_inferior().read_memory(int(gdb.parse_and_eval("$pa")),4096)) == bytes(4096))
set $before = *$word
x/gx $word
p/d $meta[2]
tbreak *0x40205460
continue
x/gx $word
p ($before ^ *$word) == $mask && (*$word & $mask) == 0
p/d $meta[2]
p/d $meta[3]
```

`x/4gx` 只显示前 32 字节，清零前本次可见 `0x5a3fb003` 等非零表项。Python 比较读取完整的 4096 字节，结果为 `True`。最后的异或检查返回 1，说明位图中只有目标位被清掉。条件断点可能要经过很多次其他页的释放，调试期间不要根据串口停顿估算耗时。

**第四步，等待同一个 PFN 再次分配。** 在终端 B 运行下段。等终端 A 报告第一次程序退出，执行 `meminfo`，等已用页数稳定后，再次执行 `run /shared/hello.elf`。

```gdb
tbreak *0x40205514 if $x1 == $pfn
continue
bt 6
p/x $x1
p/d $meta[2]
detach
quit
```

本次第二轮再次命中 `0x5a3f8`，栈上仍为根页表分配路径。两轮均打印 `Hello, World!` 和 `exit code: 0 (success)`，清理后已用页数均回到 12。如果第二轮先被别的对象取用，调用栈会揭示实际用途。

### 7.3 实验 B　跟踪一块线程栈的延迟释放

重新启动 QEMU 和 GDB。这里用 [ThreadState::Terminated](../../src/kernel_lowlevel/ARM64/thread.rs#L33 "enum:ThreadState") 的值 4 和 `smp_worker` 入口地址筛选旧线程。先执行下面这段，然后在终端 A 输入 `smp -cores 0 -round 64`。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *context_switch if *(unsigned char *)($x0+8) == 4 && *(unsigned long *)($x0+0x370) == 0x402b839c
continue
```

停下时 `x0` 指向旧 TCB，`x2` 指向它的 `on_cpu`。本版 `+0x360`、`+0x368`、`+0x370` 依次为栈低地址、大小和入口。`$heap` 指向 `HEAP_ALLOCATED` 计数，`$pages` 指向实验 A 中的 `allocated_pages`。

```gdb
set $tcb = $x0
set $on = (unsigned int *)$x2
set $stack = *(unsigned long *)($tcb+0x360)
set $size = *(unsigned long *)($tcb+0x368)
set $top = $stack+$size
set $heap = (unsigned long *)0x4a20c2a8
set $pages = (unsigned long *)0x47d3f920
printf "cpu=%u tid=%lu stack=%#lx top=%#lx sp=%#lx on_cpu=%u pages=%lu\n", *(unsigned int *)$TPIDR_EL1,*(unsigned long *)$tcb,$stack,$top,$sp,*$on,*$pages
p $stack <= $sp && $sp < $top
x/2gx $stack-16
set $block = *(unsigned long *)($stack-8)
```

确认此刻 SP 在旧栈内。再用释放参数 `x0 == $stack` 匹配同一块内存，检查新的 SP 是否已经离开旧栈，旧线程的 `on_cpu` 是否归零。记录调用处的 SP，在同一层调用返回时比较堆计数。

```gdb
tbreak *0x40278dd8 if $x0 == $stack
continue
bt 3
p/d *(unsigned int *)$TPIDR_EL1
p/x $x0
p/x $sp
p $sp < $stack || $sp >= $top
p/d *$on
set $used = *$heap
p/d $used
set $sp_at_call = $sp
tbreak *0x40278ddc if $sp == $sp_at_call
continue
p/d $used-*$heap
p $used-*$heap == $block
p/d *$pages
detach
quit
```

复跑时还抓到了 T3。切出时 SP 为 `0x4a4466d0`，在栈区间 `[0x4a406b30, 0x4a446b30)` 内。释放前 SP 已换为 `0x4a5860d0`，传给分配器的指针仍是 `0x4a406b30`。这是新一轮启动中的线程，不能按相同 ID 认定它就是上一课的 T3。

两次样本中 `$used - *$heap` 都等于块头里的 `0x40010`，页帧数保持 12。每轮退出的线程编号、执行核和具体地址可能不同。堆计数是全局的，若其他核同时有分配活动，差值也可能改变。判断是否归还了目标栈时，优先看同一指针、回收调用栈和块头。

## 8. 用三个问题自测

1. **页帧池的第 65 号下标对应哪个位？** `65 / 64 = 1`，`65 % 64 = 1`，对应 `bitmap[1]` 的第 1 位，掩码为 `0x2`。换成绝对 PFN 还要加 `base_pfn`。
2. **一个进程释放了共享页表的一个引用，空闲页一定增加吗？** 只有最后一个引用释放后才会把这张页表占用的页帧归还。
3. **线程已经是 Terminated，能立即复用它的内核栈吗？** 还要确认执行已经离开这块栈，旧现场不再被 CPU 使用。状态改变、切换栈、归还内存是不同的时刻。

**[下一课　MMU、虚拟地址与写时复制](07-mmu-virtual-memory.md)**　我们已经找到了根页表的物理地址 `0x5a3f8000`，也看到了表项 `0x5a3fb003`。低位的 `003` 有什么含义？给定一个用户虚拟地址，CPU 怎样从根页表一步步找到真正存放数据的物理页？第七课沿着 MMU 的地址转换过程继续追。
