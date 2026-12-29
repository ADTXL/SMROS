---
title: 同步与 IPC
chapter: "10"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: c854693
verified_platform: QEMU 8.2.2 / virt GICv4 / Cortex-A710 / 4 vCPU / 2 GiB / c854693-dirty（Futex 和管道通过，Channel 读写已观测，ZXSMOKE 在 step=20 失败）
status: verified
---

# 第 10 课　同步与 IPC

[学习首页](README.md) · [上一课　系统调用](09-system-calls.md) · [错过唤醒怎么办](#race) · [管道与 Channel](#ipc) · [动手复现](#lab)

**线程睡醒后，为什么还要再抢一次锁？** 因为唤醒只让它有机会继续执行。轮到它运行时，锁可能已经被别人拿走了。谁能进入临界区，最终取决于谁成功地把锁从空闲改成占用。

从上两课的计数器开始。两个工作线程各加 3 次，一次实测输出如下。

```text
counter=6 wait=2 wake=4
```

一共加锁 6 次，等待 2 次，唤醒调用却有 4 次。多出来的两次调用唤醒了谁？[实验 A](#trace) 会把每次请求的返回值打印出来。

## 1. 为什么需要锁？

[worker](../../src/user_level/apps/pthread_mutex_futex.c#L258 "line:static void *worker(void *arg)") 在锁内执行 `counter++`。先把它想成读、加一、写回三个动作，看看两个线程的动作交错后会发生什么。

| 顺序 | 线程甲 | 线程乙 | 内存中的计数器 |
| --- | --- | --- | --- |
| 1 | 读到 4 | | 4 |
| 2 | | 读到 4 | 4 |
| 3 | 写回 5 | | 5 |
| 4 | | 写回 5 | 5 |

这是帮助理解丢失更新的示意。直接去掉这个 C 程序的锁会造成数据竞争，行为未定义，不能预测为固定结果。我们把需要互斥执行的这段代码叫**临界区**。即使两个线程都在 CPU0 上，只要线程在读写之间被切换，就需要考虑交错。

这里 `pthread_create` 负责创建线程，示例自己用一个 32 位原子变量 [mutex_word](../../src/user_level/apps/pthread_mutex_futex.c#L127 "line:static atomic_uint mutex_word;") 和 Linux 兼容的 Futex 系统调用实现演示锁。以下 0、1、2 的含义由这把锁约定。

| 锁字 | 含义 | 释放时怎么做 |
| --- | --- | --- |
| 0 | 空闲 | 可以尝试取得锁 |
| 1 | 已占用，未标记竞争 | 清零 |
| 2 | 已占用，可能有人在等 | 清零，再请求唤醒至多一个等待者 |

### 没有竞争时，为什么不用进内核？

[mutex_lock](../../src/user_level/apps/pthread_mutex_futex.c#L172 "line:static void mutex_lock(void)") 先尝试原子比较交换（CAS）。只有旧值是 0，才能把它改成 1。检查和修改合成一次原子操作，两个线程无法同时凭同一个 0 取得锁。

[mutex_unlock](../../src/user_level/apps/pthread_mutex_futex.c#L210 "line:static void mutex_unlock(void)") 用原子交换把锁清零，并取回旧值。旧值为 1 就结束。获取使用 `acquire`，释放使用 `release`，使前一个持有者在释放前对共享数据的修改对随后成功获取这把锁的线程可见。

### 发生竞争后，为什么还要把锁写成 2？

如果持锁者还要运行很久，另一个线程就算一直循环尝试，也只能消耗 CPU 时间。示例的 [hold_lock_briefly](../../src/user_level/apps/pthread_mutex_futex.c#L222 "line:static void hold_lock_briefly(void)") 特意在锁内请求休眠 1 毫秒，增加发生竞争的机会。这时让等待者暂时阻塞，CPU 就可以去做别的事。

看加锁失败后的循环。`contended_lock_word()` 返回 2。

<!-- source: src/user_level/apps/pthread_mutex_futex.c -->
```c
for (;;) {
    unsigned stored = contended_lock_word();
    unsigned previous = atomic_exchange_explicit(&mutex_word, stored, memory_order_acquire);
    if (previous == 0) {
        return;
    }
    if (futex_wait(&mutex_word, stored) < 0 && errno != EAGAIN && errno != EINTR) {
        die("futex wait");
    }
}
```

- 交换前是 1 或 2，锁还在别人手里。留下 2，提醒持锁者释放时尝试唤醒，然后请求等待。
- 交换前是 0，这一次交换就取得了锁。新值仍是 2，下一次释放还会尝试唤醒。即使已经没人排队，锁字也可能是 2。

这正是 `wake` 次数可能大于 `wait` 次数的原因。示例的 [futex_wait](../../src/user_level/apps/pthread_mutex_futex.c#L158 "line:static long futex_wait(atomic_uint *word, unsigned expected)") 和 [futex_wake](../../src/user_level/apps/pthread_mutex_futex.c#L165 "line:static long futex_wake(atomic_uint *word, unsigned count)") 在发起系统调用**之前**就计数、打印。一次 `wait` 不保证睡过，一次 `wake` 也可能唤醒零人。

<a id="race"></a>

## 2. 线程还没睡下，唤醒已经来了怎么办？

先看一条会出问题的假想时序。甲持锁，乙发现锁忙，准备睡眠。

| 时刻 | 线程甲 | 线程乙 | 锁字 |
| --- | --- | --- | --- |
| 1 | 仍在临界区 | 原子交换，发现旧值为 1 | 2 |
| 2 | 释放锁，查队列，没人可唤醒 | 尚未进入内核 | 0 |
| 3 | 继续工作 | 现在才调用 `WAIT(addr, 2)` | 0 |

如果乙无条件睡下，而此后再也没人来解锁，它就可能一直等下去。这叫**丢失唤醒**。`WAIT` 的第二个信息很重要，乙说的是“只有这个地址的值仍然等于 2，我才需要等”。

### 2.1 进入内核后重新比较

沿[系统调用号 98](../../src/syscall/syscall.rs#L392 "const:ARM64_SYS_FUTEX") 进入 [linux_futex::sys_futex](../../src/syscall/linux_futex.rs#L37 "fn:sys_futex")。内核[解码操作](../../src/syscall/linux_futex_logic_shared.rs#L53 "fn:decode_futex_op")、检查 4 字节对齐和用户可读性。本例使用 `PRIVATE`，该实现用 `uaddr` 作为队列匹配键。

| 用户请求 | `x0` | `x1` | `x2` |
| --- | --- | --- | --- |
| `FUTEX_WAIT_PRIVATE` | 锁字地址 | 128，即 0 加私有标志 | 期望值 2 |
| `FUTEX_WAKE_PRIVATE` | 同一地址 | 129，即 1 加私有标志 | 最多唤醒 1 人 |

[wait](../../src/syscall/linux_futex.rs#L105 "fn:wait") 从用户内存重新读取锁字。上一张表的时刻 3，实际值是 0，期望值是 2，下面的判断直接返回 `EAGAIN`。乙回到用户态循环，重新尝试原子交换。

<!-- source: src/syscall/linux_futex.rs -->
```rust
let observed = u32::from_ne_bytes(observed_bytes);
if !futex_wait_value_matches(observed, expected) {
    crate::kernel_lowlevel::cpu::restore_interrupts(interrupt_state);
    return Err(SysError::EAGAIN);
}
```

### 2.2 如果值仍然相等，睡在哪里？

按顺序跟踪乙。内核要记录三个不同的问题，分别是“在等哪个地址”“为什么阻塞”“调度器还能不能选中它”。

1. **Futex 队列。** [FutexWaiter](../../src/syscall/linux_futex_logic_shared.rs#L249 "struct:FutexWaiter") 保存匹配键、位掩码、Linux TID、调度器线程号和等待结果等字段。初始结果是 `Waiting`。内核通过 [with_queue](../../src/syscall/linux_futex.rs#L28 "fn:with_queue") 加锁入队。
2. **Linux 任务状态。** [block_current](../../src/syscall/linux_task.rs#L845 "fn:block_current") 先把当前任务登记为 `Blocked`，原因是 `Futex`。
3. **调度器状态。** [block_thread](../../src/kernel_objects/scheduler.rs#L1116 "fn:block_thread") 在正常阻塞分支将线程设为 `Blocked`，清除就绪位。随后 [schedule](../../src/kernel_objects/scheduler.rs#L2598 "fn:schedule") 让其他线程运行。乙的内核调用现场保留在自己的内核栈上。

再看甲。甲在用户态先清零，然后进入 [wake](../../src/syscall/linux_futex.rs#L297 "fn:wake")。[队列选择逻辑](../../src/syscall/linux_futex_logic_shared.rs#L319 "fn:wake") 找到最早的匹配等待者，把结果改成 `Woken`。接着 [wake_blocked_outcome](../../src/syscall/linux_task.rs#L897 "fn:wake_blocked_outcome") 核对任务身份和阻塞原因，再通知调度器。

乙重新获得 CPU 时，从 `schedule()` 后面继续。它[取走等待结果](../../src/syscall/linux_futex_logic_shared.rs#L465 "fn:take_outcome")，看到 `Woken` 就让 `WAIT` 返回 0。回到第 1 节的循环，还要再执行一次原子交换。

### 2.3 重新比较一次，能解决所有竞态吗？

不能。要看唤醒发生在什么时刻。

| 唤醒到达时 | 这份实现怎样处理 |
| --- | --- |
| 乙尚未重新比较，锁已空闲 | 发现值不符，返回 `EAGAIN` |
| 乙已登记为因 Futex 阻塞，调度器还没完成阻塞 | [提交唤醒](../../src/syscall/linux_task_logic_shared.rs#L2839 "fn:commit_wake")成功后，[wake_or_post_token](../../src/kernel_objects/scheduler.rs#L1172 "fn:wake_or_post_token") 可以为仍在运行或就绪的线程记下 `wake_pending`。之后[阻塞逻辑](../../src/kernel_objects/scheduler_logic_shared.rs#L275 "fn:sched_block_core") 消费该标记，返回 `Raced` |
| 乙已经阻塞 | 正常情况下改为 `Ready`，等待调度 |

**还要检查从比较到登记阻塞之间的间隙。** 这次 QEMU 启动了四核，[默认放置策略](../../src/kernel_objects/scheduler.rs#L172 "fn:el0_place_cpu") 让新用户线程落在 CPU0，实验 A 也看到两个线程都在 CPU0。`wait` 在重新读值前[屏蔽本核中断](../../src/kernel_lowlevel/ARM64/cpu.rs#L4 "fn:mask_interrupts")，避免同核定时器在这段代码中抢占并切到解锁线程。

屏蔽本核中断无法阻止别的核执行。这里读取锁字发生在取得队列锁之前，入队后又释放了队列锁才调用 `block_current`。`wake_pending` 也要等 Linux 任务层接受这次唤醒才会设置。因此，本次同核实验不能证明跨核时比较、入队和登记阻塞之间的所有交错都安全。跨核行为还需单独验证。

<a id="ipc"></a>

## 3. 从等待一把锁到等待一条消息

IPC 是进程间通信。第七课的[父子进程共享页](07-mmu-virtual-memory.md#fork)是一种方式。双方直接访问同一块数据，还要约定谁何时读写。管道和 Channel 则把数据交给内核排队，接收方通过读取拿走数据。下面两个样例都在同一进程内演示这些机制，未测试跨进程传递端点。

| 机制 | 内核保存什么 | 如果接收方来晚了 |
| --- | --- | --- |
| 本例的 Futex | 匹配地址的等待记录和结果 | 没人等待时，`WAKE` 返回 0。后来者重新看用户内存中的值 |
| 管道 | 字节队列和读等待者 | 未被消费的字节仍可读，读取不需要对应某次写入的边界 |
| Channel | 每个端点各自的消息队列，每条消息可带字节和句柄 | 对端可以稍后按消息读取，队列非空时有可读信号 |

### 3.1 管道怎样叫醒读者？

看 [n6_pipe_smoke 的 reader](../../tests/guest/n6_pipe_smoke.c#L38 "line:static void *reader(void *arg) {")。工作线程先通过另一根管道通知主线程自己准备好了，然后从空管道读一个字节。主线程稍后写入字符 `w`。

- **读端。** [linux_fd_read_bytes](../../src/syscall/syscall.rs#L8574 "fn:linux_fd_read_bytes") 对阻塞式管道读到 `ErrShouldWait` 后，调用 [park_read_waiter](../../src/kernel_objects/compat.rs#L390 "fn:park_read_waiter")。登记时会再检查队列是否为空。若数据已经到达，就无需登记。线程恢复执行后回到循环，再读一次。
- **写端。** [linux_fd_write_bytes](../../src/syscall/syscall.rs#L8523 "fn:linux_fd_write_bytes") 先放入字节，再[取出等待读者](../../src/kernel_objects/compat.rs#L428 "fn:take_queued_waiter")，调用 `wake_or_post_token`。
- **关闭。** [eof_reader](../../tests/guest/n6_pipe_smoke.c#L48 "line:static void *eof_reader(void *arg) {") 等待另一根空管道。写端关闭后，读取返回 0，表示到达文件末尾。能让等待结束的事件还包括对端关闭。

这与抢锁时的循环相似。调度器能让线程继续执行，究竟读到了数据、遇到了关闭，还是得继续等，由读操作自己判断。

### 3.2 Channel 的两个端点怎样收发消息？

[sys_channel_create](../../src/kernel_objects/channel.rs#L517 "fn:sys_channel_create") 创建一对端点。对照 [write_owned](../../src/kernel_objects/channel.rs#L195 "fn:write_owned")，从端点 0 发出的消息进入端点 1 的队列，反向同理。

```text
端点 0 写入 → queue1 → 端点 1 读取
端点 0 读取 ← queue0 ← 端点 1 写入
```

[sys_channel_write](../../src/kernel_objects/channel.rs#L626 "fn:sys_channel_write") 取出要发送的字节和句柄。[get_signal_state](../../src/kernel_objects/channel.rs#L297 "fn:get_signal_state") 根据本端接收队列是否为空等条件计算信号。[sys_channel_read](../../src/kernel_objects/channel.rs#L556 "fn:sys_channel_read") 先看队首，再决定如何处理。

| 读时遇到的情况 | 本版 SMROS 的处理 |
| --- | --- |
| 队列为空 | 返回 `ErrShouldWait` |
| 接收区容量不够 | 返回 `ErrOutOfRange`，消息仍在队首 |
| 容量足够 | 取出整条消息，离开持锁区后向用户缓冲区复制 |
| 取出后复制失败 | 尝试用 [restore_message](../../src/kernel_objects/channel.rs#L410 "fn:restore_message") 放回队首。该操作也有失败条件，例如队列已满 |

**可读信号、等待接口和线程阻塞要分开看。** 当前 [sys_object_wait_one](../../src/syscall/syscall.rs#L16659 "fn:sys_object_wait_one") 查询信号和等待权限。在权限满足时，信号匹配或 `deadline != 0` 都可返回成功，未匹配且期限为 0 才返回超时。这个函数没有像管道那样登记等待者并切换线程。不能据此认为 Channel 已实现完整的阻塞等待语义。

<a id="lab"></a>

## 4. 实验准备

使用[学习首页](README.md)的四核快照环境和默认调度配置。先在宿主机仓库根目录检查文件、锁字地址和系统调用返回点。

```bash
elf=target/aarch64-unknown-none/release/smros
app=host_shared/pthread_mutex_futex.elf
sha256sum kernel8.img "$elf" "$app" host_shared/n6_{pipe,zx}_smoke.elf
nm "$app" | grep -E ' (mutex_word|counter)$'
gdb-multiarch -nx -batch "$elf" -ex 'x/i lower_sync_a64+188'
```

本次镜像串口标识为 `c854693-dirty`，源码基线见页首。两个 `n6_*.elf` 是生成文件，依赖清单登记对应的客体源码。若没有本地副本，可先在客体 `ls /shared` 确认镜像内有相应程序。

```text
a1d10dd50b5c8add873ee978b7e016a341793b3716e3115f8686dbf7976ef5cd  kernel8.img
a7577b661a71b95ac6479b99cfafdfb6f70167f860ad5f2d5b9b971052319160  target/aarch64-unknown-none/release/smros
24f8deda306206c95533dce79efd0fe8101782cdeb554fd708f0d998442dcc52  host_shared/pthread_mutex_futex.elf
9ac663e69244adcf02175341cf14dbc04e94721989fa3584aba8790135cc7d29  host_shared/n6_pipe_smoke.elf
12d0b901014c136f430354ace1ec529f85d38f0c75419e05260296db27bffa6c  host_shared/n6_zx_smoke.elf
```

本次 `mutex_word`、`counter` 的偏移为 `0x20018`、`0x20028`，加上[主程序基址](../../src/syscall/linux_process_memory_logic_shared.rs#L4 "const:LINUX_MAIN_BASE") 得到两个断点脚本中使用的地址。确认 [lower_sync_a64](../../src/kernel_lowlevel/ARM64/boot.rs#L552 "asm:lower_sync_a64") 加 188 字节处为 `str x0, [sp]`。这里 `x0` 已经是返回值，栈上的旧 `x0` 仍是输入参数。换镜像后先重新定位。

每次调试都从新启动开始。终端 A 定义首页的 Bash 函数并启动 QEMU。

```bash
run_smros_lesson -S -gdb tcp:127.0.0.1:1234
```

终端 B 打开 GDB。

```bash
gdb-multiarch -nx target/aarch64-unknown-none/release/smros
```

在 B 执行对应小节的 GDB 命令。当 `continue` 使系统启动后，在 A 等到 `smros:/>`，输入该轮的 `run` 命令，再回到 B 继续。`detach` 后等 A 打印退出码，按 **Ctrl+A** 再按 **X** 结束本轮。

<a id="trace"></a>

## 5. 实验 A　谁在等，谁被唤醒？

下面两条 Shell 命令各跑一轮，使用同一段 GDB 脚本。第一轮单线程执行 6 次，第二轮两个线程各执行 3 次。

```text
run /shared/pthread_mutex_futex.elf uncontended 6
run /shared/pthread_mutex_futex.elf contended 2 3
```

脚本用 `commands ... end` 定义断点动作，块内的 `continue` 会在命中后自动执行。`th` 取自 [CpuLocal.current_thread](../../src/kernel_lowlevel/cpu_local.rs#L13 "struct:CpuLocal")，是调度器编号。只记录演示锁的地址，避免把线程库其他 Futex 请求混进来。最后在 `exit_group` 入口读取计数器。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
set $lock10 = 0x10020018
break *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 98 && $x0 == $lock10
commands
silent
printf "IN  cpu=%u th=%lu op=%lu val=%lu word=%u\n", *(unsigned int *)$TPIDR_EL1, *(unsigned long *)($TPIDR_EL1+8), $x1, $x2, *(unsigned int *)$lock10
continue
end
break *(lower_sync_a64+188) if *(unsigned long *)($sp+64) == 98 && *(unsigned long *)$sp == $lock10
commands
silent
printf "OUT cpu=%u th=%lu op=%lu ret=%ld word=%u\n", *(unsigned int *)$TPIDR_EL1, *(unsigned long *)($TPIDR_EL1+8), *(unsigned long *)($sp+8), (long)$x0, *(unsigned int *)$lock10
continue
end
tbreak *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 94
continue
p/d *(unsigned long *)0x10020028
detach
quit
```

第一轮没有匹配的 `IN` 或 `OUT`，串口打印 `counter=6 wait=0 wake=0`。第二轮的一段连续记录如下。

```text
IN  cpu=0 th=3 op=128 val=2 word=2
IN  cpu=0 th=4 op=129 val=1 word=0
OUT cpu=0 th=4 op=129 ret=1 word=0
OUT cpu=0 th=3 op=128 ret=0 word=0
IN  cpu=0 th=3 op=129 val=1 word=0
OUT cpu=0 th=3 op=129 ret=0 word=0
```

1. 线程 3 进入 `WAIT`，期望值和当时读到的锁字都是 2。
2. 线程 4 进入 `WAKE` 时锁已清零，返回 1，成功唤醒一个等待者。随后线程 3 的 `WAIT` 返回 0，表示等待成功。
3. 线程 3 后来解锁也发起 `WAKE`，返回 0，这次没人被唤醒。

开头那次运行中，这段顺序出现了两遍。4 次 `WAKE` 的返回值依次是 1、0、1、0，合计唤醒 2 次。线程编号和调用次数可能变化，复现时先按 `th` 和 `op` 配对，再看返回值。

## 6. 实验 B　让等待条件不成立

重新启动，仍运行 `run /shared/pthread_mutex_futex.elf contended 2 3`。在演示锁第一次请求等待时，只把寄存器 `x2` 中的期望值改成 3，不改锁字本身。这把锁只会写入 0、1、2。这个方法验证值不匹配的分支，没有人为制造真实的跨核竞争。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 98 && $x0 == 0x10020018 && $x1 == 128
continue
p/d *(unsigned int *)$x0
p/d $x2
set $x2 = 3
set $frame10 = (unsigned long)$sp - 0x310
tbreak *(lower_sync_a64+188) if (unsigned long)$sp == $frame10
continue
p/d *(unsigned long *)($frame10+16)
p/d (long)$x0
detach
quit
```

本次四个读数依次为 `2、2、3、-11`。锁字和原期望值都是 2，异常帧记录了改过的 3，内核返回 `-EAGAIN`。用户循环继续重试，最终 `counter=6`、退出码 0。串口仍会显示原期望值 2，因为用户程序打印时 GDB 还没改寄存器。如果整轮没有竞争，脚本不会命中第一个断点，可增加每线程循环次数再试。

## 7. 实验 C　管道读写与 Channel 消息重试

### 7.1 管道

先用首页的 `run_smros_lesson` 正常启动，无需 GDB。在 Shell 执行下面一行。

```text
run /shared/n6_pipe_smoke.elf
```

[测试主函数](../../tests/guest/n6_pipe_smoke.c#L77 "line:int main(void) {") 的 P1 先写后读，P2 检查收到 `w`，P3 检查关闭后的读返回 0，P4 中两对线程各往返 200 轮，双方都计数。实测输出节选如下。

```text
PIPESMOKE P2 ok
PIPESMOKE P3 ok
PIPESMOKE P4 rounds_ok=800 expect=800
PIPESMOKE ok
  exit code: 0 (success)
```

这些输出验证了读写结果。测试用 `sched_yield` 给读端机会先阻塞，单凭 `P2 ok` 不能确定读者在写入前已经切出了 CPU。

<a id="channel"></a>

### 7.2 Channel

按第 4 节重新启动并连接 GDB。客体运行以下命令。

```text
run /shared/n6_zx_smoke.elf
```

[run_round](../../tests/guest/n6_zx_smoke.c#L82 "line:static void run_round(int event_first) {") 先写入 16 字节，故意用地址 1 接收，再换成有效缓冲区重试。它使用 SMROS 的 Zircon 兼容接口，[分发器](../../src/syscall/syscall.rs#L19095 "fn:dispatch_zircon_syscall") 把读成功时的实际字节数返回给调用者。此样例的 `x8` 为 1023 时是写，1021 时是读，1006 时是关闭句柄。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 1023
continue
info registers x0 x2 x3 x5
x/16bx $x2
tbreak *lower_sync_a64 if $x8 == 1021
continue
info registers x0 x2 x3
tbreak *(lower_sync_a64+188)
continue
p/d (long)$x0
tbreak *lower_sync_a64 if $x8 == 1021
continue
info registers x0 x2 x3
set $buf10 = $x2
tbreak *(lower_sync_a64+188)
continue
p/x $x0
x/16bx $buf10
x/s $buf10
tbreak *(lower_sync_a64+188) if *(unsigned long *)($sp+64) == 1006 && (long)$x0 < 0
continue
p/x *(unsigned long *)$sp
p/d (long)$x0
detach
quit
```

最后一个断点专门观察本镜像后续失败的关闭操作。如果其他镜像已经修复，程序可能先打印 `ZXSMOKE ok`，此时可用 **Ctrl+C** 中断 GDB，跳过最后两条打印命令并执行 `detach`、`quit`。

| 观察点 | 本次结果 |
| --- | --- |
| 端点 0 写入 | 句柄 `0x40000801`，发送地址 `0x10020000`，16 字节，未附带句柄 |
| 端点 1 第一次读 | 句柄 `0x40000402`，目的地址 `0x1`，返回 `-10`（`ErrInvalidArgs`） |
| 同一端点重试 | 目的地址 `0x10020050`，返回 `0x10`，16 字节与发送端一致，字符串为 `n6-zx-smoke` |

两次读取之间没有再次发送。第一次读时，[参数初检](../../src/syscall/syscall_logic_shared.rs#L70 "line:macro_rules! smros_syscall_user_buffer_valid_body {") 允许非空指针 1 通过，向用户内存[写入消息](../../src/syscall/syscall.rs#L5940 "fn:zx_write_user_bytes")时失败。对照第 3 节的恢复路径，可以解释为什么第二次仍能读到原消息。

**历史实测限制。** 以下是修复前的镜像记录。[P0-01 的改动与复测方法](11-kernel-objects.md#identity-fix)单独记录。这份镜像的 Channel 读写和重试已观察到，完整的 `n6_zx_smoke` 在后续 `ZXSMOKE FAIL step=20` 处退出，退出码 1。无 GDB 时也复现。第 20 步是[关闭](../../src/syscall/syscall.rs#L16508 "fn:sys_handle_close")最初创建的 VMO 句柄，本次句柄为 `0x40000400`，返回 `-14`。按 [ZxError](../../src/kernel_objects/types.rs#L460 "enum:ZxError") 解释为 `ErrNotFound`。上一课 Linux 路径中的 `-14` 则表示 `EFAULT`。[第十一课的追踪记录](11-kernel-objects.md#failure)解释了为什么原句柄会失效。

## 8. 用三个问题自测

1. **`WAKE(addr, 1)` 返回 0，表示解锁失败吗？** 锁字已经在用户态清零。0 说明这次没有成功唤醒等待者。
2. **`WAIT` 成功返回就能执行 `counter++` 吗？** 还要回到循环成功取得锁。可运行、正在运行和持有锁是三件事。
3. **先发送、后接收，会错过消息吗？** 本例 Channel 成功入队的消息可以稍后读取。Futex 的 `WAKE` 在无人等待时不会为未来的等待者保存一条消息。

**[下一课　内核对象与权限](11-kernel-objects.md)**　Channel 还能附带句柄。接收方拿到的那个整数怎样找到内核对象？它能对对象做哪些操作？第十一课从 Handle 和权限开始，继续认识 VMO、VMAR 和 Capability。
