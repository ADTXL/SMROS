---
title: 系统调用
chapter: "09"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: c854693
verified_platform: QEMU 8.2.2 / virt GICv4 / Cortex-A710 / 4 vCPU / 2 GiB / c854693-dirty（文件标识见实验记录）
status: verified
---

# 第 09 课　系统调用

[学习首页](README.md) · [上一课　进程与用户态](08-process-user-mode.md) · [跨页示例](#range) · [动手复现](#lab)

**指针的第一个字节可读，能保证后面 87 个字节也可读吗？** 在本课的 SMROS 实验中，前 64 个字节位于主线程栈内，后 24 个字节落在未映射页。内核在读取参数内容之前就拒绝了请求。返回用户态后，程序还能正常打印错误消息。

上一课跟着新线程走到了 `worker`。这一次留在**发起请求的主线程**，观察它调用 `pthread_create` 的全过程。三次启动都运行同一个程序，后两次用 GDB 在异常入口修改本次请求的寄存器。

| 实验 | 传给内核的地址和长度 | `clone3` 返回给创建者的 `x0` | C 程序收到的 `pthread_create` 返回值 | 串口结果 |
| --- | --- | --- | --- | --- |
| A　正常创建 | `0x1fffea40`，88 字节 | `2`（新线程的 TID） | `0` | `counter=6` |
| B　末尾越过映射 | `0x1fffefc0`，88 字节 | `-14`（`EFAULT`） | `14` | `Bad address` |
| C　参数块太短 | `0x1fffefc0`，63 字节 | `-22`（`EINVAL`） | `22` | `Invalid argument` |

读完这节课，应该能在源码中指出三个位置。哪条指令进入内核？哪个判断拒绝了请求？谁把错误码放回了用户寄存器？

## 1. 从普通函数调用走到系统调用

用户程序在 EL0 运行。调用 `pthread_create` 时，CPU 先跳到用户库函数，依然处于 EL0。用户库准备好新线程的栈、TLS 等参数，需要内核创建可调度的线程时，才执行 `svc` 请求内核服务。

这次在用户库中看到两条相邻的指令。

<!-- trace -->
```asm
0x120fb664:  svc  #0x0
0x120fb668:  cmp  x0, #0x0
```

`svc #0` 里的 0 容易让人误以为调用号是 0。在这里，**选择服务靠 `x8`**。这次它的值是 [435，对应 clone3](../../src/syscall/syscall.rs#L597 "const:ARM64_SYS_CLONE3")。`x0` 是参数块的用户虚拟地址，`x1` 是其字节数。寄存器只传了地址和长度，参数内容还在用户内存中。

`svc` 触发同步异常，CPU 通过异常向量进入 EL1。在 [lower_sync_a64](../../src/kernel_lowlevel/ARM64/boot.rs#L552 "asm:lower_sync_a64") 处，`ESR_EL1` 的第 31 到 26 位给出异常类别。汇编认出 `0x15` 才会走这条 AArch64 系统调用路径。这里有两个独立的判断。

| 问题 | 本次答案 |
| --- | --- |
| CPU 为什么进入这个异常处理程序？ | `ESR_EL1.EC = 0x15`，用户执行了 AArch64 的 `svc` |
| 用户想让内核做什么？ | `x8 = 435`，申请 `clone3` |

进入内核时，创建者仍在执行。等到内核成功创建、发布新线程后，调度器才有机会选中那个新线程。

## 2. 为什么到 Rust 入口时，x0 变了？

先看汇编节选。中间省去其他寄存器的保存以及异常类别判断。

<!-- excerpt: src/kernel_lowlevel/ARM64/boot.rs -->
```asm
sub     sp, sp, #0x310
stp     x0, x1, [sp, #0]
stp     x8, x9, [sp, #64]
mov     x0, sp
ldr     x1, [sp, #64]
ldp     x2, x3, [sp, #0]
ldp     x4, x5, [sp, #16]
ldp     x6, x7, [sp, #32]
bl      handle_syscall_simple
str     x0, [sp, #0]
```

第一条指令从内核栈留出 `0x310` 字节，保存被打断的用户寄存器。这片内存称为**异常帧**。对照 [Aarch64ExceptionFrame](../../src/kernel_lowlevel/ARM64/context_shared.rs#L3 "struct:Aarch64ExceptionFrame") 可以算出大小。32 个 8 字节的通用寄存器槽、32 个 16 字节的向量寄存器槽，再加两个 8 字节的浮点控制和状态字段，一共 784 字节。

接下来汇编要调用 Rust 函数。它按函数签名重新摆放参数，所以同名寄存器在两个断点代表不同的东西。

| 停在哪里 | `x0` | `x1` | `x2` | `x3` |
| --- | --- | --- | --- | --- |
| 刚进 `lower_sync_a64` | 参数块地址 | 长度 | 本调用不用 | 本调用不用 |
| 刚进 `handle_syscall_simple` | 异常帧地址 | 调用号 | 参数块地址 | 长度 |
| 实验 B 的 Rust 入口 | `0x4a406510` | `435` | `0x1fffefc0` | `88` |

此时有两处内存，别把它们混在一起。`0x4a406510` 是内核栈上的地址，里面的第一个 8 字节保存着用户传来的指针 `0x1fffefc0`。沿这个指针再去读，才会碰到用户参数块。

### 顺着真正的调用点找源码

1. 汇编的 `bl` 调用 [handle_syscall_simple](../../src/syscall/syscall_dispatch.rs#L54 "fn:handle_syscall_simple")。同文件另有一个 [handle_syscall](../../src/syscall/syscall_dispatch.rs#L27 "fn:handle_syscall") 只返回 `ENOSYS`。从汇编调用点出发，能避开这个容易混淆的相似函数。
2. [El0SyscallGuard](../../src/syscall/uaccess.rs#L45 "struct:El0SyscallGuard") 按当前线程记录异常前的状态。内核现在运行在 EL1，仍能据此[判断请求来自 EL0](../../src/syscall/uaccess.rs#L111 "fn:el0_syscall_active")。这条路径[禁止直接按内核缓冲区处理传入的地址](../../src/syscall/linux_process_memory.rs#L2885 "fn:in_process_kernel_copy_allowed")。
3. 分发器判断[调用号所属的接口](../../src/syscall/syscall_bridge.rs#L7 "fn:is_linux_syscall_number")。本例走 Linux 兼容路径，[with_linux_syscall_frame](../../src/syscall/linux_syscall_context.rs#L34 "fn:with_linux_syscall_frame") 暂存当前线程的帧指针、返回地址和状态。[dispatch_linux_syscall](../../src/syscall/syscall.rs#L18770 "fn:dispatch_linux_syscall") 将前两个参数交给 `sys_clone3`。

<a id="range"></a>

## 3. 跨页的 88 字节，内核怎样检查？

### 3.1 先确定实际要读多少

直接读 [sys_clone3](../../src/syscall/syscall.rs#L14908 "fn:sys_clone3") 的前半段。

<!-- source: src/syscall/syscall.rs -->
```rust
const CLONE_ARGS_MIN_SIZE: usize = 64;
const CLONE_ARGS_KNOWN_SIZE: usize = 88;
if args == 0 || size < CLONE_ARGS_MIN_SIZE {
    return Err(SysError::EINVAL);
}
let read_size = core::cmp::min(size, CLONE_ARGS_KNOWN_SIZE);
if !linux_user_range_readable(args, read_size) {
    return Err(SysError::EFAULT);
}
let pid = linux_process::current_pid()?;
let mut bytes = [0u8; CLONE_ARGS_KNOWN_SIZE];
linux_process_memory::copy_from_process(pid, args, &mut bytes[..read_size])?;
```

这里的顺序决定了实验结果。实验 C 中 63 小于 64，第一个判断就返回 `EINVAL`。实验 B 的长度满足要求，要继续检查完整的 88 个字节。即使传入 128，这版实现也只取自己认识的前 88 字节。这个上限和空指针的错误码都是当前 `sys_clone3` 的具体选择。

### 3.2 在纸上把请求拆开

[加载器](../../src/user_level/services/run_elf.rs#L502 "fn:prepare_dynamic_loader") 在[用户栈上界](../../src/syscall/linux_process_memory_logic_shared.rs#L9 "const:LINUX_STACK_TOP")下方建立栈映射。实验 B 把指针放在距上界 64 字节的位置。

```text
0x1fffefc0                    0x1ffff000                 0x1ffff018
     |--------- 64 B --------------|------- 24 B -------------|
     |       已映射的栈页末尾       |       下一页未映射       |
```

- 第一页能容纳 `0x1ffff000 - 0x1fffefc0 = 0x40` 字节，即 64 字节。
- 剩下 `88 - 64 = 24` 字节。最后一个需要读取的地址是 `0x1ffff017`。
- 两端都在 SMROS 的用户地址窗口内，但第二页没有映射。**地址在窗口内、页已映射、允许本次访问，是三个不同条件。**

### 3.3 先查映射记录，再查页表

[linux_user_range_readable](../../src/syscall/syscall.rs#L14898 "fn:linux_user_range_readable") 经 [user_range_readable](../../src/syscall/linux_process_memory.rs#L3385 "fn:user_range_readable") 进入当前进程的 [range_accessible](../../src/syscall/linux_process_memory.rs#L3885 "fn:range_accessible")。读这段代码要留意两个可能提前返回的位置。

1. **映射能连续覆盖吗？** [linux_mapping_access_range_covered](../../src/syscall/linux_process_memory_logic_shared.rs#L1162 "fn:linux_mapping_access_range_covered") 用 `checked_add` 计算结束位置，避免地址加长度溢出。它从起点沿地址递增方向推进游标，每次找权限满足要求、能覆盖当前位置的映射。相邻映射可以接力，中间有空洞就停下。本例栈映射只能覆盖到 `0x1ffff000`，剩下 24 字节没有对应映射。
2. **页表允许读吗？** 只有上一步通过，才会按[页内剩余长度](../../src/syscall/linux_process_memory_logic_shared.rs#L1142 "fn:linux_user_copy_chunk")逐页检查。[translate_user](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L568 "line:pub(crate) fn translate_user(&self, vaddr: usize, write: bool) -> Option<usize> {") 检查用户地址范围、末级页表项、用户访问权限以及物理页帧是否可用。

实验 B 在范围检查时就可以拒绝请求。后面用 GDB 读页表，是我们从另一个角度核对边界。这里没有让用户程序自己去执行一条读取未映射地址的指令，也不需要等到 CPU 报缺页异常。

### 3.4 校验通过后，参数复制到哪里？

实验 A 走到 [copy_from_process](../../src/syscall/linux_process_memory.rs#L1865 "fn:copy_from_process")。进程的 [copy_from_user](../../src/syscall/linux_process_memory.rs#L3872 "line:fn copy_from_user(&self, address: usize, out: &mut [u8]) -> Result<(), SysError> {") 再次检查范围，随后交给 [ARM64 地址空间](../../src/kernel_lowlevel/ARM64/user_address_space.rs#L314 "fn:copy_from_user")。底层在[校验复制范围](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L674 "fn:validate_copy")后，逐页翻译地址并[复制对应物理页中的字节](../../src/kernel_lowlevel/ARM64/user_address_space.rs#L82 "fn:copy_from_physical")。相邻的虚拟页可以落在不相邻的物理页上。

复制完成后，`sys_clone3` 从内核局部数组 `bytes` 解析标志、栈地址、TLS 等字段。**读出参数块中的指针后，还要检查它指向的内存。** 比如，若要求把新 TID 写到 `parent_tid` 指向的位置，[sys_clone](../../src/syscall/syscall.rs#L14754 "fn:sys_clone") 还要[检查目标对齐和可写性](../../src/syscall/syscall.rs#L14887 "fn:linux_clone_tid_destination_valid")。

## 4. 从 Rust 的 Err 到串口的 Bad address

以实验 B 为例，沿原路返回。

1. [SysError](../../src/syscall/syscall.rs#L255 "enum:SysError") 定义 `EFAULT = 14`。[linux_sys_result_to_u64](../../src/syscall/syscall_bridge.rs#L69 "fn:linux_sys_result_to_u64") 将错误交给[负错误码转换逻辑](../../src/syscall/syscall_bridge_shared.rs#L78 "line:macro_rules! smros_linux_errno_to_u64_body {")。GDB 按十六进制显示 `0xfffffffffffffff2`，按 64 位有符号整数显示 `-14`。
2. Rust 函数返回时，`x0` 已经是这个错误码，内核栈上保存的 `x0` 仍是旧指针。第 2 节最后的 `str x0, [sp, #0]` 用结果覆盖旧指针。稍后 [restore_lower_el_frame](../../src/kernel_lowlevel/ARM64/boot.rs#L640 "asm:restore_lower_el_frame") 执行 `ldp x0, x1, [sp, #0]`，把结果装回 `x0`。
3. 本次没有信号改变返回现场。`eret` 回到用户库的 `cmp x0, #0`。到 `pthread_create` 返回时，C 程序拿到正错误号 `14`。[示例程序](../../src/user_level/apps/pthread_mutex_futex.c#L272 "line:static void contended(unsigned int threads, unsigned long iters)") 先做 `errno = rc`，再由 [die](../../src/user_level/apps/pthread_mutex_futex.c#L132 "line:static void die(const char *msg)") 调用 `perror` 打印 `Bad address`，最后执行 `_exit(1)`。

所以 Shell 显示的退出码 1 是示例程序自己选的。只看这个 1，无法分辨是 `EFAULT` 还是 `EINVAL`。其他库函数也可能采用不同的报错约定。

### 为什么返回地址没有再加 4？

这次进入异常时 `ELR_EL1` 已经是 `0x120fb668`，恰好指向 `svc` 后面的 `cmp`。[返回地址调整函数](../../src/user_level/apps/user_test.rs#L162 "fn:syscall_should_advance_elr") 的[默认逻辑](../../src/user_level/services/user_logic_shared.rs#L73 "line:macro_rules! smros_user_syscall_should_advance_elr_body {") 返回 0。再加 4 就会跳过比较指令。

和[第七课的写时复制](07-mmu-virtual-memory.md#fork)对照。那次触发异常的存储尚未完成，内核修好映射后要重试同一条指令。这次 `svc` 请求已经处理完，即使结果是错误，也要交给下一条用户指令处理。

<a id="lab"></a>

## 5. 动手复现　用五个断点观察一次调用

### 5.1 检查环境和指令位置

使用[学习首页](README.md)的四核快照环境。三组实验各启动一次 QEMU。A 保留正常参数，B、C 在 GDB 里修改客体当前 CPU 的寄存器，故意让本次创建失败。无需修改程序文件。每次退出 QEMU 后重新启动，避免沿用上一次的进程和断点。

在宿主机仓库根目录执行以下命令。

```bash
elf=target/aarch64-unknown-none/release/smros
app=host_shared/pthread_mutex_futex.elf
sha256sum kernel8.img "$elf" "$app"
gdb-multiarch -nx -batch "$elf" \
    -ex 'x/i lower_sync_a64+188' \
    -ex 'x/i restore_lower_el_frame+148'
gdb-multiarch -nx -batch "$app" -ex 'disassemble main' | grep -A1 'pthread_create@plt'
```

本次镜像串口标识为 `c854693-dirty`，审核时 `src/` 和 `host_shared/` 的已跟踪文件与基线一致。

```text
a1d10dd50b5c8add873ee978b7e016a341793b3716e3115f8686dbf7976ef5cd  kernel8.img
a7577b661a71b95ac6479b99cfafdfb6f70167f860ad5f2d5b9b971052319160  target/aarch64-unknown-none/release/smros
24f8deda306206c95533dce79efd0fe8101782cdeb554fd708f0d998442dcc52  host_shared/pthread_mutex_futex.elf
```

两个内核断点应分别落在 `str x0, [sp]` 和 `eret`。本次 `main` 里调用 `pthread_create@plt` 后的第一条指令在偏移 `0xf64`，加上[主程序加载基址](../../src/syscall/linux_process_memory_logic_shared.rs#L4 "const:LINUX_MAIN_BASE") 得 `0x10000f64`。换镜像后先重新定位。若第一个断点一直不命中，检查用户库是否仍用 `clone3` 创建线程。

### 5.2 每轮都执行　停在创建者的异常入口

在终端 A 定义首页的 Bash 函数，再执行下面一行。

```bash
run_smros_lesson -S -gdb tcp:127.0.0.1:1234
```

终端 B 打开配套符号文件。

```bash
gdb-multiarch -nx target/aarch64-unknown-none/release/smros
```

在 B 的 GDB 中执行到 `continue`。等终端 A 出现 `smros:/>`，在 A 输入本课的命令，再回到 B 执行余下几行。

```text
run /shared/pthread_mutex_futex.elf contended 2 3
```

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 435
continue
info registers x8 x0 x1 ELR_EL1 TTBR0_EL1
set $resume = $ELR_EL1
set $ksp = (unsigned long)$sp
x/2i $resume-4
```

本次看到 `x8 = 435`、`x0 = 0x1fffea40`、`x1 = 88`，`$resume` 指向 `cmp`。`$ksp` 保存刚进入异常时的内核栈指针，稍后用来确认跟踪的是创建者。

### 5.3 每轮只选一组

**A　正常请求。** 保持现场原样，直接执行 5.4。

**B　让最后 24 字节落在未映射页。** 前四行按[第七课](07-mmu-virtual-memory.md#lab)的方法读取页表。`0x1fffe000` 和 `0x1ffff000` 的三级索引分别为 `(0, 255, 510)`、`(0, 255, 511)`。确认前一项有效、后一项为零，且 `x1 = 88`，再执行最后两行。若布局不同，先按实际映射重新选边界。

```gdb
set $mask9 = 0x0000fffffffff000
set $l29 = (*(unsigned long *)($TTBR0_EL1 & $mask9)) & $mask9
set $l39 = (*(unsigned long *)($l29+255*8)) & $mask9
x/2gx $l39+510*8
set $x0 = 0x1fffefc0
p/x $x0+$x1
```

本次两个表项分别为 `0x006000005a44c743`、`0x0000000000000000`。修改后结束地址为 `0x1ffff018`。这里只改变参数块的起始地址，没有把原来的 88 字节搬过去。这个实验成立的关键在于，检查整个范围发生在解析参数内容之前。

**C　同样的起点，只声明 63 字节。** 新开一轮，执行完 5.2 后输入下面两行。

```gdb
set $x0 = 0x1fffefc0
set $x1 = 63
```

这次请求的 63 字节都在第一页内，长度却达不到结构要求。可以在继续之前猜一猜返回值。

### 5.4 每轮都执行　跟踪异常帧和返回值

在终端 B 执行下面的命令。每次 `continue` 都会停在下一个观察点。两个 `si` 分别单步执行写回指令和 `eret`。

```gdb
set $ptr9 = $x0
set $len9 = $x1
tbreak *handle_syscall_simple if $x1 == 435 && $x2 == $ptr9
continue
info registers x0 x1 x2 x3
set $frame9 = $x0
p/x $ksp - $frame9
p *(unsigned long *)$frame9 == $ptr9 && *(unsigned long *)($frame9+8) == $len9
p/d *(unsigned long *)($frame9+64)
tbreak *(lower_sync_a64+188) if (unsigned long)$sp == $frame9
continue
x/i $pc
x/gx $frame9
p/x $x0
p/d (long)$x0
si
p/d *(long *)$frame9
tbreak *(restore_lower_el_frame+148) if (unsigned long)$sp == $ksp && $ELR_EL1 == $resume
continue
x/i $pc
si
p (unsigned long)$pc == $resume
p/d $cpsr & 15
p/d (long)$x0
tbreak *0x10000f64
continue
x/i $pc
p/d (int)$x0
detach
quit
```

用实验 B 对照五个断点。A 和 C 的操作相同，返回值见开头的表。

| 断点 | 重点观察 | 本次实验 B |
| --- | --- | --- |
| ① `lower_sync_a64` | 在现场保存前设置本轮参数 | `x0 = 0x1fffefc0`，`x1 = 88` |
| ② `handle_syscall_simple` | 栈指针差值、帧中原来的参数和调用号 | `0x310`，参数核对为 1，调用号 435 |
| ③ `str x0, [sp]` | 单步前后对比帧中第一个槽 | `0x1fffefc0` → `-14` |
| ④ `eret` | 单步后 `pc == $resume`、`cpsr` 低四位、`x0` | 1、0（EL0t）、`-14` |
| ⑤ `pthread_create` 返回点 | `mov w19, w0` 执行前的 32 位返回值 | `14` |

`detach` 后等待终端 A 打印退出码。A 组退出码为 0，B、C 组均为 1。三轮实验后各自的 Shell 都能继续响应 `meminfo`。按 **Ctrl+A** 再按 **X** 退出 QEMU。内核栈地址和 TID 可能随调度变化，复现时重点比较异常帧、返回地址和各层结果的关系。

## 6. 用三个问题自测

1. **从 `0x1fffefc0` 开始读 64 字节会跨页吗？** 最后一个字节是 `0x1fffefff`，刚好读到页尾。范围可读也不保证能创建线程，还要检查字段内容。
2. **跨页一定失败吗？** 只要两页都满足检查，内核就可以分段复制。实验 B 失败的原因是第二页缺少映射。
3. **遇到 `Bad address`，能断定程序执行了一条非法访存指令吗？** 本例中用户执行的是 `svc`，内核检查参数后返回了 `EFAULT`。排查时先看异常类别和系统调用返回值。

**[下一课　同步与 IPC](10-sync-ipc.md)**　正常运行时，串口会打印 `FUTEX_WAIT_PRIVATE` 和 `FUTEX_WAKE_PRIVATE`。线程在用户态发现锁被占用，准备进入内核睡眠，偏偏这时另一个线程释放了锁。怎样避免它错过唤醒，一直睡下去？
