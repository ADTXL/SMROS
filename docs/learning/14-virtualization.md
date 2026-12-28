---
title: 虚拟化对照
chapter: "14"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: c854693
verified_platform: QEMU 8.2.2 / virt GICv4 / Cortex-A710 / 4 vCPU / 2 GiB / c854693-dirty（文件标识见实验记录）
status: verified
---

# 第 14 课　虚拟化对照

[学习首页](README.md) · [上一课　驱动与 VirtIO](13-drivers-virtio.md) · [线程和 vCPU](#vcpu) · [两阶段地址转换](#stage2) · [动手复现](#lab)

**在 SMROS 里启动一台 VM，看到 `running` 和 `CPU% = 18`，能说明客体已经执行指令了吗？** 还不能。我们实际运行了一次 `vm -c`，再用 `vm -k` 停掉它。两次 `vm -s` 的结果摘录如下。

```text
Name              PID  HostPID  State    CPU%  Slice(us)  RT  Mem(KB)  Restart  Uptime(ticks)
lab14               2        0  running   18        1000  80  8192     never  6
lab14               2        0  stopped   18        1000  80  8192     never  19
```

为什么已经停了，CPU 一栏仍是 18？这恰好能帮我们分清三件事。

- **谁在运行 SMROS？** 学习首页的 QEMU 提供了 4 个虚拟 CPU。前十三课观察到的 SMROS 代码实际运行在这些 CPU 上。
- **谁在管理 `lab14`？** SMROS 用 [HypervisorObject](../../src/kernel_objects/hypervisor.rs#L213 "struct:HypervisorObject") 管理 VM 记录、资源和生命周期。这次配置没有客体内核，`vm -c` 创建了 vCPU 句柄，未进入客体执行。
- **如果配置了 Linux 内核呢？** [cmd_vm](../../src/user_level/services/user_shell.rs#L14221 "fn:cmd_vm") 还会通过 [vm_host::launch](../../src/user_level/services/vm_host.rs#L525 "fn:launch") 请求宿主机上的[启动服务](../../scripts/smros-vm-launcher.py#L213 "line:def launch_qemu(values: dict[str, str]) -> str:") 另起 QEMU 进程。这个分支只做源码对照。本课不启动该服务，`HostPID` 为 0。

<a id="vcpu"></a>

## 1. 线程切走时，谁还在运行？

回到[第 2 课](02-thread-context.md)。线程 A 主动让出 CPU，SMROS 的调度器挑出线程 B。两个线程共用同一个内核。内核可以继续处理定时器中断，管理页表，决定 A 什么时候回来。

现在把 A 换成一个正在运行客体操作系统的虚拟 CPU，简称 **vCPU**。假设客体正在处理自己的定时器中断，执行了一半就被切走。恢复时除了找回那条指令，还得让客体知道自己在处理哪个中断、用哪张页表、下次定时器何时到期。负责管理这些客体运行环境的软件称为 **Hypervisor**。

左栏可以在 SMROS 的 [context_switch](../../src/kernel_lowlevel/ARM64/context_switch.S#L34 "asm:context_switch") 中核对。右栏列出采用 ARM64 硬件虚拟化时要考虑的状态，供对照学习。

| 问题 | SMROS 的普通线程切换 | 运行客体时还要管理什么 |
| --- | --- | --- |
| 从哪儿继续执行？ | 保存 `x19–x30`、栈指针等，主动切换路径用返回地址记录续执行位置 | 客体可能在任意指令处陷入，需保留通用寄存器、PC、PSTATE 以及客体各级栈等状态 |
| 客体内核正在做什么？ | 保存 `SP_EL0`、`ELR_EL1`、`SPSR_EL1`、`TPIDR_EL0` 等 | 客体有自己的异常向量、异常返回现场和系统控制寄存器。EL2 还要保存返回客体所需的 `ELR_EL2` 和 `SPSR_EL2` |
| 同一个地址指向谁的内存？ | 保存 `TTBR0_EL1`，恢复相应的地址空间 | 既要恢复客体自己的地址转换环境，还要选中该 VM 的第二阶段映射 |
| 时间和中断归谁？ | 内核统一管理调度时钟和中断 | 需要维护客体可见的时间、定时器比较值、待递送和正在处理的虚拟中断 |

这些状态的归属不同。同一 VM 的多个 vCPU 可以共享第二阶段映射，每个 vCPU 都要有自己的执行现场。表中列的是必须维持正确的状态，具体实现可以按需保存、恢复或复用。有关虚拟中断和定时器，见 Arm [《Armv8-A virtualization》第 6、7 节](https://developer.arm.com/-/media/Arm%20Developer%20Community/PDF/Learn%20the%20Architecture/Armv8-A%20virtualization.pdf#page=20)。

### 用上一课的读盘通知串起来

上次驱动执行 `str wzr, [x8, #80]`，向 VirtIO 设备写入队列号。设想这条指令运行在由 EL2 管理的客体里，Hypervisor 选择用异常截获这个 MMIO 地址的访问。

1. 客体执行写指令，第二阶段映射不允许这次直接写入，CPU 陷入 EL2。
2. Hypervisor 根据异常原因和出错地址识别设备访问，把操作交给设备模型处理。
3. 模拟写操作成功后，让客体从下一条指令继续。等设备完成请求，再按配置递送虚拟中断。客体驱动也可以像上一课那样轮询 `used.idx`。

这个过程说明**退出客体执行不等于切换线程**。Hypervisor 处理完一次访问，可以马上回到原来的 vCPU。上面是硬件虚拟化的一种实现方式，上一课的断点只观察到了 SMROS 驱动一侧。参见 Arm [异常截获与虚拟中断](https://developer.arm.com/-/media/Arm%20Developer%20Community/PDF/Learn%20the%20Architecture/Armv8-A%20virtualization.pdf#page=14)。

<a id="stage2"></a>

## 2. 客体已经有页表了，为什么还要第二阶段？

[第 7 课](07-mmu-virtual-memory.md)讲过，进程用 VA，内核通过页表决定它对应哪一页内存。现在假设两个客体内核都认为自己拥有 `0x40001000` 这一页。谁来保证它们写入不同的内存？

在启用两阶段转换的 ARM64 系统中，客体内核掌管第一阶段，Hypervisor 掌管第二阶段。客体认为的物理地址叫 **IPA**，即中间物理地址。下面使用假设的地址和 4 KiB 页，方便手算。

```text
                  Stage 1                       Stage 2
               客体内核的页表                 Hypervisor 的页表
VM A    VA 0x00401234  ──→  IPA 0x40001234  ──→  PA 0x88001234
VM B    VA 0x00401234  ──→  IPA 0x40001234  ──→  PA 0x98001234
```

两台 VM 的进程甚至可以使用相同 VA，两个客体内核也可以选中相同 IPA。只要第二阶段把它们分别映射到不同页帧，写入就会落在不同地方。算一遍低 12 位，两次转换都保留了页内偏移 `0x234`。如果第一阶段允许写，第二阶段禁止写，这次写入仍会失败。参见 Arm [第二阶段转换与权限合并](https://developer.arm.com/-/media/Arm%20Developer%20Community/PDF/Learn%20the%20Architecture/Armv8-A%20virtualization.pdf#page=10)。

**“三级页表”和“两阶段转换”能同时存在吗？** 可以。级数指在一套页表里沿几层索引找到映射，阶段指一次地址转换由哪几套映射共同决定。第一阶段可以使用三级页表，第二阶段也可以有自己的多级页表。硬件还可以缓存转换结果，不能用“两个阶段”推算每次访问要读几次内存。

| 想检查什么 | ARM64 上看什么 |
| --- | --- |
| 客体用哪套第一阶段页表？ | 客体的 `TTBR0_EL1`、`TTBR1_EL1` 和 `TCR_EL1` |
| 第二阶段用哪张表？ | [VTTBR_EL2](https://arm.jonpalmisc.com/latest_sysreg/AArch64-vttbr_el2) 保存第二阶段表基址和 VMID，[VTCR_EL2](https://arm.jonpalmisc.com/latest_sysreg/AArch64-vtcr_el2) 配置转换参数 |
| 本次启动是否启用第二阶段？ | 在本课的 EL2 配置下，检查 [HCR_EL2](https://arm.jonpalmisc.com/latest_sysreg/AArch64-hcr_el2) 的第 0 位 `VM` |

实验 A 会看到 `HCR_EL2 = 0x80000000`。第 31 位 `RW` 为 1，EL1 使用 AArch64。第 0 位 `VM` 为 0，这里没有为 EL1/EL0 启用第二阶段。它与第 7 课里 SMROS 开启自己的第一阶段 MMU 完全相容。

## 3. 回到 SMROS，`vm -c` 实际创建了什么？

沿着 [cmd_vm](../../src/user_level/services/user_shell.rs#L14221 "fn:cmd_vm") → [start_vm](../../src/kernel_objects/hypervisor.rs#L240 "fn:start_vm") → [create_guest_resources](../../src/kernel_objects/hypervisor.rs#L417 "fn:create_guest_resources") 阅读。首次启动 `lab14` 时，[解析 XML](../../src/kernel_objects/hypervisor.rs#L495 "fn:parse_vm_config") 得到 8 MiB 内存、1000 µs 时间片和优先级 80。内核先[创建进程记录](../../src/kernel_lowlevel/memory.rs#L687 "fn:create_vm_process")，再依次完成下表中的操作。

| 操作 | 本次结果 | 它代表什么 |
| --- | --- | --- |
| [sys_guest_create](../../src/syscall/syscall.rs#L17704 "fn:sys_guest_create") | Guest `0x80000000`，VMAR `0x1001` | 创建兼容对象，并建立从 0 开始、上限为 4 GiB 的地址区域 |
| [sys_vmo_create_sparse](../../src/syscall/syscall.rs#L14014 "fn:sys_vmo_create_sparse") | VMO `0x1002`，大小 `0x800000` | 用稀疏 VMO 描述内存 |
| [sys_vmar_map](../../src/syscall/syscall.rs#L14429 "fn:sys_vmar_map") | `memory_base = 0` | 把这段 VMO 登记到 VMAR 内的空闲区间 |
| [sys_vcpu_create](../../src/syscall/syscall.rs#L17763 "fn:sys_vcpu_create") | vCPU `0x80000001`，入口参数 0 | 创建兼容对象，把入口值写到对象的 [state_value](../../src/kernel_objects/compat.rs#L211 "fn:set_state_value") |

这些结果都进入 [VmRecord](../../src/kernel_objects/hypervisor.rs#L85 "struct:VmRecord")。`vm -s` 和 `ps -a` 可以从记录中读到它们。下面挑三个最容易误解的字段追到源码。

### `ps -a` 的 PA 为 0，物理地址 0 真的被分给了客体吗？

[打印第二阶段表格的函数](../../src/user_level/services/user_shell.rs#L12019 "fn:print_ps_vm_stage2_table") 把 `vm.memory_base` 填在 PA 列。继续往回找，[Vmar::map](../../src/kernel_objects/vmar.rs#L99 "fn:map") 插入 `VmarMapping`，最后返回 `vaddr`。空 VMAR 的[第一个可用地址](../../src/kernel_objects/vmar.rs#L329 "fn:find_free_region") 正好是它的基址 0。这个值说明了映射在 VMAR 里的位置，不能据此确定硬件 PA。

再看 [Vmo::new_sparse](../../src/kernel_objects/vmo.rs#L187 "fn:new_sparse") 初始化页帧号的代码。

<!-- source: src/kernel_objects/vmo.rs -->
```rust
let mut pfns = Vec::new();
pfns.try_reserve(page_count).ok()?;
pfns.resize(page_count, None);
```

8 MiB 对应 2048 个 4 KiB 页。这里分配了记录页帧号的空间，初始每项为 `None`。要把它和以前的“按需分配”区分开。预留页帧记录、创建页表、首次访问时分配数据页是三件事。本实验只观察到第一件和 VMAR 的软件映射记录，没有运行客体去触发第二阶段缺页。

### `ps -a` 中的 `vcpu:0x80000001` 是哪个线程？

[print_ps_vm_threads](../../src/user_level/services/user_shell.rs#L12116 "fn:print_ps_vm_threads") 遍历正在运行的 VM 记录，用 `1000 + vm.id` 生成显示用的 TID，还会打印 `Running`。本次 `vm.id=1`，所以看到了 `1001`。仅凭这一行还无法把它对应到[第 3 课](03-scheduler.md)调度器选中的某个 TCB。

### 停掉 VM，为什么还有 18%？

[print_vm_status](../../src/user_level/services/user_shell.rs#L14385 "fn:print_vm_status") 调用 [cpu_usage_percent](../../src/kernel_objects/hypervisor.rs#L159 "fn:cpu_usage_percent")。当运行时间非零、参数在本课取值范围内时，[计算公式](../../src/kernel_objects/hypervisor_logic_shared.rs#L32 "line:macro_rules! smros_hypervisor_cpu_usage_percent_body {") 可以简化为下面两行。第二行是另一次冷启动，只改了优先级。

```text
优先级 80    1000 × (100 + 80) / 10000 = 18
优先级 20    1000 × (100 + 20) / 10000 = 12
```

[运行时间计算](../../src/kernel_objects/hypervisor_logic_shared.rs#L21 "line:macro_rules! smros_hypervisor_uptime_ticks_body {") 在停止后取 `last_event_tick - start_tick`。这段时间仍大于零，公式继续返回 18 或 12。**这里的 CPU% 是由配置推算的数值。** 若要测量 vCPU 消耗的 CPU 时间，还需要实际进入和退出客体的时间记录。

[kill_vm](../../src/kernel_objects/hypervisor.rs#L323 "fn:kill_vm") 将状态改成 `Stopped`，调用 [close_vm_resources](../../src/kernel_objects/hypervisor.rs#L476 "fn:close_vm_resources")，保留 VM 记录。[status](../../src/kernel_objects/hypervisor.rs#L373 "fn:status") 仍然汇总全部记录的配置容量。因此 `total_memory_kb=8192` 也不能直接用于判断是否泄漏了物理页。

<a id="lab"></a>

## 4. 实验准备与记录

三个实验各用一次[学习首页](README.md)的四核冷启动。保留 `virtualization=on`、`snapshot=on`、`restrict=on`。实验 B 会在客体写入 `/l14.xml` 并停止本次创建的 `lab14`，实验 C 会运行内置系统调用测试。请使用独立、空白的实验盘，避免同名文件或 VM 影响结果。每轮退出 QEMU 后快照内的写入都会丢弃。

本次沿用已有镜像，串口显示 `smros_commit=c854693-dirty`，审核时 `src/` 与 `c854693` 一致。先在 SMROS 仓库根目录核对文件和符号。

```bash
elf=target/aarch64-unknown-none/release/smros
sha256sum kernel8.img "$elf" target/learning/fxfs.img
nm -C "$elf" | grep -E ' (_start|.*::(create_guest_resources|sys_vmar_map|sys_vcpu_create|sys_vcpu_resume|close_vm_resources|sys_handle_close))$'
```

```text
a1d10dd50b5c8add873ee978b7e016a341793b3716e3115f8686dbf7976ef5cd  kernel8.img
a7577b661a71b95ac6479b99cfafdfb6f70167f860ad5f2d5b9b971052319160  target/aarch64-unknown-none/release/smros
254bcc3fc4f27172636df4bf32de9f107f620d559b20d760197e452b97453917  target/learning/fxfs.img
```

| 位置 | 本次地址 | 换构建后如何定位 |
| --- | --- | --- |
| CPU0 的启动代码 | `0x402000dc`、`0x402000e8`、`0x40200120` | 反汇编 `_start`，找到主核读 `CurrentEL` 后的比较、写 `HCR_EL2` 和 `eret` |
| `create_guest_resources`、`sys_vmar_map` | `0x4027d8d4`、`0x40214494` | 用 `nm` 查函数入口 |
| `sys_vcpu_create`、`sys_vcpu_resume` | `0x402192f4`、`0x402193a8` | 用 `nm` 查函数入口 |
| `close_vm_resources` | `0x4027d378` | 用 `x/16i 0x4027d378` 查看四条调用 `sys_handle_close` 的 `bl` 指令，本次目标为 `0x402198d8` |

断点和寄存器解释针对这个 ELF。构建变化时，用本机符号和反汇编重新定位。句柄、PID、栈地址和 tick 也可能不同。

1. 终端一加载首页的 `run_smros_lesson` 函数定义，执行 `run_smros_lesson -S -gdb tcp:127.0.0.1:1234`。
2. 把本轮的 GDB 代码块保存为宿主机上的 `target/learning/l14.gdb`，终端二运行下列命令。实验 B、C 的 GDB 会等待串口操作，回到终端一逐行输入对应的 Shell 命令。
3. `detach` 后 QEMU 继续运行。等串口命令完成，在终端一按 `Ctrl+A` 再按 `x`，下一轮重新启动。

```bash
gdb-multiarch -nx -batch target/aarch64-unknown-none/release/smros -x target/learning/l14.gdb
```

## 5. 实验 A　单步跨过 EL2 到 EL1 的边界

先看 [CPU0 启动分支](../../src/kernel_lowlevel/ARM64/boot.rs#L96 "line:msr     hcr_el2, x2")。`_start` 在 CPU0 读 `CurrentEL` 后检查是否处于 EL2。若是，准备返回地址和状态。这个实验无需输入 Shell 命令。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *0x402000dc
continue
info registers x2 cpsr
tbreak *0x402000e8
continue
info registers x2
p/x $x2 & 1
tbreak *0x40200120
continue
info registers cpsr
p/x $HCR_EL2
p/x $ELR_EL2
p/x $SPSR_EL2
si
info registers pc cpsr
p/x $cpsr & 15
detach
quit
```

| 停点 | 实测值 | 解读 |
| --- | --- | --- |
| `mrs x2, CurrentEL` 之后 | `x2=0x8` | 取第 3、2 位得到 2，当前在 EL2 |
| 即将写 `HCR_EL2` | `x2=0x80000000`，`x2 & 1 = 0` | CPU0 即将写入的值中，`VM` 位为 0 |
| `eret` 前 | `HCR_EL2=0x80000000`、`ELR_EL2=0x40200124`、`SPSR_EL2=0x3c5` | 确认实际写入值，同时得到目标 PC 和目标状态 |
| 单步执行 `eret` 后 | `pc=0x40200124`、`cpsr=0x3c5` | PC 与返回地址吻合，低四位 `5` 对应 EL1h |

有些调试环境不导出这些系统寄存器。若打印为 `void`，可在 `msr elr_el2, x2` 和 `msr spsr_el2, x2` 前读取 `x2`，再核对 `eret` 后的 `pc` 和 `cpsr`。

这次 `eret` 返回到 **SMROS 自己的启动代码**。此时 Shell 还没出现，`lab14` 还没有创建。仅仅看到 CPU 从 EL2 进入 EL1，无法证明发生了一次 vCPU 切换。

## 6. 实验 B　从创建四个句柄追到关闭

本轮 GDB 会统计 `sys_vcpu_resume` 的命中次数。在进入 `close_vm_resources` 时读计数，并在四次关闭调用前分别读取传入的句柄。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
set $resumes14 = 0
break *0x402193a8
commands
silent
set $resumes14 = $resumes14 + 1
continue
end
tbreak *0x4027d8d4
continue
info registers x0 cpsr
tbreak *0x40214494
continue
info registers x0 x1 x2 x3 x4 x5 x6
set $base14 = $x6
tbreak *0x402192f4
continue
x/gx $base14
info registers x0 x1 x2 x3
set $out14 = $x3
tbreak *$x30
continue
x/wx $out14
tbreak *0x4027d378
continue
p/d $resumes14
tbreak *0x4027d384
continue
p/x $w0
tbreak *0x4027d38c
continue
p/x $w0
tbreak *0x4027d394
continue
p/x $w0
tbreak *0x4027d39c
continue
p/x $w0
detach
quit
```

等终端一出现 `smros:/>`，在 **SMROS Shell** 中逐行输入。下面的 XML 故意省去 `<linux>` 配置。`vm -k` 是本轮最后几个断点的触发条件。

```text
write /l14.xml <vm><name>lab14</name><cpu>1000</cpu><priority>80</priority><memory>8388608</memory></vm>
cat /l14.xml
vm -c /l14.xml
vm -s
ps -a
vm -k lab14
vm -s
```

先看串口。从 `ps -a` 的长表里只摘录本次 VM 对应的行并缩减空格。

```text
vm: started lab14 pid=2 guest=0x80000000 vcpu=0x80000001
  cpu_slice_us=1000 rt_priority=80 memory_kb=8192 swap=disabled restart=never
  host launch=not configured (no <linux kernel=...>)

PID  VM     State    IPA Range     PA   Guest       VMAR    VMO     VCPU        Memory(bytes)  Stage2
2    lab14  running  0x0-0x800000  0x0  0x80000000  0x1001  0x1002  0x80000001  8388608        IPA->PA
```

再用 GDB 的结果交叉核对。尤其注意指针与指针指向的值。

| 观察点 | 本次结果 |
| --- | --- |
| `create_guest_resources` | `x0=0x800000`，即 8 MiB，`cpsr & 15 = 5` |
| `sys_vmar_map` | `x0=0x1001` 是 VMAR，`x3=0x1002` 是 VMO，`x5=0x800000` 是映射长度。`x6` 指向接收映射结果的变量 |
| `sys_vcpu_create` 入口 | 上一步保存的 `$base14` 指向的值为 0。`x0=0x80000000` 是 Guest，`x2=0` 是入口参数，`x3` 指向输出句柄 |
| 返回调用者 | `x/wx $out14` 读到 `0x80000001`，与串口的 vCPU 一致 |
| 开始清理 | `$resumes14=0`。从连接到此刻，未命中这个 ELF 的 `sys_vcpu_resume` 入口 |
| 四次关闭前的 `w0` | `0x80000001 → 0x1002 → 0x80000000 → 0x1001`，依次对应 vCPU、VMO、Guest、VMAR |

[close_vm_handles](../../src/kernel_objects/hypervisor.rs#L465 "fn:close_vm_handles") 用 `let _ =` 忽略了每次关闭的结果。这些断点能确认调用顺序和参数，无法单独证明所有对象都已释放。

**再改一个变量。** 在另一次普通快照冷启动中，重复上述 Shell 命令，把 `<priority>80</priority>` 改为 `<priority>20</priority>`。本次运行时和停止后都显示 12。如果启动后立即采样，`uptime_ticks` 可能仍是 0，等几个 tick 再执行 `vm -s`。

## 7. 实验 C　让同一个 resume 断点真正命中

实验 B 的计数是 0，怎么排除断点位置写错了？换一个明确调用 [sys_vcpu_resume](../../src/syscall/syscall.rs#L17781 "fn:sys_vcpu_resume") 的入口。[testsc](../../src/user_level/services/user_shell.rs#L1009 "fn:cmd_test_syscall") 的 Hypervisor 测试会另外创建 vCPU，给一个 48 字节的数组填满 `0xff`，再调用该函数。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *0x402193a8
continue
info registers x0 x1 x30 cpsr
set $packet14 = $x1
set $ret14 = $x30
x/6gx $packet14
tbreak *$ret14
continue
info registers pc cpsr
x/6gx $packet14
detach
quit
```

这轮只在 SMROS Shell 输入一条命令。

```text
testsc
```

本次 `x0=0x8000000b`，`x1=0x4a3b7c60`。`x/6gx` 一次查看 6 个 8 字节整数，恰好覆盖所有 48 字节。返回到 `cmd_test_syscall` 的 `0x4028dde8` 时，再看同一个地址。

```text
进入函数    0x4a3b7c60    ffffffffffffffff  ffffffffffffffff
            0x4a3b7c70    ffffffffffffffff  ffffffffffffffff
            0x4a3b7c80    ffffffffffffffff  ffffffffffffffff
返回调用者  0x4a3b7c60    0000000000000000  0000000000000000
            0x4a3b7c70    0000000000000000  0000000000000000
            0x4a3b7c80    0000000000000000  0000000000000000
```

串口打印 `[OK] vcpu resume packet modeled` 和 `[OK] hypervisor tests completed`。再看这个函数的完整实现。

<!-- source: src/syscall/syscall.rs -->
```rust
pub fn sys_vcpu_resume(handle: u32, user_packet: usize) -> ZxResult {
    if !compat::table().is_type(HandleValue(handle), ObjectType::Vcpu) {
        return Err(ZxError::ErrNotFound);
    }
    if !syscall_logic::user_buffer_valid(user_packet, ZX_VCPU_PACKET_SIZE) {
        return Err(ZxError::ErrInvalidArgs);
    }
    if user_packet != 0 {
        zx_zero(user_packet, ZX_VCPU_PACKET_SIZE)?;
    }
    Ok(())
}
```

源码解释了整段数据的变化。这里校验对象类型和缓冲区，清零输出包，随后返回。函数中没有恢复客体寄存器和进入客体的步骤。同样，[sys_vcpu_interrupt](../../src/syscall/syscall.rs#L17794 "fn:sys_vcpu_interrupt") 记录中断向量，[sys_vcpu_read_state](../../src/syscall/syscall.rs#L17808 "fn:sys_vcpu_read_state") 清零输出缓冲区，[sys_vcpu_write_state](../../src/syscall/syscall.rs#L17831 "fn:sys_vcpu_write_state") 记录状态类型。这些接口能用来学习对象和参数校验，不能用来测量硬件 vCPU 切换开销。

## 8. 用三个问题自测

1. **启动参数有 `virtualization=on`，为什么到 Shell 时仍在 EL1？** QEMU 提供 EL2，SMROS 的启动代码主动设置返回现场并用 `eret` 进入 EL1h。
2. **两个 VM 使用相同 IPA 会互相覆盖吗？** 要看各自第二阶段映射到的 PA。如果映射到不同页帧就不会。需要共享内存时，也可以有意映射到同一页帧。
3. **`running`、vCPU 句柄和 `resume` 返回成功能证明什么？** 分别说明生命周期记录、对象创建和接口调用的结果。要证明客体执行过指令，还要观察客体入口、执行后的寄存器或来自客体的可辨认输出。

**回到学习路线**　从[线程现场](02-thread-context.md)、[地址转换](07-mmu-virtual-memory.md)到[内核对象](11-kernel-objects.md)和[设备通知](13-drivers-virtio.md)，现在可以把这四条线放在一起看。

**[下一课　EL2 与第二阶段缺页](15-el2-stage2.md)**　当客体第一次访问未映射的 IPA，谁接收异常、补充映射，并让客体重试原指令？我们用一条 SMROS 启动指令做对照实验。
