---
title: 从开机到 Hello, World!
chapter: "01"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: 0a8705d
verified_platform: QEMU 8.2.2 / virt / Cortex-A710 / 4 vCPU / 2 GiB
status: verified
---

# 第 01 课　从开机到 Hello, World!

[学习首页与启动命令](README.md) · [复现 GDB 实验](#debug) · [完整启动流程](../BOOT_FLOW.md)

在 SMROS 里输入 `run /shared/hello.elf`，串口上会先后出现 Shell 提示符和程序的问候语。**Shell 自己就在 EL1 运行。`hello.elf` 在 EL0 运行，通过系统调用请 EL1 的内核输出字符。** 它们共用串口，却走了不同的路径。

这节课跟踪 CPU0。每到一个转折点都看三个量。**PC** 指向当前指令，**SP** 指向正在使用的栈，**异常级别 EL** 决定当前代码能执行哪些特权操作。即使函数名里有 `user`，也要检查 CPU 的实际状态。

在本次 ARM64 实验中，EL2 是启动时所在的异常级别，通常用于虚拟化。EL1 运行内核，EL0 运行普通应用。模式名中的 `h` 表示使用当前异常级别的栈指针，`t` 表示使用 `SP_EL0`。

> 实验记录来自 SMROS `0a8705d` 的 ARM64 release 镜像，QEMU 8.2.2，`virt,gic-version=4,virtualization=on`，Cortex-A710，4 vCPU，2 GiB RAM。以下地址用于对照同一次运行。重新构建后请按符号定位，动态分配的地址也可能变化。

```text
QEMU 把控制权交给 SMROS
  _start                         EL2   设置启动栈
    └─ eret → kernel_main        EL1   初始化硬件与内核
                └─ start_first_thread
                     └─ 恢复上下文 → Shell 线程  EL1
                                        │ run /shared/hello.elf
                                        ▼
                                 ELF 启动线程   EL1
                                        │ eret
                                        ▼
                                 动态加载器与程序 EL0
                                        │ svc
                                        ▼
                                 内核处理 write  EL1
                                        │ eret
                                        ▼
                                 从 svc 下一条指令继续 EL0
```

## 1. 还没有线程，CPU 用谁的栈？

在 SMROS 的[镜像入口 _start](../../src/kernel_lowlevel/ARM64/boot.rs#L7 "asm:_start")停下来时，GDB 显示 `PC=0x40200000`、`SP=0`、`x0=0x4a400000`，CPU 处于 EL2h。此时 CPU 已能取指和跳转，SMROS 还没有建立线程。

入口地址可以从两个地方核对。QEMU 的 `virt` 平台 RAM 从 `0x40000000` 开始，ARM64 镜像头里的 `text_offset` 是 `0x00200000`。两者相加得到 `0x40200000`，与[链接脚本](../../linker/kernel.ld#L7 "line:KERNEL_BASE = 0x40200000;")的 `KERNEL_BASE` 一致。`x0` 携带设备树地址，启动汇编先把它保存在 `x20` 中。

[启动汇编](../../src/kernel_lowlevel/ARM64/boot.rs#L24 "line:mrs x19, mpidr_el1")读取 `MPIDR_EL1` 的 Aff0 字段，在本机拓扑中识别 CPU0。主核屏蔽异常后，执行下面两条指令。

<!-- source: src/kernel_lowlevel/ARM64/boot.rs -->
```asm
ldr     x1, =__stack_top
mov     sp, x1
```

[链接脚本的 .stack 段](../../linker/kernel.ld#L56 "line:.stack (NOLOAD) : ALIGN(16)")预留了 512 KiB。CPU0 先用这块启动栈，调度器稍后才会给 Shell 分配自己的栈。

接下来，[代码检查 CurrentEL](../../src/kernel_lowlevel/ARM64/boot.rs#L92 "line:mrs x2, CurrentEL")。本次从 EL2 进入，汇编会配置 EL2 的执行环境，再准备以下寄存器。

| 寄存器 | 设置的内容 | 执行 `eret` 后的作用 |
| --- | --- | --- |
| `SP_EL1` | `__stack_top` | EL1h 使用这块启动栈 |
| `ELR_EL2` | 标号 `8:` 的地址 | CPU 从这里继续取指 |
| `SPSR_EL2` | `0x3c5` | 切到 EL1h，DAIF 四类屏蔽位均置位 |

如果已经处在 EL1，启动代码会跳过这次降级。两条路径汇合后，CPU0 清零 `.bss`，设置异常向量基址 `VBAR_EL1`，打开 GIC 系统寄存器接口与 FP/SIMD，恢复 `x0`，最后执行 `bl kernel_main`。进 Rust 时实测 `SP=0x5a3a3000`，`x0` 仍为 `0x4a400000`。

## 2. 谁启动调度器？

CPU0 沿着启动栈直接执行 [kernel_main](../../src/main.rs#L587 "fn:kernel_main")。函数签名里的 `-> !` 表示它不会正常返回。把串口打印先略去，按源码可以分成四段。

| 位置 | CPU0 做了什么 | 接下来能做什么 |
| --- | --- | --- |
| [平台初始化](../../src/main.rs#L587 "fn:kernel_main") | 识别平台，初始化串口、GIC、定时器和 SMP 状态 | 输出调试信息，准备中断源 |
| [内存与对象](../../src/main.rs#L634 "line:kernel_lowlevel::memory::init();") | 初始化内存管理、内核对象、系统调用、MMU 和 Channel | 管理内存、权限和通信对象 |
| [服务与多核](../../src/main.rs#L664 "line:crate::user_level::init();") | 初始化上层服务和调度器，启用定时器中断，解除 CPU 屏蔽，启动副核 | 多核开始工作，本次串口显示 `Online CPUs: 4/4` |
| [交给 Shell](../../src/main.rs#L692 "line:crate::user_level::user_shell::start_user_shell();") | 创建 Shell，调用 `start_first_thread()` | 从启动代码转交给就绪线程 |

这里有两个容易读错的地方。`syscall::init()` 在 MMU 初始化前后各出现一次。串口还会打印 `Shell will start on next scheduler tick`，但紧接着 `kernel_main` 就主动调用了 `start_first_thread()`。本次断点命中了这条直接启动路径。

## 3. 一个普通函数怎样变成线程？

[Shell 的创建代码](../../src/user_level/services/user_shell.rs#L15105 "fn:start_user_shell")把入口、名称和 CPU 亲和性传给调度器。

<!-- source: src/user_level/services/user_shell.rs -->
```rust
let thread_id = scheduler().create_thread_on_cpu(shell_thread_wrapper, "user_shell", Some(0));
```

入口 [shell_thread_wrapper](../../src/user_level/services/user_shell.rs#L15133 "fn:shell_thread_wrapper")只创建 `UserShell` 并调用 `shell.run()`。创建线程时，内核先把这个函数地址存起来。

1. [调度器](../../src/kernel_objects/scheduler.rs#L998 "fn:create_thread_with_state_locked")寻找空闲的线程控制块（TCB），为它分配独立的线程栈。此版本 ARM64 [默认栈大小](../../src/kernel_lowlevel/ARM64/thread.rs#L28 "const:DEFAULT_STACK_SIZE")为 256 KiB。
2. [ThreadControlBlock::init](../../src/kernel_lowlevel/ARM64/thread.rs#L270 "fn:init")填入 ID、名称、时间片和 CPU 亲和性，用栈首地址加栈大小算出栈顶。
3. [CpuContext::new](../../src/kernel_lowlevel/ARM64/thread.rs#L71 "line:pub fn new(entry: extern &quot;C&quot; fn() -> !, stack_top: u64) -> Self {")构造线程第一次运行需要的寄存器值。调度器把线程标为 `Ready`，并更新就绪位图。

**新线程从未运行过，怎么会有可以“恢复”的现场？** 第一份现场由内核构造。看这次在 `context_switch_start` 入口读出的 TCB，就能预测接下来要执行的代码。

| 上下文字段 | 初始用途 | 本次从 TCB 读出的值 |
| --- | --- | --- |
| `pc` | 先进入[公共跳板 thread_start_trampoline](../../src/kernel_lowlevel/ARM64/context_switch.S#L205 "asm:thread_start_trampoline") | `0x40236be4` |
| `sp` | Shell 独立栈的栈顶 | `0x4a6bf4f0` |
| `x19` | 跳板随后要运行的 `shell_thread_wrapper` | `0x402d11ec` |

源码还把 `lr` 初始化为 `thread_exit_wrapper`。本次 Shell 入口本身不会正常返回。

## 4. 哪一条指令真正换了栈？

[start_first_thread](../../src/kernel_objects/scheduler.rs#L2618 "fn:start_first_thread")持有调度锁，从槽位 1 开始查找第一个 `Ready` 线程。本次选中 ID 1 的 Shell。调度器将其标为 `Running`，更新 CPU0 的当前线程和时间片，离开锁的作用域，再调用 [start_context](../../src/kernel_lowlevel/ARM64/thread.rs#L423 "fn:start_context")。

此时调度器已经记下了新的当前线程，CPU 还在启动栈上。[context_switch_start](../../src/kernel_lowlevel/ARM64/context_switch.S#L142 "asm:context_switch_start")负责把内存里的状态装进 CPU。以下节选保留了换栈和跳转的关键指令。

<!-- excerpt: src/kernel_lowlevel/ARM64/context_switch.S -->
```asm
context_switch_start:
// 省略 IRQ 屏蔽
add     x16, x0, #0x10       // x0 指向 TCB，x16 指向 CpuContext
// 省略系统寄存器与 SIMD 恢复
ldr     x17, [x16, #0xF8]
mov     sp, x17              // 从这里开始使用新线程的栈
ldp     x19, x20, [x16, #0x98]
// 省略其余通用寄存器恢复
ldr     x16, [x16, #0x100]   // 取出预先填写的 pc
// 省略 IRQ 解屏蔽
br      x16                  // 进入公共跳板

thread_start_trampoline:
    msr     daifclr, #2
    br      x19              // 跳到 Shell 入口
```

对照断点，看看刚才从 TCB 读到的三个值在哪里出现。

| 断点 | PC | SP | CPU 模式 |
| --- | --- | --- | --- |
| `_start` | `0x40200000` | `0` | EL2h |
| `kernel_main` | `0x402f63a4` | `0x5a3a3000` | EL1h |
| `start_first_thread` | `0x402bb700` | `0x5a3a2fd0` | EL1h |
| `context_switch_start` | `0x40236b18` | `0x5a3a2f70` | EL1h |
| `thread_start_trampoline` | `0x40236be4` | `0x4a6bf4f0` | EL1h |
| Shell 入口 | `0x402d11ec` | `0x4a6bf4f0` | EL1h |

跳板的 PC 和 SP 与预填值完全一致，接着 PC 变成 `x19` 保存的地址。整个过程留在 EL1。这个镜像里 `user_shell_entry` 与 `shell_thread_wrapper` 两个符号地址相同，GDB 可能显示前者。判断权限时看 CPU 模式即可。

这里还有个重要区别。第一次启动用的 `context_switch_start` 只装入新现场。以后在线程间切换，普通的 [context_switch](../../src/kernel_lowlevel/ARM64/context_switch.S#L34 "asm:context_switch") 还要先保存旧现场，让旧线程有机会继续运行。

## 5. 输入 run 后，CPU 什么时候进入 EL0？

在 Shell 里执行 `run /shared/hello.elf`。[ELF 启动线程](../../src/user_level/services/run_elf.rs#L261 "fn:run_elf_launcher_entry")登记任务和地址空间，准备动态加载器与用户栈，再把入口地址、栈顶和页表根地址交给 [switch_to_el0](../../src/user_level/apps/user_process.rs#L507 "fn:switch_to_el0")。

这里要区分两个入口。串口显示的 `0x640` 是 `hello.elf` 这个动态 PIE 文件的 ELF 入口值。内核先把控制权交给它的解释器 `ld-linux-aarch64.so.1`，所以首次进入 EL0 时看到的是动态加载器的运行地址。

[ARM64 的 switch_to_user](../../src/kernel_lowlevel/ARM64/cpu.rs#L283 "fn:switch_to_user") 在本次运行中完成了下面的设置。

| 寄存器 | 实测传入值 | 用途 |
| --- | --- | --- |
| `TTBR0_EL1` | `0x5a3af000` | 指向这次使用的页表根，代码还执行了 TLB 失效与屏障指令 |
| `SP_EL0` | `0x1fffee30` | 用户栈顶 |
| `ELR_EL1` | `0x1101aa00` | 返回后执行的第一条用户态指令 |
| `SPSR_EL1` | `0` | 返回到 EL0t |

单步执行 `eret`，同时观察 PC、SP 和异常级别。

```text
执行前    PC=0x402f72f4    SP=0x4a6ff210    EL1h
执行后    PC=0x1101aa00    SP=0x1fffee30    EL0t
```

启动线程在执行 `eret` 前已经装入了新的页表根，CPU 此时仍在 EL1。执行 `eret` 后才进入 EL0。对照上一节的 `br x19`，可以看到切换地址空间、切换线程和切换异常级别分别发生在哪一步。

## 6. 怎样追踪打印出来的 14 个字节？

动态加载器启动期间还有其他系统调用。为了只观察输出，给 `lower_sync_a64` 加上条件 `x8 == 64`。在这版 SMROS 的 [ARM64 系统调用号表](../../src/syscall/syscall.rs#L327 "const:ARM64_SYS_WRITE")中，64 代表 `write`。

用户代码执行 `svc #0` 后，CPU 进入 EL1 的同步异常入口。此时还没改写参数寄存器，GDB 读到以下值。

| 寄存器 | 值 | 含义 |
| --- | --- | --- |
| `x8` | `0x40` | 系统调用号 64 |
| `x0` | `1` | 标准输出文件描述符 |
| `x1` | `0x1d0002a0` | 用户缓冲区地址 |
| `x2` | `0xe` | 请求写入 14 字节 |

用 `x/14cb $x1` 读取缓冲区，按顺序拼起来正是 `Hello, World!\n`。结尾的换行也占一个字节。用 C 的调用形式表达这次请求，就是 `write(1, "Hello, World!\n", 14)`。

接下来的三个步骤把请求和结果连起来。

1. [异常汇编](../../src/kernel_lowlevel/ARM64/boot.rs#L552 "asm:lower_sync_a64")保存寄存器，提取 `ESR_EL1[31:26]`。异常类 `0x15` 表示 AArch64 SVC。调用 `handle_syscall_simple` 前，汇编把现场指针放入 `x0`，把调用号移到 `x1`，把原来的参数放至 `x2–x7`。所以换一个断点，寄存器的含义也跟着变。
2. [Linux 分发分支](../../src/syscall/syscall.rs#L18852 "line:ARM64_SYS_WRITE => sys_write(args[0], args[1], args[2]),")选中 [sys_write](../../src/syscall/syscall.rs#L8744 "fn:sys_write")。这条标准输出路径检查用户缓冲区可读性，分块复制数据，交给 `linux_fd_write_bytes`，累计实际写入的字节数。
3. [返回路径](../../src/kernel_lowlevel/ARM64/boot.rs#L615 "line:str x0, [sp, #0]")把结果写回已保存的 `x0` 槽位，[恢复寄存器](../../src/kernel_lowlevel/ARM64/boot.rs#L640 "asm:restore_lower_el_frame")，执行 `eret`。这次回到 EL0 时，`x0=0xe`，即成功写入 14 字节。

GDB 在返回后反汇编了两条相邻指令。

<!-- trace -->
```asm
   0x120f19c4:  svc  #0x0
=> 0x120f19c8:  mov  x19, x0
```

返回后继续执行 `svc` 的下一条指令。AArch64 的 SVC 已将这个返回地址放进 `ELR_EL1`，正常路径无需再加 4。随后串口出现 `exit code: 0 (success)`。**14 是这次写操作的返回值，0 是程序的退出码。**

## 7. 回头看这三种切换

| 观察点 | 执行上下文 | CPU 模式 | 判断依据 |
| --- | --- | --- | --- |
| 启动代码交给 Shell | 开始运行 Shell 线程 | EL1h → EL1h | 栈和 PC 与 TCB 中的预填值吻合 |
| ELF 启动线程执行 `eret` | 同一线程开始执行用户代码 | EL1h → EL0t | 页表根已设置，PC 和 SP 变为加载器入口和用户栈 |
| 用户程序执行 `svc` | 当前线程进入内核处理请求 | EL0t → EL1h | 异常入口仍能读到调用号和用户参数 |
| `write` 返回 | 原线程继续执行用户代码 | EL1h → EL0t | PC 指向 `svc` 下一条指令，`x0` 带回结果 |

系统调用期间也可能发生调度。表中描述的是进入和返回两个边界，仅凭特权级变化无法判断期间是否运行过别的线程。

<a id="debug"></a>

## 动手复现

先按[学习首页](README.md)准备镜像、实验磁盘和 Bash 函数。如果普通启动的 QEMU 仍在运行，先按 **Ctrl+A**，松开后按 **X**。下面使用两个终端，同一套内核镜像和符号文件。

**终端 A** 在定义过函数的 Bash 里启动虚拟机。`-S` 会暂停 CPU，串口暂时不输出是正常的。调试端口仅监听本机。

```bash
run_smros_lesson -S -gdb tcp:127.0.0.1:1234
```

**终端 B** 在仓库根目录启动 GDB。

```bash
gdb-multiarch -nx target/aarch64-unknown-none/release/smros
```

### 实验 A　预测 Shell 的栈和入口

以下命令在 GDB 中执行。`$cpsr & 0xf` 是本课用到的模式字段，`0x9`、`0x5` 和 `0` 分别对应 EL2h、EL1h 和 EL0t。

```gdb
target remote 127.0.0.1:1234
tbreak *_start
continue
info registers pc sp x0
p/x $cpsr & 0xf
tbreak *kernel_main
continue
info registers pc sp x0
p/x $cpsr & 0xf
tbreak *context_switch_start
continue
info registers sp x0
x/gx $x0+0xa8
x/gx $x0+0x108
x/gx $x0+0x110
```

最后三行分别读取待装入的 `x19`、`sp` 和 `pc`。偏移来自[汇编布局说明](../../src/kernel_lowlevel/ARM64/context_switch.S#L11 "line:// ThreadControlBlock layout:")，都已计入 TCB 开头的 `0x10` 字节。版本改变时先核对布局。记下三个值，再继续。

```gdb
tbreak *thread_start_trampoline
continue
info registers pc sp x19
tbreak *$x19
continue
info registers pc sp
p/x $cpsr & 0xf
```

检查跳板处的 `sp` 和 `pc` 是否与内存里的值相同，下一站的 `pc` 是否等于刚才的 `x19`。

用首页的空白实验盘复测时，TCB 中的栈顶和跳板处的 SP 都是 `0x4a3700e0`，与第 4 节记录的 `0x4a6bf4f0` 不同。判断换栈是否成功，要比较同一次运行中 TCB 和寄存器里的值。

### 实验 B　捕获一次 write

在终端 B 设置断点并继续运行。

```gdb
tbreak *switch_to_el0
continue
```

等终端 A 出现提示符，输入 `run /shared/hello.elf`。断点命中后回到终端 B。下面先记录启动参数，再停在加载器入口，最后过滤出 `write`。

```gdb
info registers x0 x1 x2 sp
p/x $cpsr & 0xf
tbreak *$x0
continue
info registers pc sp
p/x $cpsr & 0xf
break *lower_sync_a64 if $x8 == 64
continue
info registers x8 x0 x1 x2
x/14cb $x1
p/x $cpsr & 0xf
tbreak *handle_syscall_simple
continue
info registers x0 x1 x2
disassemble restore_lower_el_frame,restore_lower_el_frame+160
```

在反汇编中找到 `restore_lower_el_frame` 末尾的 `eret`。本次镜像的偏移为 `+148`，如果你的反汇编不同，请替换下一行的偏移。`si` 单步执行这条指令。

```gdb
tbreak *(restore_lower_el_frame+148)
continue
x/i $pc
si
x/2i $pc-4
info registers x0 sp
p/x $cpsr & 0xf
detach
quit
```

终端 A 会继续运行。核对问候语和退出码，再退出 QEMU。

**留给下一课的问题**　第一次运行的线程由内核预填 PC。假设 Shell 运行到一半被切走，下次恢复时，谁把“运行到哪里了”写回 TCB？可以先看 [context_switch 保存 x30 的位置](../../src/kernel_lowlevel/ARM64/context_switch.S#L47 "line:stp x29, x30, [x16, #0xE8]")，再对照本课的首次启动路径。

[下一课　线程的诞生与上下文切换](02-thread-context.md)
