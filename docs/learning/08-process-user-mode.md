---
title: 进程与用户态
chapter: "08"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: c854693
verified_platform: QEMU 8.2.2 / virt GICv4 / Cortex-A710 / 4 vCPU / 2 GiB / c854693-dirty（文件标识见实验记录）
status: verified
---

# 第 08 课　进程与用户态

[学习首页](README.md) · [上一课　MMU、虚拟地址与写时复制](07-mmu-virtual-memory.md) · [实验 A　新线程如何进入用户态](#clone) · [实验 B　谁能读主线程的栈](#stack)

**同一进程的线程共享用户地址空间。每个线程有自己的执行进度、寄存器现场和栈，但只要拿到有效指针，就能访问同一地址空间里其他线程栈上仍然有效的对象。**

这次在 SMROS Shell 里运行一个小程序。主线程创建两个工作线程，每个线程给同一个计数器加 3 次。

```text
run /shared/pthread_mutex_futex.elf contended 2 3
```

先看[实验 B](#stack)里三个断点的记录。每行都停在用户态，最后一列跟踪的是同一个 C 对象。

| 停在哪里 | 页表根 `TTBR0_EL1` | 当前栈指针 `sp` | 参数 `&arg` |
| --- | --- | --- | --- |
| 主线程调用 `pthread_create` 前 | `0x5a3f8000` | `0x1fffec40` | `x3 = 0x1fffec40` |
| 第一次进入 `worker` | `0x5a3f8000` | `0x123dd8f0` | `x0 = 0x1fffec40` |
| 第二次进入 `worker` | `0x5a3f8000` | `0x125ed8f0` | `x0 = 0x1fffec40` |

为什么两个工作线程的 `sp` 离主线程的栈那么远，却都能读到它栈上的数字 3？

## 1. 先看程序传了什么

打开 [contended](../../src/user_level/apps/pthread_mutex_futex.c#L272 "line:static void contended(unsigned int threads, unsigned long iters)")。把创建和等待两个循环缩成下面的示意代码，原程序还会检查返回值。

<!-- example -->
```c
struct worker_arg arg = { .iters = iters };
for (i = 0; i < threads; i++)
    pthread_create(&tids[i], NULL, worker, &arg);
for (i = 0; i < threads; i++)
    pthread_join(tids[i], NULL);
```

`arg` 只定义了一次。每次调用都把它的地址作为第四个参数传出去。进入 [worker](../../src/user_level/apps/pthread_mutex_futex.c#L258 "line:static void *worker(void *arg)") 后，这个地址成了函数的第一个参数。

```text
工作线程 A 的 a ──┐
                  ├──→ 0x1fffec40  [ arg.iters = 3 ]  位于主线程栈上
工作线程 B 的 a ──┘
```

CPU 执行 `a->iters` 时，用指针 `a` 给出的虚拟地址去查当前页表。`sp` 帮助线程管理自己的函数调用、局部变量和返回现场。MMU 检查目标页的访问权限，并不会因为地址靠近另一个线程的 `sp` 就拒绝访问。

这里还要区分三个问题。

- **能访问吗？** 两个线程共用这张用户页表，目标页可读。
- **对象还活着吗？** 主线程等两个 `pthread_join` 都成功才离开函数。若提前返回，即使那一页依然可读，`arg` 的生命周期也已经结束。
- **会互相覆盖吗？** 大家只读 `arg.iters`。全局变量 [counter](../../src/user_level/apps/pthread_mutex_futex.c#L128 "line:static unsigned long counter;") 却要被反复修改。两个线程可能同时读到 4，又都写回 5。程序用 `mutex_lock` 和 `mutex_unlock` 保护 `counter++`。

## 2. 进程、线程和用户态分别描述什么

| 问题 | 在这个程序里看什么 |
| --- | --- |
| 属于哪个进程？ | 进程 ID（PID），该进程的地址空间、文件描述符等资源 |
| 当前调度的是谁？ | 调度器的 `ThreadId`。同一进程可有多个可独立运行、阻塞、唤醒的线程 |
| 用户程序怎样区分这些线程？ | Linux 兼容层的线程 ID（TID）。同组线程的线程组 ID（TGID）相同，对应这里的 PID |
| 当前能执行哪些操作？ | CPU 当前异常级。应用代码运行在 EL0，执行 `svc` 进入 EL1 后由内核处理请求 |

在 [sys_getpid](../../src/syscall/syscall.rs#L15285 "fn:sys_getpid") 和 [sys_gettid](../../src/syscall/syscall.rs#L15301 "fn:sys_gettid") 里可以看到两种查询。启动时 [register_root](../../src/syscall/linux_task.rs#L172 "fn:register_root") 检查首个线程的 TID 与进程 PID 相等。后来创建的线程有新的 TID。调度器编号还有独立的分配逻辑，不能拿它直接当 TID。

**一次系统调用可以在同一线程上完成 EL0 → EL1 → EL0 的往返。** 期间如果线程阻塞或被抢占，调度器也可能换到其他线程。判断是否切换线程要看当前线程身份，判断是否切换用户地址空间要看页表上下文，判断是否进入内核要看异常级。

### 第一次进入 EL0

1. Shell 的 `run` 经 [spawn_observed](../../src/user_level/services/run_elf.rs#L179 "fn:spawn_observed") 创建名为 `run_elf` 的调度线程。[run_elf_launcher_entry](../../src/user_level/services/run_elf.rs#L261 "fn:run_elf_launcher_entry") 为它登记进程、首个任务、进程内存和资源。
2. [prepare_dynamic_loader](../../src/user_level/services/run_elf.rs#L502 "fn:prepare_dynamic_loader") 映射程序和动态加载器，准备用户栈。本例最早执行的用户指令位于动态加载器，稍后才会到达 C 的 `main`。
3. 启动线程取出[当前进程的页表根](../../src/syscall/linux_process_memory.rs#L3031 "fn:current_root_paddr")，把入口、用户栈顶和页表根交给 [switch_to_el0](../../src/user_level/apps/user_process.rs#L507 "fn:switch_to_el0")。底层 [switch_to_user](../../src/kernel_lowlevel/ARM64/cpu.rs#L283 "fn:switch_to_user") 利用 `eret` 进入 EL0。

这里走的是 Shell 启动路径。当前 [sys_execve](../../src/syscall/syscall.rs#L15035 "fn:sys_execve") 只特殊处理部分内置命令和休眠请求，其他可见路径返回 `ENOSYS`，不可见路径返回 `ENOENT`。从 `run` 能启动这个 ELF，不能推断任意用户程序都能用 `execve` 替换自己的程序映像。

## 3. 创建第二个线程时，哪些东西要重做？

这份镜像里的 `pthread_create` 通过 [clone3，系统调用号 435](../../src/syscall/syscall.rs#L597 "const:ARM64_SYS_CLONE3") 进入内核。[sys_clone3](../../src/syscall/syscall.rs#L14964 "fn:sys_clone3") 从用户内存读参数，算出新线程的栈顶，再交给 [sys_clone](../../src/syscall/syscall.rs#L14810 "fn:sys_clone")。

### 3.1 先决定共享关系

本次 `flags = 0x3d0f00`。可以对照[线程标志组合](../../src/syscall/linux_task_logic_shared.rs#L28 "const:CLONE_REQUIRED_THREAD_FLAGS")和 [LinuxCloneRequest](../../src/syscall/linux_task_logic_shared.rs#L46 "struct:LinuxCloneRequest") 理解其中几位。

| 标志 | 在这次调用中的作用 |
| --- | --- |
| `CLONE_THREAD`、`CLONE_VM` | 加入调用者的线程组，共用地址空间 |
| `CLONE_FILES`、`CLONE_FS`、`CLONE_SIGHAND` | 请求共享文件描述符表、文件系统上下文和信号处理方式 |
| `CLONE_SETTLS` | 提供新线程的线程局部存储（TLS）指针，用户库可据此找到本线程的数据 |
| `CLONE_PARENT_SETTID`、`CLONE_CHILD_CLEARTID` | 创建时写入线程号，退出时清零指定位置并尝试唤醒等待者 |

SMROS 要求线程标志满足一整组条件。若没有 `CLONE_THREAD`，`sys_clone` 会另行校验参数，支持的进程创建请求转到 `sys_fork_with_child_tid`，部分组合会被拒绝。

### 3.2 先准备好现场，再让线程参与调度

1. 调度器[创建挂起的线程](../../src/kernel_objects/scheduler.rs#L969 "fn:create_suspended_thread_on_cpu")。它有自己的内核执行现场，暂时不能被选中运行。
2. 在 [aarch64_clone 模块](../../src/syscall/linux_task.rs#L1339 "line:mod aarch64_clone {") 的 `reserve_clone` 中，内核取当前进程的 `root_paddr`，用 `parent.tgid` 登记新任务，复制调用者的异常现场，把副本的 `frame.regs[0]` 设为 0。
3. [set_linux_process_start](../../src/kernel_lowlevel/ARM64/thread.rs#L127 "fn:set_linux_process_start") 保存新用户栈指针、TLS 和已有的页表根。填好启动记录、写好请求的 TID 后，`commit_clone` 才会[发布这个线程](../../src/kernel_objects/scheduler.rs#L1090 "fn:publish_suspended_thread")。这样即使另一颗 CPU 马上选中它，也能拿到启动所需的状态。

这里可以接上[第七课的父子进程实验](07-mmu-virtual-memory.md#fork)。`fork` 样例的两个页表根不同，部分页仍可共享。这里的新线程复用已有的根。为它准备用户栈可能需要新增映射、分配物理页，**多一份线程上下文并不要求再建一整套页表**。

### 3.3 新线程第一条用户指令在哪里？

新线程第一次被调度时，从内核函数 `linux_clone_child_entry` 取出 [Aarch64CloneStart](../../src/syscall/linux_task.rs#L1347 "struct:Aarch64CloneStart")，经 [Rust 封装](../../src/kernel_lowlevel/ARM64/thread.rs#L432 "fn:start_linux_clone_child") 进入 [start_linux_clone_child 汇编](../../src/kernel_lowlevel/ARM64/context_switch.S#L212 "asm:start_linux_clone_child")。

<!-- source: src/syscall/linux_task.rs -->
```rust
pub(crate) struct Aarch64CloneStart {
    pub frame: Aarch64ExceptionFrame,
    pub user_sp: u64,
    pub return_pc: u64,
    pub pstate: u64,
    pub tls: u64,
    pub root_paddr: u64,
}
```

| 记录中的值 | 汇编恢复到 | 为什么这样设置 |
| --- | --- | --- |
| `user_sp` | `SP_EL0` | 让新线程在自己的栈上调用函数 |
| `return_pc`、`pstate` | `ELR_EL1`、`SPSR_EL1` | 决定 `eret` 去哪里、恢复什么执行状态 |
| `tls` | `TPIDR_EL0` | 让用户库找到新线程的 TLS |
| `root_paddr` | `TTBR0_EL1` | 让当前 CPU 使用该进程的用户页表 |
| `frame` | 通用寄存器、浮点和向量状态等 | 其中 `x0` 已改为 0 |

**新线程先回到用户库里 `svc` 后面的指令。** 创建者从这次系统调用得到新线程的 TID，新线程得到 0。用户库根据返回值分流，随后新线程才调用 `worker(arg)`。这里说的是底层系统调用的返回值，C 程序看到的 `pthread_create` 成功返回值为 0。

## 4. 一个线程结束，其他线程怎么办？

[sys_exit](../../src/syscall/syscall.rs#L15241 "fn:sys_exit") 请求结束调用线程，[sys_exit_group](../../src/syscall/syscall.rs#L15267 "fn:sys_exit_group") 请求结束整个线程组。沿 [exit_current_process](../../src/syscall/linux_process.rs#L489 "fn:exit_current_process") 看 `process_empty` 的判断。

- 如果组内还有线程，进程回到可运行状态，返回 `TaskOnly`。另一个工作线程还能继续访问 `counter`。
- 如果组内已经没有线程，内核安排在切换出去后注销地址空间，并处理进程资源和退出状态。启动根进程的结果经 [run_elf_launcher_resume](../../src/user_level/services/run_elf.rs#L325 "fn:run_elf_launcher_resume") 收尾。

对设置了 `clear_child_tid` 的任务，[退出清理代码](../../src/syscall/linux_task.rs#L1100 "fn:complete_task_retirements") 会向指定地址写入 32 位的 0，写入成功后唤醒至多一个等待者。这给等待线程结束提供了通知机制。示例自己打印的 `FUTEX_WAIT_PRIVATE` 和 `FUTEX_WAKE_PRIVATE` 来自[演示锁的日志函数](../../src/user_level/apps/pthread_mutex_futex.c#L144 "line:static void trace_futex(const char *op, const void *addr, unsigned val)")，不能凭它们统计 `pthread_join` 的等待次数。

## 5. 实验准备

复用[学习首页](README.md)的四核快照环境。两组实验各用一次新启动。先在宿主机仓库根目录核对文件，特别是主程序里的两个符号和调用点。

```bash
elf=target/aarch64-unknown-none/release/smros
app=host_shared/pthread_mutex_futex.elf
sha256sum kernel8.img "$elf" "$app"
nm "$app" | grep -E ' (worker|counter)$'
gdb-multiarch -nx -batch "$app" -ex 'disassemble main' | grep 'pthread_create@plt'
gdb-multiarch -nx -batch "$elf" -ex 'x/i (start_linux_child_register_restore+156)'
```

本次启动标识为 `c854693-dirty`，源码审核基线见页首。三个文件的 SHA-256 如下。

```text
a1d10dd50b5c8add873ee978b7e016a341793b3716e3115f8686dbf7976ef5cd  kernel8.img
a7577b661a71b95ac6479b99cfafdfb6f70167f860ad5f2d5b9b971052319160  target/aarch64-unknown-none/release/smros
24f8deda306206c95533dce79efd0fe8101782cdeb554fd708f0d998442dcc52  host_shared/pthread_mutex_futex.elf
```

- 实验 A 需要确认 [start_linux_child_register_restore](../../src/kernel_lowlevel/ARM64/context_switch.S#L250 "asm:start_linux_child_register_restore") 加 156 字节处是 `eret`。两个入口共用这段恢复代码，GDB 可能显示 `start_linux_process_child+204`。
- 实验 B 用[主程序加载基址](../../src/syscall/linux_process_memory_logic_shared.rs#L4 "const:LINUX_MAIN_BASE") `0x10000000` 加上 PIE 文件内的符号值。调用 `pthread_create` 的指令偏移为 `0xf60`，`worker` 为 `0x14c0`，`counter` 为 `0x20028`。换镜像要重新定位，宿主机文件也要与客体内嵌版本对应。

每组实验先在终端 A 定义首页的 Bash 函数并运行下面一行。

```bash
run_smros_lesson -S -gdb tcp:127.0.0.1:1234
```

终端 B 从仓库根目录打开 GDB。

```bash
gdb-multiarch -nx target/aarch64-unknown-none/release/smros
```

在终端 B 逐行执行对应的 GDB 命令。执行到第一个 `continue` 后，等终端 A 出现 `smros:/>`，在 A 输入以下命令，再回到 B 继续。`detach` 后等串口打印退出码，按 **Ctrl+A** 再按 **X** 结束本次 QEMU。

```text
run /shared/pthread_mutex_futex.elf contended 2 3
```

<a id="clone"></a>

## 6. 实验 A　单步跨过新线程的第一次 eret

第一个断点在 [lower_sync_a64](../../src/kernel_lowlevel/ARM64/boot.rs#L552 "asm:lower_sync_a64")。`ESR_EL1` 的异常类别 `0x15` 筛选 AArch64 的 `svc`，`x8` 筛选 `clone3`。第二个断点在新线程返回 EL0 前。先猜一猜，两处的 `ELR_EL1` 会相同吗？

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 435
continue
x/8gx $x0
set $args8 = (unsigned long *)$x0
info registers x0 x1 TTBR0_EL1 ELR_EL1 SP_EL0 TPIDR_EL0 sp
set $root = $TTBR0_EL1
set $resume = $ELR_EL1
set $newsp = $args8[5]+$args8[6]
set $newtls = $args8[7]
set $tidptr = $args8[3]
set $creator = *(unsigned long *)($TPIDR_EL1+8)
p/d $creator
tbreak *(start_linux_child_register_restore+156)
continue
x/i $pc
info registers x0 TTBR0_EL1 ELR_EL1 SP_EL0 TPIDR_EL0 sp
p/d *(unsigned long *)($TPIDR_EL1+8)
p/d *(int *)$tidptr
p $TTBR0_EL1 == $root && $ELR_EL1 == $resume
p $SP_EL0 == $newsp && $TPIDR_EL0 == $newtls
p/d $cpsr & 15
si
p/d $cpsr & 15
info registers pc sp x0
x/4i $pc
detach
quit
```

### 读出每个参数

`x0` 指向用户参数块，`x1 = 0x58` 是字节数。`x/8gx` 只查看前八个 64 位字段。按 `sys_clone3` 的读取偏移逐个核对。

| 偏移（字节） | 本次读数 | 用途 |
| --- | --- | --- |
| 0 | `0x3d0f00` | 标志位 |
| 16、24 | 均为 `0x123de270` | 退出时清零和创建时写入 TID 的目标地址 |
| 40、48 | `0x121cf000`、`0x20ea60` | 起点加长度得到新线程初始 `SP_EL0 = 0x123dda60` |
| 56 | `0x123de8e0` | 新 TLS 指针 |

### 比较两个内核现场

| 观察项 | 主线程刚进 EL1 | 新线程即将离开 EL1 |
| --- | --- | --- |
| 调度器 `ThreadId` | 2 | 3 |
| `TTBR0_EL1` | `0x5a3f8000` | `0x5a3f8000` |
| `ELR_EL1` | `0x120fb668` | `0x120fb668` |
| `SP_EL0` | `0x1fffe9e0` | `0x123dda60` |
| `TPIDR_EL0` | `0x12001460` | `0x123de8e0` |
| 内核当前 `sp` | `0x4a406820` | `0x4a44c600` |

`TPIDR_EL1` 指向内核的 [CpuLocal](../../src/kernel_lowlevel/cpu_local.rs#L13 "struct:CpuLocal")，本构建的 `current_thread` 在偏移 8 处。新线程的调度器编号是 3，`*(int *)$tidptr` 读到的 Linux TID 是 2。GDB 提示里的 `Thread 1` 又是另一层编号，表示 QEMU 暴露给调试器的虚拟 CPU。

两条 `p ... && ...` 本次都返回 1。执行 `si` 后，`cpsr` 低四位从 5（EL1h）变成 0（EL0t），`pc = 0x120fb668`，`sp = 0x123dda60`，`x0 = 0`。这里是用户库中的分支。

<!-- trace -->
```asm
0x120fb668:  cmp  x0, #0x0
0x120fb66c:  b.eq 0x120fb680
0x120fb670:  b.lt 0x120fb678
0x120fb674:  ret
```

新线程会走 `b.eq`。两个线程可以从同一条比较指令开始，随后走向不同的代码。更换用户库后，如果 `435` 一直没有命中，先核对实际调用号。旧式 `clone` 的参数直接放在寄存器里，不能套用上面的参数块布局。

<a id="stack"></a>

## 7. 实验 B　从主线程的 x3 追到两个工作线程的 x0

重新启动。第一个断点放在 `bl pthread_create@plt` 执行前。按 AArch64 调用约定，第三个参数 `x2` 是入口函数，第四个参数 `x3` 是 `&arg`。把这两个值保存下来，随后直接在入口函数下断点。最后一次停在 [exit_group，系统调用号 94](../../src/syscall/syscall.rs#L388 "const:ARM64_SYS_EXIT_GROUP")，此时还可以读取程序的全局变量。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *0x10000f60
continue
x/i $pc
info registers sp x2 x3 TTBR0_EL1
set $argptr = $x3
set $entry8 = $x2
p $argptr == (unsigned long)$sp
tbreak *$entry8
continue
p $argptr == $x0
set $worker_sp = (unsigned long)$sp
set $worker_tls = $TPIDR_EL0
set $worker_root = $TTBR0_EL1
info registers x0 sp TPIDR_EL0 TTBR0_EL1
p/d *(unsigned long *)$x0
tbreak *$entry8
continue
info registers x0 sp TPIDR_EL0 TTBR0_EL1
p/d *(unsigned long *)$x0
p $argptr == $x0 && $worker_root == $TTBR0_EL1
p $worker_sp != (unsigned long)$sp && $worker_tls != $TPIDR_EL0
tbreak *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 94
continue
info registers SP_EL0 TPIDR_EL0 TTBR0_EL1
p/d *(unsigned long *)0x10020028
detach
quit
```

按顺序检查三个结果。

1. 调用点 `x2 = 0x100014c0`，与 `worker` 的运行地址一致。`x3 == sp` 成立，说明这个构建恰好将 `arg` 放在当时的栈顶。换个编译选项，局部变量也可能位于 `sp` 加某个偏移的位置。
2. 两次进入 `worker` 时，`x0` 都等于保存的 `&arg`，解引用都得到 3。栈指针和 TLS 各不相同，见开头的表。实验 A 刚回到用户库时的 `sp` 与这里进入 `worker` 时也有差别，其间已经发生了函数调用。
3. 主线程进入 `exit_group` 时，`0x10020028` 处的 `counter` 为 6，与串口一致。下面是一次运行的节选。

```text
counter=6 wait=2 wake=4
  exit code: 0 (success)
```

另一次得到 `counter=6 wait=4 wake=5`。调度顺序、锁竞争次数和具体地址可能变化。复现时重点比较指针之间的关系、`eret` 前后的执行状态和最终计数。

## 8. 用三个问题自测

1. **两个线程都运行 `worker`，循环变量 `i` 会互相覆盖吗？** 每次函数调用都有自己的局部变量，可能在寄存器里，也可能在各自的栈帧里。这里共享的是指针指向的 `arg` 和全局 `counter`。
2. **看见汇编写了 `TTBR0_EL1`，就能判断换了进程吗？** 不能。实验 A 恢复了另一个线程的现场，写回的仍是同一个页表根。
3. **主线程把 `arg` 的地址传给工作线程后，能立刻离开定义它的函数吗？** 如果工作线程之后还会读它，就必须保证对象继续有效。这里由 `pthread_join` 保证，也可以设计由工作线程持有并负责释放的独立参数对象。

**[下一课　系统调用](09-system-calls.md)**　`clone3` 的参数块位于用户内存。若程序传入一个跨页的指针，第一页可读，第二页没有映射，内核怎样安全地读取参数并把错误返回给用户？
