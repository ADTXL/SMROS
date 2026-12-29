---
title: 调度器怎样选出下一个线程
chapter: "03"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: 0a8705d
verified_platform: QEMU 8.2.2 / virt / Cortex-A710 / 4 vCPU / 2 GiB
status: verified
---

# 第 03 课　调度器怎样选出下一个线程

[学习首页](README.md) · [上一课　线程的诞生与上下文切换](02-thread-context.md) · [动手复现](#lab)

**SMROS 默认的 Round Robin（RR）先确定本核就绪线程的最高优先级，再从轮询起点开始，选择该优先级中第一个符合条件的线程。** 当前线程在这一轮选择时会被排除。进入调度器的时机、候选线程的资格和同优先级的扫描顺序，都会影响结果。

上一课追到了 `context_switch(A, B)`。这一课往前走一步，看看第二个参数 B 是怎么选出来的。

## 1. 先猜一下，谁能比谁先跑？

从新启动的 4 核 SMROS Shell 执行两条命令。

```text
sched
sched sample 5
```

第一条显示策略为 `round-robin`，默认时间片为 `100 ms`。第二条创建 5 个采样线程。我们用 GDB 只跟踪 CPU0，再用一台新启动的虚拟机做对照。两次仅改变 Shell 的优先级。

| 组别 | CPU0 上三个线程的优先级 | 观察到的前四次切换 |
| --- | --- | --- |
| A，默认值 | Shell T1 = 16，T2 = 17，T6 = 18 | T1 → T6 → T2 → T6 → T2 |
| B，先执行 `sched priority 1 17` | Shell T1 = 17，T2 = 17，T6 = 18 | T1 → T6 → T1 → T6 → T1 |

两轮都跑完并输出 `sched sample workers=5 result=PASS`。这张表留下三个问题。

1. T2 先创建，为什么 T6 先运行？
2. T6 优先级最高，为什么它会把 CPU 交给优先级更低的线程？
3. B 组中 T1 和 T2 的优先级相同，为什么前几次都轮到 T1？

## 2. 先把 CPU、槽位和线程 ID 对上

[Shell 命令入口](../../src/user_level/services/user_shell.rs#L14194 "fn:run_sched_sample_command")调用 [start_sample_workers](../../src/kernel_objects/scheduler.rs#L1514 "fn:start_sample_workers")。内核给每个采样线程分配 CPU 和权重。下面是从创建循环中摘出的三行。

<!-- excerpt: src/kernel_objects/scheduler.rs -->
```rust
let cpu = slot % online_cpus;
let weight = 1 + ((slot / online_cpus) as u32 % 4);
let priority = sample_priority_from_weight(weight);
```

`slot` 从 0 开始，除法取整数商。[默认线程优先级](../../src/kernel_objects/scheduler.rs#L54 "const:DEFAULT_THREAD_PRIORITY")是 16。[采样线程的优先级](../../src/kernel_objects/scheduler.rs#L580 "fn:sample_priority_from_weight")在本例中为 16 加权重。数值越大，优先级越高。

本次 Shell 占用 T1，[创建函数](../../src/kernel_objects/scheduler.rs#L998 "fn:create_thread_with_state_locked")从低到高寻找空闲 TCB，五个采样线程依次占用 T2 到 T6。

| 来源 | 线程 ID | 绑定 CPU | 采样权重 | A 组优先级 |
| --- | --- | --- | --- | --- |
| Shell | T1 | **CPU0** | — | 16 |
| worker 0 | T2 | **CPU0** | 1 | 17 |
| worker 1 | T3 | CPU1 | 1 | 17 |
| worker 2 | T4 | CPU2 | 1 | 17 |
| worker 3 | T5 | CPU3 | 1 | 17 |
| worker 4 | T6 | **CPU0** | 2 | 18 |

因此 CPU0 只需要考虑 T1、T2 和 T6。T3 到 T5 即使处于 Ready 状态，也各有绑定的 CPU。`worker 4` 是第 5 个采样任务，不能从它的编号直接推断线程 ID 或 CPU 编号。

还有一个细节。RR 的选择函数没有用权重计算运行配额。这里权重能影响先后顺序，是因为采样程序还用它设置了优先级。给普通线程设置相同的权重并不自动建立这样的对应关系。

## 3. 调度器分两步做决定

### 第一步　现在要不要重新选线程？

**主动调度。** Shell 在 [wait_for_progress](../../src/kernel_objects/scheduler.rs#L2769 "fn:wait_for_progress") 中等待采样完成，worker 在 [poll_runnable](../../src/kernel_objects/scheduler.rs#L2750 "fn:poll_runnable") 中检查本核的其他工作。两条路径都会用到 [yield_should_wfi](../../src/kernel_objects/scheduler.rs#L2724 "fn:yield_should_wfi")。本核有其他就绪工作时，这段代码会把当前时间片置零，设置扫描起点，然后让调用者进入 `schedule()`。

<!-- source: src/kernel_objects/scheduler.rs -->
```rust
s.next_thread = current.0.saturating_add(1);
false
```

这里返回 `false` 的含义是“不必进入 WFI 等待”。即使其他线程的优先级较低，当前线程也可以主动让出 CPU。

**中断触发的调度。** [check_preemption](../../src/main.rs#L936 "fn:check_preemption")在允许调度的条件下检查重调度请求和 [should_preempt](../../src/kernel_objects/scheduler.rs#L2447 "fn:should_preempt")。对默认 RR 路径，有更高优先级的就绪工作时，后者会请求抢占。如果当前线程时间片已耗尽，但它的优先级仍严格高于最高就绪优先级，后者会返回 `false`。另有独立的 `need_resched` 请求可以触发调度。

所以，`sched` 显示的 100 ms 只是默认时间片配置。线程可以提前让出 CPU，也可能在时间片耗尽时继续运行。断点会干扰时序，本课只比较选择顺序。

### 第二步　进入调度器后，谁能接手？

本地 CPU 的正常路径如下。上一课从最后一步开始。

```text
schedule_on_cpu(cpu_id)
  ├─ 获取全局调度锁
  ├─ schedule_next_for_cpu(cpu_id)
  │    └─ schedule_next_filtered(Some(cpu_id))
  │         ├─ rebuild_ready_index()
  │         └─ pick_round_robin()
  │              ├─ highest_ready_priority()
  │              └─ visit_ready_threads() → candidate_can_run()
  ├─ 确定 next_id，更新状态和本核 current，退出锁作用域
  └─ 需要切换且有旧现场时，调用 context_switch(current, next, ...)
```

关键顺序在 [schedule_on_cpu](../../src/kernel_objects/scheduler.rs#L2895 "fn:schedule_on_cpu")。**先选下一个线程，再把仍为 Running 的旧线程改回 Ready。** 因此 T6 自己让出 CPU 时，这轮比较的是另外两个线程 T1 和 T2。T6 要等到下一轮才可能重新成为候选。

## 4. Ready 位图能告诉我们什么？

[Scheduler](../../src/kernel_objects/scheduler.rs#L323 "struct:Scheduler")维护了几种彼此关联的数据。

| 数据 | 解决的问题 |
| --- | --- |
| `threads[i].state` | 线程当下是 Ready、Running、Blocked，还是已经终止？ |
| `ready_threads` | 哪些 TCB 槽位处于 Ready？每个 `u64` 保存 64 个槽位 |
| `schedule_info[i].priority` | 线程 i 的优先级是多少？ |
| `ready_priority_counts_by_cpu[cpu][p]` | 按 CPU 亲和性统计，优先级 p 有多少 Ready 线程可分配到这颗 CPU？ |
| `next_thread` | 下一次轮询从哪个槽位开始？ |
| `thread_scan_limit` | 本次扫描的上界在哪里？不包含该位置 |

[重新构建索引](../../src/kernel_objects/scheduler.rs#L1978 "fn:rebuild_ready_index")时，内核清空位图和计数，从 TCB 状态重新生成。源码注释说明，部分中断和系统调用路径会直接改变线程状态。重新扫描能避免过期索引长期隐藏某个可运行线程，代价是每次选择前都要扫描已使用的槽位范围。

[设置就绪位](../../src/kernel_objects/scheduler.rs#L2000 "fn:set_ready_bit")时，槽位 i 对应第 `i / 64` 个字里的第 `i % 64` 位。举一个只保留 CPU0 相关线程的简化例子。T1 正在运行，T2、T6 就绪。

```text
槽位       7  6  5  4  3  2  1  0
Ready      0  1  0  0  0  1  0  0     = 0x44
              ↑           ↑
              T6          T2
```

实际位图是全局的，其他 CPU 上的 Ready 线程也可能占位。这里的 `0x44` 是手算示意值。每核优先级计数对绑定线程只更新对应 CPU，对未绑定线程则更新所有 CPU。

位图和计数只能缩小范围。[candidate_can_run](../../src/kernel_objects/scheduler.rs#L2083 "fn:candidate_can_run")还要核查[槽位和状态](../../src/kernel_objects/object_logic_shared.rs#L204 "line:macro_rules! smros_ko_scheduler_can_run_body {")、`on_cpu` 和[亲和性](../../src/kernel_objects/scheduler_logic_shared.rs#L29 "line:macro_rules! smros_sched_pick_allowed_body {")。普通候选必须同时满足以下条件。

- 槽位非 0，状态为 Ready，且不等于本核当前线程。
- `on_cpu == 0`，上一课讲过的寄存器保存已经完成。
- CPU 亲和性允许在目标 CPU 上运行。

这也解释了为什么不能把“优先级计数大于 0”直接当成“已经找到线程”。[highest_ready_priority](../../src/kernel_objects/scheduler.rs#L2099 "fn:highest_ready_priority")从 255 向 0 查找。当前线程不在就绪位图时，它可以直接返回首个计数非零的级别。RR 仍要验证实际候选。若该级别最终无人通过，当前实现会走 [IDLE 回退](../../src/kernel_objects/scheduler.rs#L1956 "fn:schedule_next_filtered")，这一次不会自动再逐级向下搜索。这里说明的是源码分支，本次实验未观察到该回退。

## 5. 手算最关键的一次选择

打开 [pick_round_robin](../../src/kernel_objects/scheduler.rs#L2143 "fn:pick_round_robin")。下面保留了完整函数。

<!-- source: src/kernel_objects/scheduler.rs -->
```rust
fn pick_round_robin(&mut self, cpu_id: Option<usize>) -> Option<usize> {
    let start = self.next_thread;
    let current = self.current().0;
    let scan_limit = self.thread_scan_limit();
    let mut selected = None;
    let best_priority = self.highest_ready_priority(cpu_id)?;
    self.visit_ready_threads(start, scan_limit, |idx| {
        if self.schedule_info[idx].priority == best_priority
            && self.candidate_can_run(idx, current, cpu_id)
        {
            selected = Some(idx);
            return true;
        }
        false
    });
    let selected = selected?;
    self.next_thread = (selected + 1) % scan_limit;
    Some(selected)
}
```

这里两个 `?` 都表示遇到 `None` 就提前返回。闭包找到第一个合格线程时返回 `true`，让遍历停止。注意它有两层顺序，先看 `best_priority`，再看扫描顺序。

[visit_ready_threads](../../src/kernel_objects/scheduler.rs#L2044 "fn:visit_ready_threads")只遍历槽位 `1..limit`，扫描到末尾就绕回 1。当 `start >= limit` 或 `start <= 1` 时，它也从 1 开始。

### 第一轮　T1 让位，T6 先运行

T2 和 T6 的优先级分别是 17 和 18。最高就绪优先级为 18。即使先遇到 T2，也会跳过它。T6 被选中，两个实验组的第一步相同。

### 第二轮　T6 主动让位，答案出现分歧

T6 在 `poll_runnable` 中进入调度。这两次测到 `start=7`、`limit=7`。起点等于上界，所以实际从槽位 1 开始。

| 扫描步骤 | A 组，Shell 为 16 | B 组，Shell 为 17 |
| --- | --- | --- |
| 最高就绪优先级 | 17 | 17 |
| 首先检查 T1 | 16 低于 17，跳过 | 17 匹配，选中并停止 |
| 接着检查 T2 | 17 匹配，选中并停止 | 本轮已结束 |
| 第二次切换 | **T6 → T2** | **T6 → T1** |

两组只有 Shell 优先级相差 1，T2 却从第二次切换的目标变成需要继续等待的线程。

### 第三轮及以后　同优先级是否一定平分机会？

B 组中 T1 开始运行后，T6 已经重新就绪，优先级 18 高于 T2 的 17。CPU0 再次选中 T6。等 T6 再次主动让位，扫描又可能从 1 开始。这样 T1 就可能多次先于 T2 得到机会。

这里的 `next_thread` 是[全局调度器](../../src/kernel_objects/scheduler.rs#L407 "fn:scheduler")中的单个字段。选中后更新它，主动让位也可能重设它，其他 CPU 的选择还可能改变它。每个优先级没有独立的轮询位置。**这段有限样本说明同级线程可能连续错过机会，不能据此断言某个线程会永久饥饿。**

## 6. 看实测记录，区分选择结果和触发原因

以下为两次独立启动的记录。镜像为 `0a8705d`，核对源码到 `c854693`，本课关联源码在这两版间一致。环境为 QEMU 8.2.2、Cortex-A710、4 vCPU、2 GiB 内存和快照磁盘。编号只统计 CPU0 在断点启用后进入 `context_switch` 的次数。

| 观测点 | A 组 | B 组 |
| --- | --- | --- |
| 第 1 次 | T1 → T6 | T1 → T6 |
| 第 2 次 | T6 → T2 | T6 → T1 |
| 第 3 次 | T2 → T6 | T1 → T6 |
| 第 4 至 10 次 | T6 与 T2 交替 | T6 与 T1 交替 |
| 第 66 次，T6 状态已为 4 | T6 → T2 | T6 → T1 |
| 第 67 次 | T2 → T1，Shell 首次恢复 | T1 → T2，T2 首次获得 CPU0 |

第 11 至 65 次省略了逐次打印，断点持续统计并检查目标 ID。T6 退出后，[工作函数](../../src/kernel_objects/scheduler.rs#L526 "fn:sched_sample_worker")不再参与选择，原先等待的线程终于获得 CPU。第 67 次是这两次运行的观察值。工作量、IRQ 时机、其他 CPU 活动和调试开销都可能改变顺序。

对照第 2 次选择时的 GDB 输出，可以核实上一节的手算。

```text
A   RR start=7 limit=7 best=17 T1=16 T2=17 T6=18
    CPU0 #2 T6 -> T2   old_state=1 new_state=2

B   RR start=7 limit=7 best=17 T1=17 T2=17 T6=18
    CPU0 #2 T6 -> T1   old_state=1 new_state=2
```

[ThreadState](../../src/kernel_lowlevel/ARM64/thread.rs#L33 "enum:ThreadState") 的 `1`、`2`、`4` 分别表示 Ready、Running、Terminated。断点设在汇编入口，调度器已经更新了状态。`old_state=1` 是旧线程此时已被重新标记为 Ready，不能倒推出它在候选选择阶段就已经 Ready。

还要看调用栈。两组第 2 次切换都从 `poll_runnable` 进入。第 3 次在这两份记录中都出现 [irq_handler_sp](../../src/kernel_lowlevel/ARM64/boot.rs#L282 "asm:irq_handler_sp")，另一次重复实验也看到过 `poll_runnable`。同样的切换方向可能对应不同的触发路径。仅凭 IRQ 栈帧还不能断定中断源或认定时间片已耗尽。

<a id="lab"></a>

## 7. 动手复现

### 准备两组相互独立的实验

用[学习首页](README.md)里的镜像、实验盘和 Bash 函数。每组从一次全新的 QEMU 启动开始，先跑 A，再跑 B。`sched sample` 会清理上一轮同名工作线程并重置调度跟踪。B 组还会临时改变 Shell 优先级，退出实验虚拟机即可丢弃该状态。

终端 A 启动虚拟机。

```bash
run_smros_lesson -S -gdb tcp:127.0.0.1:1234
```

终端 B 在仓库根目录启动 GDB。

```bash
gdb-multiarch -nx target/aarch64-unknown-none/release/smros
```

### 设置 CPU0 断点

下面在终端 B 执行。先用 `info threads` 确认 QEMU 的 CPU#0 对应 GDB 的哪个编号。本次是 1。若输出不同，替换后面所有 `thread 1`。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
info threads
tbreak *context_switch_start thread 1
continue
x/gx $x0
```

`x/gx $x0` 从 TCB 起始处读取第一个线程 ID。本次是 1，与启动日志中的 Shell ID 一致。GDB 的 `thread 1` 代表虚拟 CPU，SMROS 的 T1 代表软件线程，两者独立编号。实验按新启动时 Shell 为 T1、工作线程为 T2 到 T6 的布局编写。如果布局不同，先核实 ID，再相应调整命令。

下面的 `$late` 指定本次要等到哪个线程被选中。**A 组填 1，B 组把第一行改为 `set $late = 2`。**

```gdb
set $late = 1
set $n = 0
```

只跟踪线程切换时，直接执行下一段。如需记录 RR 内部扫描起点，在这里先插入[可选断点](#rr-inspect)。

```gdb
break *context_switch thread 1
commands
  silent
  set $old_id = *(unsigned long *)$x0
  set $new_id = *(unsigned long *)$x1
  if $n < 10 || $new_id == $late || *(unsigned char *)($x0+8) == 4
    printf "CPU0 #%u T%lu -> T%lu   old_state=%u new_state=%u\n", $n+1, $old_id, $new_id, *(unsigned char *)($x0+8), *(unsigned char *)($x1+8)
  end
  if $n < 3
    bt 4
  end
  set $n = $n + 1
  if $new_id != $late && $n < 150
    continue
  end
end
continue
```

最后一个 `continue` 会放行虚拟机。终端 B 现在等待断点，请切回终端 A。脚本用第二课的 [context_switch 参数](../../src/kernel_lowlevel/ARM64/context_switch.S#L34 "asm:context_switch")读取两个 [TCB](../../src/kernel_lowlevel/ARM64/thread.rs#L203 "struct:ThreadControlBlock")。本版 ID 位于开头，状态字节在偏移 8。脚本打印前 10 次切换、旧线程终止和命中目标的切换，前三次还打印调用栈。

### 在终端 A 输入命令

A 组保留默认设置。

```text
sched
sched sample 5
```

B 组使用新启动的虚拟机，并按上文把 `$late` 改成 2。确认 Shell 为 T1 后再输入以下命令。

```text
sched
sched priority 1 17
sched sample 5
```

两组都要确认 `sched` 显示 `round-robin`。B 组还应看到 `scheduler thread T1 priority set to 17`。采样开始后，终端 B 在首次命中目标或累计 150 次切换时停下。记录输出，随后在终端 B 执行以下命令。

```gdb
detach
quit
```

等终端 A 出现 `sched sample workers=5 result=PASS`，再按 **Ctrl+A**、松开、按 **X** 退出。若采样已经结束但 GDB 没停，可在终端 B 按 **Ctrl+C**，检查 CPU 编号、目标 ID 与当前计数 `p $n`，再解除调试。多核串口输出可能互相穿插，判断 CPU0 先后顺序以断点为准。

<a id="rr-inspect"></a>

### 可选实验　直接读 RR 扫描参数

这一段只用于与实测二进制布局一致的镜像。普通实验用符号名就能看到切换方向。下面的内部断点依赖 Rust 编译器生成的代码，版本号相同也可能因构建参数不同而改变。

在宿主机先查符号和反汇编。

```bash
nm target/aarch64-unknown-none/release/smros | grep 'visit_ready_threads.*pick_round_robin'
gdb-multiarch -nx -batch target/aarch64-unknown-none/release/smros \
    -ex 'x/48i 0x402021e4' -ex 'x/16i 0x402baa60'
```

本次 RR 的 `visit_ready_threads` 实例入口为 `0x402021e4`。调用点 `0x402baa98` 前，`x1`、`x2` 分别接收起点和上界，`x3` 指向闭包捕获的数据。入口后 `ldp x20, x24, [x3]` 与 `ldrb w9, [x24]` 对应读取目标优先级。线程优先级字节位于调度器基址加 `0x1e1324 + 40 × ID`，可从 `mov`、`movk`、`madd` 和 `ldrb` 核对。若布局不同，请跳过这一段。

把下列代码插入到上文 `set $n = 0` 之后、`break *context_switch` 之前。

```gdb
break *0x402021e4 thread 1
commands
  silent
  if $n < 3
    set $prio = (unsigned char *)($x0+0x1e1324)
    set $best = *(unsigned char *)*(unsigned long *)($x3+8)
    printf "RR start=%lu limit=%lu best=%u T1=%u T2=%u T6=%u\n", $x1, $x2, $best, $prio[40], $prio[80], $prio[240]
  end
  continue
end
```

这两次运行的首轮起点是 5，其他轮次复测也看到了 2。第 2 轮两组都测到 7。复现时，先按实测起点和当时的优先级手算下一线程，再与 `context_switch` 的 `x1` 比较。

## 8. 如果换成另一种调度策略呢？

[策略分发](../../src/kernel_objects/scheduler.rs#L1956 "fn:schedule_next_filtered")支持四种策略。四个选择函数都会取得最高就绪优先级，它们在同级候选之间使用不同的排序规则。

| 策略 | 同级候选之间如何选择 |
| --- | --- |
| [Round Robin](../../src/kernel_objects/scheduler.rs#L2143 "fn:pick_round_robin") | 按环形扫描顺序取首个合格线程 |
| [EDF](../../src/kernel_objects/scheduler.rs#L2163 "fn:pick_edf") | 取 `deadline_tick` 最小者 |
| [Credit](../../src/kernel_objects/scheduler.rs#L2192 "fn:pick_credit") | 比较剩余 credit。该级没有合格正余额时先补充额度 |
| [Fair](../../src/kernel_objects/scheduler.rs#L2225 "fn:pick_fair") | 用[交叉乘法](../../src/kernel_objects/scheduler_logic_shared.rs#L71 "line:macro_rules! smros_sched_fair_better_body {")比较 `total_ticks / weight`，较小者优先 |

本课只实测默认 RR。另三项来自源码阅读。若希望比较不同策略，需要让多个候选同时满足同一最高优先级，才能观察第二层规则。

## 9. 用三个问题自测

1. **T6 仍在运行，时间片刚好归零，只有优先级 17 的线程就绪。`should_preempt()` 会怎么判断？** 当前优先级 18 更高，这个判断返回 `false`。其他重调度请求和主动让位仍可能让内核进入选择路径。
2. **B 组的 T6 让出 CPU，如果扫描从 2 开始，且 T1 和 T2 都有资格运行，谁先被选中？** T2。两者同级，从槽位 2 开始就先遇到 T2。
3. **一次 `sched sample` 返回 PASS，能证明所有同级线程公平分配了 CPU 吗？** 它只说明创建出的工作线程在检测期限内完成。评价公平性还需要运行时间、等待时间和更长的观测窗口。

**[下一课　从定时器中断到线程抢占](04-irq-preemption.md)**　这次在 `bt 4` 里看到了 `irq_handler_sp`。CPU 如何从普通代码进入这个入口？中断控制器给出的中断号、时间片计数和 `need_resched` 又在哪一步汇合？我们将从异常向量表开始追踪。
