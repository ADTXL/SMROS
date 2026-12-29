# 跟着 SMROS 学操作系统

[文档总览](../README.md) · [第 1 课　从开机到 Hello, World!](01-boot-to-hello.md) · [第 2 课　线程的诞生与上下文切换](02-thread-context.md) · [第 3 课　调度器怎样选出下一个线程](03-scheduler.md) · [第 4 课　从定时器中断到线程抢占](04-irq-preemption.md) · [第 5 课　多核调度、跨核通知与线程迁移](05-smp.md) · [第 6 课　物理内存管理、页帧与线程栈](06-physical-memory.md) · [第 7 课　MMU、虚拟地址与写时复制](07-mmu-virtual-memory.md) · [第 8 课　进程与用户态](08-process-user-mode.md) · [第 9 课　系统调用](09-system-calls.md) · [第 10 课　同步与 IPC](10-sync-ipc.md) · [第 11 课　内核对象与权限](11-kernel-objects.md) · [第 12 课　文件系统](12-file-system.md) · [第 13 课　驱动与 VirtIO](13-drivers-virtio.md) · [第 14 课　虚拟化对照](14-virtualization.md) · [第 15 课　EL2 与第二阶段缺页](15-el2-stage2.md) · [第 16 课　vCPU 上下文保存与恢复](16-vcpu-context.md) · [Shell 命令手册](../USER_SHELL.md)

SMROS 是用 Rust 编写、面向 QEMU 的实验性裸机操作系统，支持 ARM64、RISC-V64 和 x86_64。这个系列从 **ARM64** 入手。我们会在串口里运行一条命令，顺着它读内核源码，再用 GDB 看 CPU 实际做了什么。

第一次可以从一个小问题开始。屏幕上的 `smros:/>` 和 `Hello, World!` 都是字符，打印它们的代码拥有相同的权限吗？[第 1 课](01-boot-to-hello.md)记录了从开机到 `write` 返回的全过程。

## 先运行一次

以下命令在 Linux 宿主机的 SMROS 仓库根目录执行。需要 `qemu-system-aarch64` 和 `qemu-img`，调试时另需 `gdb-multiarch`。首次构建请先阅读[工具链说明](../../README.md#toolchain)。

### 1. 准备镜像

已有配套的 `kernel8.img` 和 `target/aarch64-unknown-none/release/smros` 可以跳过构建。前者交给 QEMU，后者为 GDB 提供符号。缺少镜像或改过源代码时，执行以下命令。

```bash
make build-test ARCH=aarch64-unknown-none QEMU_SMP=4
```

用单独的实验磁盘，保留日常使用的 `smros-fxfs.img`。下面的 Makefile 目标只在文件不存在时创建 128 MiB 的磁盘。

```bash
make FXFS_DISK=target/learning/fxfs.img target/learning/fxfs.img
```

### 2. 启动 ARM64 虚拟机

在 Bash 中定义并运行以下函数。参数 `"$@"` 方便[调试时](01-boot-to-hello.md#debug)追加 QEMU 选项。

```bash
run_smros_lesson() {
    qemu-system-aarch64 \
        -M virt,gic-version=4,virtualization=on -cpu cortex-a710 \
        -smp 4 -m 2G -nographic -kernel kernel8.img \
        -drive file=target/learning/fxfs.img,if=none,format=raw,id=fxfs,snapshot=on \
        -device virtio-blk-device,drive=fxfs \
        -netdev user,id=smrosnet,restrict=on -device virtio-net-device,netdev=smrosnet \
        "$@"
}
run_smros_lesson
```

这里使用磁盘快照，退出后会丢弃本次磁盘写入。`restrict=on` 限制虚拟机对外联网。需要持久化或网络功能时，请看[常规启动方式](../../README.md#run)。

### 3. 在 SMROS 里运行程序

等串口出现 `smros:/>` 后，逐行输入以下命令。

```text
help
ls /shared
run /shared/hello.elf
```

`help` 列出命令，`ls` 可以确认可执行文件是否存在。最后一条命令启动动态加载器。看到下面两行就说明程序已经完成，中间的状态信息已省略。

```text
Hello, World!
  exit code: 0 (success)
```

Shell 和程序可以交错输出，提示符可能先于程序输出出现。退出 QEMU 时先按 **Ctrl+A**，松开后按 **X**。

如果找不到程序，先检查 `host_shared/hello.elf`、`host_shared/lib/ld-linux-aarch64.so.1` 和 `host_shared/lib/libc.so.6`。构建时会把这些文件嵌入镜像，启动时再装入客体的 `/shared`。修改宿主机文件后需要重新构建并启动。详见[共享目录说明](../USER_SHELL.md#host-shared-snapshot)。

## 按问题找源码

| 想了解什么 | 从哪里开始 |
| --- | --- |
| CPU 收到镜像后执行什么？ | [ARM64 启动汇编](../../src/kernel_lowlevel/ARM64/boot.rs#L7 "asm:_start") → [内核入口](../../src/main.rs#L587 "fn:kernel_main") |
| 谁创建线程、选择下一个线程？ | [线程控制块](../../src/kernel_lowlevel/ARM64/thread.rs#L203 "struct:ThreadControlBlock") → [调度器](../../src/kernel_objects/scheduler.rs#L1956 "fn:schedule_next_filtered") → [切换汇编](../../src/kernel_lowlevel/ARM64/context_switch.S#L34 "asm:context_switch") |
| CPU 怎样通知另一个核调度？ | [发出 IPI](../../src/kernel_lowlevel/ARM64/interrupt.rs#L455 "fn:send_resched_ipi") → [接收 SGI](../../src/kernel_lowlevel/ARM64/interrupt.rs#L463 "fn:handle_resched_sgi") → [本核调度](../../src/kernel_objects/scheduler.rs#L2895 "fn:schedule_on_cpu") |
| 线程栈和页表从哪里分配？ | [内核堆](../../src/main.rs#L346 "fn:alloc_from_free_list") · [页帧分配器](../../src/kernel_lowlevel/memory.rs#L426 "struct:PageFrameAllocator") · [页帧位图](../../src/kernel_lowlevel/lowlevel_logic_shared.rs#L142 "struct:PageFrameAllocatorCore") |
| MMU 如何把虚拟地址转换为物理地址？ | [启用地址转换](../../src/kernel_lowlevel/ARM64/cpu.rs#L148 "fn:install_stage1_translation") → [三级索引](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L74 "fn:aarch64_table_indices") → [用户页权限](../../src/kernel_lowlevel/aarch64_vm_logic_shared.rs#L27 "fn:aarch64_user_page_descriptor") |
| 输入 `run` 后如何进入用户态？ | [ELF 启动线程](../../src/user_level/services/run_elf.rs#L261 "fn:run_elf_launcher_entry") → [ARM64 用户态入口](../../src/kernel_lowlevel/ARM64/cpu.rs#L283 "fn:switch_to_user") |
| 新线程怎样进入用户态？ | [解析 clone3](../../src/syscall/syscall.rs#L14908 "fn:sys_clone3") → [启动记录](../../src/syscall/linux_task.rs#L1347 "struct:Aarch64CloneStart") → [恢复用户态现场](../../src/kernel_lowlevel/ARM64/context_switch.S#L212 "asm:start_linux_clone_child") |
| 内核怎样检查跨页的用户参数？ | [计算读取长度](../../src/syscall/syscall.rs#L14908 "fn:sys_clone3") → [验证访问范围](../../src/syscall/linux_process_memory.rs#L3885 "fn:range_accessible") → [转换返回值](../../src/syscall/syscall_bridge.rs#L69 "fn:linux_sys_result_to_u64") |
| 互斥锁与消息队列怎样处理等待？ | [Futex 等待](../../src/syscall/linux_futex.rs#L105 "fn:wait") · [管道读者登记](../../src/kernel_objects/compat.rs#L399 "fn:park_read_waiter") · [Channel 读取](../../src/kernel_objects/channel.rs#L562 "fn:sys_channel_read") |
| 用户句柄怎样找到 VMO？ | [进程句柄查找](../../src/syscall/syscall.rs#L2364 "fn:lookup_process_handle") → [能力记录](../../src/kernel_objects/cap_arena.rs#L48 "struct:CapView") → [查找 VMO](../../src/syscall/syscall.rs#L3135 "fn:get_vmo") |
| /shared 里的文件怎样读进内存？ | [安装内嵌文件](../../src/user_level/services/fxfs.rs#L1976 "fn:install_host_share_without_persist") → [解析路径](../../src/user_level/services/fxfs.rs#L1466 "fn:resolve_object_id") → [读取文件内容](../../src/user_level/services/fxfs.rs#L2155 "fn:cursor_read_from_index") |
| 设备如何接收读盘请求？ | [读取镜像头](../../src/user_level/services/fxfs.rs#L1145 "fn:load_image_from_slot") → [块设备入口](../../src/user_level/drivers/mod.rs#L519 "fn:block_read_at") → [提交与等待](../../src/user_level/drivers/block.rs#L737 "fn:submit") |
| VM 显示 running 时创建了哪些对象？ | [Shell 入口](../../src/user_level/services/user_shell.rs#L14221 "fn:cmd_vm") → [创建客体资源](../../src/kernel_objects/hypervisor.rs#L417 "fn:create_guest_resources") · [vCPU 恢复接口](../../src/syscall/syscall.rs#L17781 "fn:sys_vcpu_resume") |
| 第二阶段缺页怎样重试？ | [EL1 第一条读指令](../../src/kernel_lowlevel/ARM64/boot.rs#L114 "line:ldr     x1, =__bss_start") → [实验页表](labs/stage2.py#L62 "line:def install_stage2(missing, vector=None):") → [异常与重试](labs/stage2.py#L122 "line:def retry_fault():") |
| 谁保护异常前的寄存器？ | [SMROS 的 EL1 异常入口](../../src/kernel_lowlevel/ARM64/boot.rs#L552 "asm:lower_sync_a64") · [实验中的 EL2 保存](labs/vcpu_context.py#L30 "line:def save_frame():") → [恢复](labs/vcpu_context.py#L42 "line:def restore_frame():") |
| 用户程序如何请求内核输出？ | [异常入口](../../src/kernel_lowlevel/ARM64/boot.rs#L552 "asm:lower_sync_a64") → [系统调用分发](../../src/syscall/syscall_dispatch.rs#L54 "fn:handle_syscall_simple") → [sys_write](../../src/syscall/syscall.rs#L8688 "fn:sys_write") |

## 章节审核与实验记录

下表记录最近一次源码审核和实测。运行 `make learning-check` 可查看当前工作区有哪些章节待复核。新增章节请从[章节模板](TEMPLATE.md)开始，参见[维护说明](../fork/LEARNING_DOCS.md)。

<!-- learning-status:start -->
| 章节 | 架构 | 最近审核 | 最近实测 | 记录状态 |
| --- | --- | --- | --- | --- |
| [01 从开机到 Hello, World!](01-boot-to-hello.md) | AArch64 | c854693 | 0a8705d | 已实测 |
| [02 线程的诞生与上下文切换](02-thread-context.md) | AArch64 | c854693 | 0a8705d | 已实测 |
| [03 调度器怎样选出下一个线程](03-scheduler.md) | AArch64 | c854693 | 0a8705d | 已实测 |
| [04 从定时器中断到线程抢占](04-irq-preemption.md) | AArch64 | c854693 | c854693 | 已实测 |
| [05 多核调度、跨核通知与线程迁移](05-smp.md) | AArch64 | c854693 | c854693 | 已实测 |
| [06 物理内存管理、页帧与线程栈](06-physical-memory.md) | AArch64 | c854693 | c854693 | 已实测 |
| [07 MMU、虚拟地址与写时复制](07-mmu-virtual-memory.md) | AArch64 | c854693 | c854693 | 已实测 |
| [08 进程与用户态](08-process-user-mode.md) | AArch64 | c854693 | c854693 | 已实测 |
| [09 系统调用](09-system-calls.md) | AArch64 | c854693 | c854693 | 已实测 |
| [10 同步与 IPC](10-sync-ipc.md) | AArch64 | c854693 | c854693 | 已实测 |
| [11 内核对象与权限](11-kernel-objects.md) | AArch64 | c854693 | c854693 | 已实测 |
| [12 文件系统](12-file-system.md) | AArch64 | c854693 | c854693 | 已实测 |
| [13 驱动与 VirtIO](13-drivers-virtio.md) | AArch64 | c854693 | c854693 | 已实测 |
| [14 虚拟化对照](14-virtualization.md) | AArch64 | c854693 | c854693 | 已实测 |
| [15 EL2 与第二阶段缺页](15-el2-stage2.md) | AArch64 | c854693 | c854693 | 已实测 |
| [16 vCPU 上下文保存与恢复](16-vcpu-context.md) | AArch64 | c854693 | c854693 | 已实测 |
<!-- learning-status:end -->

[第 10 课的 Channel 实验](10-sync-ipc.md#channel)已复现消息读写和失败重试。该镜像的完整 `n6_zx_smoke` 测试在后续关闭 VMO 句柄时报告 `ZXSMOKE FAIL step=20`。[第 11 课](11-kernel-objects.md#failure)追踪了这次失败中的对象编号冲突和句柄转移。

[SMROS 操作系统完整性评估与完善路线](../fork/OS_COMPLETENESS.md) 汇总前 16 课和四核 QEMU 的观察，列出尚待修复的问题、开发优先级和验收场景。最新进展见[开发看板](../fork/OS_TASKS.md)，任务顺序和验收方法见[开发路线](../fork/OS_ROADMAP.md)。

延伸阅读：[从句柄冲突学习测试、覆盖率与形式化证明](../fork/OS_VALIDATION.md)，对照[测试与证明看板](../fork/OS_VERIFICATION.md)查看各任务的验证目标。

## 学习路线

前十四课从 SMROS 启动讲到 VM 管理模型。第 15 课起进入 ARM64 硬件虚拟化实验，先用[独立的单核 QEMU](15-el2-stage2.md#lab)观察第二阶段缺页和重试，再[检查 EL2 有没有破坏客体寄存器](16-vcpu-context.md#lab)。

| 课次 | 主题 | 要回答的问题 |
| --- | --- | --- |
| 01 | [内核启动](01-boot-to-hello.md) | CPU 怎么从镜像入口走到 Shell，再运行用户程序？ |
| 02 | [线程与上下文](02-thread-context.md) | 线程切走后，函数调用栈保存在什么地方？ |
| 03 | [线程调度](03-scheduler.md) | 就绪队列里有多个线程时，下一个轮到谁？ |
| 04 | [中断与异常](04-irq-preemption.md) | 定时器如何打断线程？时间片还没用完，线程也会被抢占吗？ |
| 05 | [多核 SMP](05-smp.md) | 如何通知另一个 CPU 重新调度？两个 CPU 如何避免同时运行同一线程？ |
| 06 | [物理内存](06-physical-memory.md) | 页帧怎样分配和复用？线程退出后什么时候能释放栈？ |
| 07 | [MMU 与虚拟内存](07-mmu-virtual-memory.md) | 不同进程如何使用相同的虚拟地址？写时复制怎样触发？ |
| 08 | [进程与用户态](08-process-user-mode.md) | 同一进程里的线程共享什么，各自保留什么？ |
| 09 | [系统调用](09-system-calls.md) | 内核怎样校验用户指针并返回结果？ |
| 10 | [同步与 IPC](10-sync-ipc.md) | 等待、唤醒和 Channel 如何配合？ |
| 11 | [内核对象与权限](11-kernel-objects.md) | Handle、VMO、VMAR 和 Capability 如何关联？ |
| 12 | [文件系统](12-file-system.md) | `/shared/hello.elf` 的字节从哪里来？ |
| 13 | [驱动与 VirtIO](13-drivers-virtio.md) | 设备如何找到缓冲区，驱动怎样判断读盘完成？ |
| 14 | [虚拟化对照](14-virtualization.md) | 从线程切换到 vCPU 切换，还要管理哪些状态？SMROS 的 `vm -c` 做到了哪一步？ |
| 15 | [EL2 与第二阶段缺页](15-el2-stage2.md) | 同一条读指令如何陷入 EL2，补映射后又如何重试？ |
| 16 | [vCPU 上下文保存与恢复](16-vcpu-context.md) | EL2 处理完异常后，怎样让客体找回原来的寄存器值？ |

这里的实测只覆盖指定的 ARM64 路径。其他架构、系统调用兼容程度和用户态隔离情况分别见[启动流程](../BOOT_FLOW.md)、[系统调用兼容说明](../SYSCALL_COMPATIBILITY.md)和[用户态实现说明](../USER_KERNEL_IMP.md)。
