---
title: 内核对象与权限
chapter: "11"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: c854693
verified_platform: QEMU 8.2.2 / virt GICv4 / Cortex-A710 / 4 vCPU / 2 GiB / c854693-dirty（复现 ZXSMOKE step=20，另测句柄权限和 testsc 的 VMAR 路径）
status: verified
---

# 第 11 课　内核对象与权限

[学习首页](README.md) · [上一课　同步与 IPC](10-sync-ipc.md) · [追踪 step=20](#failure) · [VMO 与 VMAR](#vmar) · [动手复现](#lab)

**程序拿到一个句柄，内核还要查清楚它指向什么对象、允许做什么。** 同一个对象可以有多个句柄，每个句柄的权限可以不同。下面是[实验 B](#rights-lab)中对同一个程序做的两次独立测试。

| 复制 VMO 句柄时为副本保留的权限 | 用副本查询大小 |
| --- | --- |
| `GetProperty`，读取属性 | 成功，8192 字节 |
| `Read`，读取内容 | 失败，`-12`（`ErrAccessDenied`） |

为什么能读内容却不能查询大小？再回想[第十课的异常结果](10-sync-ipc.md#channel)。程序只关闭了 VMO 的副本，原句柄后来怎么也失效了？两个问题都可以沿着句柄的查找过程来解答。

## 1. 从一个整数找到内核对象

先把四个经常一起出现的词放进同一个例子。程序想让内核保管一段可调整大小的内存，并让另一个使用者只能查询它的大小。

| 概念 | 回答的问题 | 在本例中 |
| --- | --- | --- |
| 内核对象（Kernel Object） | 被管理的资源是什么？ | VMO 保存内存内容、大小和页帧信息 |
| 句柄（Handle） | 这个进程用什么值指代它？ | 用户寄存器里的 `0x40000400` |
| 能力（Capability） | 这份引用指向谁，获准做什么？ | 内核保存对象身份、类型、权限及持有者等信息 |
| 权限（Rights） | 这次具体操作是否允许？ | 查大小要求 `GetProperty`，读内容要求 `Read` |

### 1.1 沿着一次用户态查询走一遍

[第九课](09-system-calls.md)讲过寄存器如何传参。这里的用户程序把句柄放进 `x0`，把 `1071` 放进 `x8`，执行 `svc`。[Zircon 兼容分发器](../../src/syscall/syscall.rs#L19095 "fn:dispatch_zircon_syscall") 调用 [sys_vmo_get_size](../../src/syscall/syscall.rs#L14112 "fn:sys_vmo_get_size")。沿着它的权限检查和对象查找，可以把这条路径画成下面这样。

```text
当前进程 + 用户句柄 0x40000400
           │
           ▼
进程句柄表的第 0 槽，核对代数 1
           │ ProcessHandleObject.cap
           ▼
能力表中的记录，得到对象编号、类型和本句柄权限
           │ 检查 GetProperty，按 Vmo 类型解析
           ▼
在 VmoRecord 中按内部对象编号找到 Vmo
           │
           ▼
把大小 8192 返回用户态
```

1. [handle_record](../../src/syscall/syscall.rs#L2628 "fn:handle_record") 识别出调用来自 EL0，取当前 PID。[lookup_process_handle](../../src/syscall/syscall.rs#L2367 "fn:lookup_process_handle") 再查该进程的句柄表。因此，脱离进程上下文，单独给出一个用户句柄值不足以确定对象。
2. 槽内的 [ProcessHandleObject](../../src/syscall/syscall.rs#L116 "struct:ProcessHandleObject") 保存 `CapId` 和 `owns_object`。[process_handle_view](../../src/syscall/syscall.rs#L139 "fn:process_handle_view") 通过 `CapId` 取得 [CapView](../../src/kernel_objects/cap_arena.rs#L48 "struct:CapView")。权限保存在内核中。
3. 通过权限检查后，[get_vmo](../../src/syscall/syscall.rs#L3142 "fn:get_vmo") 按类型解析出 `object_handle`，用它匹配 [VmoRecord](../../src/syscall/syscall.rs#L850 "struct:VmoRecord")。这里的内部对象编号与用户寄存器里的句柄是两个不同的值。

可以把这个例子与第七课联系起来。解析虚拟地址要看当前地址空间的页表，解析用户句柄要看当前进程的句柄表。前者用于内存访问，后者用于内核对象操作。

### 1.2 为什么句柄里还要记录代数？

SMROS 的[进程句柄编码](../../src/syscall/handle_namespace.rs#L62 "fn:encode_process_handle")把 32 位分成三部分。这里讨论 `insert_encoded` 创建的进程句柄。

```text
31  30 29                         10 9                  0
+-----+-----------------------------+--------------------+
| 0 1 |    generation（20 位）      |   index（10 位）   |
+-----+-----------------------------+--------------------+
```

低 10 位可以选中 [1024 个槽位](../../src/syscall/handle_namespace_logic_shared.rs#L9 "const:PROCESS_HANDLE_SLOTS")之一。`generation` 表示这个槽位当前是第几代。用[解码函数](../../src/syscall/handle_namespace.rs#L73 "fn:decode_process_handle")的规则，手算三个实测值。

| 用户句柄 | `handle & 0x3ff` | `(handle >> 10) & 0xfffff` | 当时用途 |
| --- | ---: | ---: | --- |
| `0x40000400` | 0 | 1 | 最初的 VMO |
| `0x40000401` | 1 | 1 | VMO 副本 |
| `0x40000801` | 1 | 2 | 后来创建的 Channel 端点 |

程序关闭副本后，槽 1 可以再用。假设只按槽号查找，程序手里残留的旧值就可能误指向后来的 Channel。[关闭逻辑](../../src/syscall/handle_namespace_logic_shared.rs#L172 "line:macro_rules! smros_hns_close_body {")清空槽并增加代数，代数用尽则停用该槽。[查找逻辑](../../src/syscall/handle_namespace_logic_shared.rs#L144 "line:macro_rules! smros_hns_lookup_body {")同时检查占用状态和代数，因此上一代的句柄会失效。

## 2. 复制句柄时，复制了哪些东西？

[客体程序](../../tests/guest/n6_zx_smoke.c#L82 "line:static void run_round(int event_first) {") 先创建一个可调整大小的 VMO，向它写入 8 字节，再把大小从 4096 改成 8192。随后它请求 `HandleDuplicate`。

```text
原句柄 0x40000400 → 槽 0 → 原能力 ──┐
                                     ├──→ 同一个 VMO，大小 8192
副本   0x40000401 → 槽 1 → 子能力 ──┘
```

[duplicate_handle](../../src/syscall/syscall.rs#L2667 "fn:duplicate_handle") 先[检查能否复制和申请这些权限](../../src/kernel_objects/object_logic.rs#L47 "fn:duplicate_rights_allowed")。原程序传入 `RIGHT_SAME_RIGHTS`，意思是沿用现有权限。若只需查询大小，可以仅请求 `GetProperty`。

[insert_process_alias](../../src/syscall/syscall.rs#L2407 "fn:insert_process_alias") 为副本分配新槽。本例从原能力[派生子能力](../../src/kernel_objects/cap_arena.rs#L254 "fn:derive")，保留对象标识 `koid`、内部编号 `object` 和类型 `otype`，新权限必须是原权限的子集。整个过程没有再复制 8192 字节的内存内容。

### 2.1 权限怎样检查？

[Rights](../../src/kernel_objects/types.rs#L101 "enum:Rights") 用位表示权限。若操作需要多项权限，就要同时包含这些位。下面是[授权逻辑](../../src/syscall/handle_namespace_logic_shared.rs#L73 "line:macro_rules! smros_handle_authorize_body {")中的判断方式。

```text
(持有的权限位 & 操作要求的权限位) == 操作要求的权限位
```

| 操作 | 关键权限 | 位值 |
| --- | --- | --- |
| [复制句柄](../../src/syscall/syscall.rs#L16570 "fn:sys_handle_duplicate") | `Duplicate` | `0x01` |
| [随 Channel 消息转移句柄](../../src/syscall/syscall.rs#L2799 "fn:move_user_handles") | `Transfer` | `0x02` |
| [读 VMO 内容](../../src/syscall/syscall.rs#L14090 "fn:sys_vmo_read") | `Read` | `0x04` |
| [写 VMO 内容](../../src/syscall/syscall.rs#L14101 "fn:sys_vmo_write") | `Write` | `0x08` |
| 建立映射 | `Map`，还要看映射参数和目标区域权限 | `0x20` |
| 查询 VMO 大小 | `GetProperty` | `0x40` |

例如只保留 `Read` 时，`0x04 & 0x40 = 0`。即使对象仍然存在，查询大小也会被拒绝。这里要分清**对某个对象的权限**和**某个虚拟页的读写权限**。前者由对象操作路径检查，后者在 CPU 访问内存时由 MMU 检查。

### 2.2 关闭副本，原句柄为什么应该还能用？

看 [remove_vmo](../../src/syscall/syscall.rs#L3317 "fn:remove_vmo") 的顺序。它先[统计指向同一对象的句柄引用](../../src/syscall/syscall.rs#L2579 "fn:object_reference_count")，再移除当前句柄。如果还有别的引用，便直接返回成功。只剩最后一份时，才走移除 VMO 记录和释放页帧的分支。

再看 Channel 的**转移**。本例收发端位于同一进程，[transfer_within](../../src/syscall/handle_namespace.rs#L52 "fn:transfer_within") 在[提交转移](../../src/syscall/handle_namespace_logic_shared.rs#L375 "line:macro_rules! smros_hns_transfer_commit_body {")时先放入新槽，再清掉旧槽并更新代数。接收者拿到新句柄，发送者保存的旧整数不会自动更新。这条差异正好解释上一课的失败。

<a id="failure"></a>

## 3. 第十课的 step=20 为什么失败？

**以下是修复前的实验。** 后面的[修复说明](#identity-fix)对照当前源码。 追踪发现，两条创建路径分配了相同的内部对象编号，发布 Event 时沿用了仍在使用的 VMO 句柄。下面是[实验 A](#trace)在一次全新启动中的结果。

| 顺序 | 原程序执行的操作 | 观察到的值 |
| --- | --- | --- |
| 1 | 创建 VMO | 内部编号 `0x80000000`，类型 1，用户句柄 `0x40000400` |
| 2 | 复制并关闭副本 | 副本 `0x40000401`，关闭返回 0 |
| 3 | 创建 Channel | 两端为 `0x40000801`、`0x40000402` |
| 4 | 创建 Event | 内部编号 `0x80000000`，类型 5，返回的用户句柄又是 `0x40000400` |
| 5 | 将变量 `ev` 中的句柄随消息发出，再接收 | 发出 `0x40000400`，收到 `0x40000403` |
| 6 | 关闭接收的句柄和两个 Channel 端点 | 三次关闭均返回 0 |
| 7 | 按变量 `vmo` 保存的旧值关闭最初的 VMO | `0x40000400` 返回 `-14`，即 `ErrNotFound` |

第 3 步是槽 1 正常复用，代数已改变。**第 4 步才是异常之处**。槽 0 的原句柄还没有关闭，却给另一种对象返回了完全相同的值。

### 3.1 两个相同的编号从哪里来？

- **VMO。** [vmo_publish](../../src/syscall/syscall.rs#L13979 "fn:vmo_publish") 经 [insert_owned_process_handle](../../src/syscall/syscall.rs#L2372 "fn:insert_owned_process_handle") 分配 KOID。计数器从 [KOID_FIRST](../../src/kernel_objects/cap_logic_shared.rs#L9 "const:KOID_FIRST") 开始，旧版 `object_key_for_koid` 取其 32 位值作为对象编号。本次两个值都是 `0x80000000`。
- **Event。** [sys_event_create](../../src/syscall/syscall.rs#L16966 "fn:sys_event_create") 走[兼容对象表](../../src/kernel_objects/compat.rs#L93 "fn:create_with_options_and_rights")，旧表有自己的分配计数器，`COMPAT_HANDLE_START` 也是 `0x80000000`。

旧版发布函数先查当前进程是否已有该内部编号的句柄。这里调用的 [encoded_handle_for_object](../../src/syscall/handle_namespace.rs#L162 "fn:encoded_handle_for_object") 按对象编号匹配，没有区分这两个来源和类型。匹配后直接返回已有句柄，本次没有为 Event 单独分配槽位。

### 3.2 为什么直到最后才报错？

样例在第 4 步只检查创建操作是否返回错误。得到一个看起来有效的整数后，它把该整数发给 Channel。此时 `ev` 和 `vmo` 保存着相同的值。转移成功后，原槽已经失效。第 20 个检查点再次把旧值交给 [sys_handle_close](../../src/syscall/syscall.rs#L16508 "fn:sys_handle_close")，最终走到 `ErrNotFound`。

所以应当往前找**第一次出现异常的返回值**。本次证据来自默认镜像全新启动时的寄存器记录和对应源码。若其他程序先分配过对象，两套计数器的位置可能变化。要重现这段行为，使用本课记录的旧镜像和配套 ELF。

<a id="identity-fix"></a>

### 3.3 修复后怎样检查两个对象独立？

VMO、Event、Socket、FIFO、Port 和 Channel 的端点现在都向[同一个计数器](../../src/kernel_objects/cap_ids.rs#L8 "fn:alloc_object_key")申请编号。假设没有其他分配穿插，先建 VMO 再建 Event 会得到相邻的两个编号。交换创建顺序，先拿到较小编号的对象也会交换。进程对外使用的句柄仍编码槽号和代数。

[分配步骤](../../src/kernel_objects/cap_ids.rs#L12 "fn:take_object_key")只有在原子更新成功后才返回旧值。两个核读到同一个旧值时，只有一个核能用这个旧值更新成功。编号耗尽时返回失败，创建中途失败也不回退计数器。[发布函数](../../src/syscall/syscall.rs#L2492 "fn:publish_encoded_object")若在当前进程发现同一编号已存在，拒绝重复发布。请求复制已有句柄仍走权限检查和能力派生路径。

用含本次改动的新镜像运行下面两条命令。第一条在冷启动后直接运行原用例，第二条比较压力测试前后的资源计数。

```bash
python3 scripts/qemu_regression.py --case zx-first
python3 scripts/check-object-identity.py
```

- 第一个程序交替使用两种创建顺序。转移 Event 后，原句柄必须失效，接收方能观察之前设置的信号。关闭接收句柄后，VMO 大小仍应为 8192，原句柄应能正常关闭。
- [跨进程测试](../../src/syscall/syscall.rs#L4955 "fn:security_probe_channel_transfer_dup")用两张进程句柄表，主动提交一个与 VMO 同号的 Event。随后转移一个独立的 Event，检查接收方权限、发送方槽位复用和旧句柄失效。
- [资源检查脚本](../../scripts/check-object-identity.py)运行两次 64 轮对象测试，再用 `sched place rr` 让 8 个线程连续 100 轮竞争关闭。每轮只能成功一次。`cpus_mask=15` 表示在关闭前采样时，整个测试覆盖了 CPU 0 到 3。两端的 `cap audit` 比较活跃能力、句柄槽、VMO、Event、Channel 和信号记录数量。空闲槽可留在池中，计数器也会前进。这个检查不能证明整个内核都没有泄漏。

以下 GDB 地址与返回值均保留原实验版本。复测新镜像时请用配套 ELF 重新定位断点。

<a id="vmar"></a>

## 4. VMO 管内容，VMAR 管地址

前面的程序已经可以用 `sys_vmo_read` 和 `sys_vmo_write` 读写内容，为什么还需要 VMAR？想想两种表达方式。

- **按对象读写。** 给出 VMO 句柄、对象内偏移和字节数，让内核完成读写。
- **按虚拟地址访问。** 先决定把 VMO 的哪一段放到哪块虚拟地址范围。要让 CPU 直接读写这段地址，还需要对应的页表映射。

### 4.1 VMO 里面有什么？

[Virtual Memory Object](../../src/kernel_objects/vmo.rs#L20 "struct:Vmo") 描述一段内存。`size` 是字节数，`page_count` 是页数，`pfns` 记录物理页帧信息，`resizable` 表示大小是否可调整。

本例 [sys_vmo_create](../../src/syscall/syscall.rs#L14009 "fn:sys_vmo_create") 的 `options = 1` 选择可调整大小的普通分页 VMO。[new_paged](../../src/kernel_objects/vmo.rs#L160 "fn:new_paged") 会分配页帧，也会建立一份清零的 `data` 缓冲区。当前 [Vmo::write](../../src/kernel_objects/vmo.rs#L377 "fn:write") 和 [Vmo::read](../../src/kernel_objects/vmo.rs#L364 "fn:read") 通过这份软件缓冲区读写内容。仅凭写入后能读回，无法断定用户程序能通过某个虚拟地址看到同样的内容。

### 4.2 VMAR 怎样描述一段映射？

[Virtual Memory Address Region](../../src/kernel_objects/vmar.rs#L32 "struct:Vmar") 保存区域基址、大小、映射列表以及父子关系。看其中的 [VmarMapping](../../src/kernel_objects/vmar.rs#L16 "struct:VmarMapping")，一条记录把地址范围和对象内范围联系起来。

| 字段 | 含义 | 实验 C 的第一次映射 |
| --- | --- | --- |
| `vaddr` | 起始虚拟地址 | `0x70000000` |
| `size` | 映射长度 | `0x1000`，一页 |
| `vmo_handle` | 内容来自哪个 VMO | `0x1001` |
| `vmo_offset` | 从对象内何处开始 | 0 |
| `mmu_flags` | 映射允许的访问 | 初始可读写，随后改为只读 |

[sys_vmar_map](../../src/syscall/syscall.rs#L14485 "fn:sys_vmar_map") 需要同时核对两个句柄。假设申请可读写映射，VMO 一侧要求 `Map | Read | Write`，VMAR 一侧要求 `Map` 和 `OpChildren`。还要检查偏移、页对齐和范围。第 2 节只保留 `Read` 的副本连 `Map` 都没有，不能用于这项操作。

[map_ext](../../src/kernel_objects/vmar.rs#L142 "fn:map_ext") 最终调用 [map](../../src/kernel_objects/vmar.rs#L99 "fn:map")，选取可用范围，追加映射记录并排序。**这条路径记录了虚拟地址布局。** 在这段实现中没有看到第七课那样更新 ARM64 页表项的步骤，所以实验 C 只检查返回的地址和映射操作结果，不直接解引用这些地址。

### 4.3 同一段内容可以登记在两个位置吗？

[Shell 测试](../../src/user_level/services/user_shell.rs#L1009 "fn:cmd_test_syscall") 在根 VMAR 中映射 VMO 的第一页，又[分配子 VMAR](../../src/syscall/syscall.rs#L14608 "fn:sys_vmar_allocate")，把同一 VMO 的第一页登记到子区域。两次使用相同的对象和偏移。

```text
根 VMAR  0x1000   [0x70000000, 0x70001000) ──┐
                                             ├──→ VMO 0x1001 的 [0, 4096)
子 VMAR  0x1002   [0x70001000, 0x70002000) ──┘
```

按这两条记录，`0x70000020` 和 `0x70001020` 都对应 VMO 内的偏移 `0x20`。计算方法是 `vmo_offset + (地址 - vaddr)`。如果选择的地址正好等于区间右端，就已经超出该条映射。

这里的 `0x1000`、`0x1001`、`0x1002` 是 Shell 直接调用内核函数时使用的内核句柄。[分配逻辑](../../src/syscall/syscall.rs#L2340 "fn:alloc_object_handle_with_rights") 会区分内核调用与 EL0 系统调用。第 1 节的进程句柄解码公式不适用于这一组编号。

<a id="lab"></a>

## 5. 实验准备

复用[学习首页](README.md)的四核快照环境。本次启动标识为 `c854693-dirty`，审核时 `src/`、`tests/guest/` 的已跟踪文件与基线一致。`n6_zx_smoke.elf` 是生成文件，依赖表登记其 C 源码。先在宿主机仓库根目录核对文件和断点。

```bash
elf=target/aarch64-unknown-none/release/smros
sha256sum kernel8.img "$elf" host_shared/n6_zx_smoke.elf
nm -C "$elf" | grep -E '::(cap_mint_root|publish_created_handle|sys_vmar_map)$'
gdb-multiarch -nx -batch "$elf" -ex 'x/i lower_sync_a64+188'
```

```text
a1d10dd50b5c8add873ee978b7e016a341793b3716e3115f8686dbf7976ef5cd  kernel8.img
a7577b661a71b95ac6479b99cfafdfb6f70167f860ad5f2d5b9b971052319160  target/aarch64-unknown-none/release/smros
12d0b901014c136f430354ace1ec529f85d38f0c75419e05260296db27bffa6c  host_shared/n6_zx_smoke.elf
```

| 断点 | 本次位置 | 用途 |
| --- | --- | --- |
| [cap_mint_root](../../src/kernel_objects/cap.rs#L33 "fn:cap_mint_root") | `0x4020e90c` | 读 VMO 的 KOID、内部编号、类型和权限 |
| [publish_created_handle](../../src/syscall/syscall.rs#L4763 "fn:publish_created_handle") | `0x4022579c` | 读 Event 交给发布函数的内部编号和类型 |
| `sys_vmar_map` | `0x40214494` | 读映射参数和输出地址指针 |
| [lower_sync_a64](../../src/kernel_lowlevel/ARM64/boot.rs#L552 "asm:lower_sync_a64") 加 188 字节 | `str x0, [sp]` | 同时读到旧参数和新的系统调用返回值 |

内核 Rust 函数的寄存器分配和绝对地址可能随构建改变。更换镜像后要重新确认符号位置、反汇编和参数位置。若本地没有客体 ELF，可在客体 `ls /shared` 确认镜像是否已内嵌该程序。

**每轮从新启动开始**，尤其不要在实验 A 前跑其他样例。终端 A 定义首页的 Bash 函数后启动 QEMU。

```bash
run_smros_lesson -S -gdb tcp:127.0.0.1:1234
```

终端 B 打开配套的符号文件。

```bash
gdb-multiarch -nx target/aarch64-unknown-none/release/smros
```

在 B 输入对应实验的 GDB 命令。`commands ... end` 整块输入，用来定义命中时的动作。等块外的 `continue` 让系统启动后，在 A 的 `smros:/>` 提示符下输入该轮的客体命令，再回到 B 继续。每轮结束后在 A 按 **Ctrl+A** 再按 **X** 退出 QEMU。

<a id="trace"></a>

## 6. 实验 A　按时间顺序追踪句柄

终端 A 的客体命令如下。

```text
run /shared/n6_zx_smoke.elf
```

下面的命令只观察原程序。前两个断点按 [ObjectType](../../src/kernel_objects/types.rs#L41 "enum:ObjectType") 过滤 VMO 和 Event。第三个断点读取异常帧。`$r11[8]` 是原来的系统调用号，`$r11[0]` 是原始参数，当前 `$x0` 是返回值。携带一个句柄的 Channel 调用还会打印发送或接收缓冲区里的句柄。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
break *0x4020e90c if $x2 == 1
commands
silent
printf "VMO koid=%#lx object=%#x type=%u rights=%#x\n", $x0, $x1, $x2, $x3
continue
end
break *0x4022579c if $x1 == 5
commands
silent
printf "Event object=%#x type=%u\n", $x0, $x1
continue
end
break *(lower_sync_a64+188) if *(unsigned long *)($sp+64) >= 1000 && *(unsigned long *)($sp+64) < 1096
commands
silent
set $r11 = (unsigned long *)$sp
printf "nr=%lu a0=%#lx a1=%#lx ret=%#lx (%ld)\n", $r11[8], $r11[0], $r11[1], $x0, (long)$x0
if ($r11[8] == 1023 || $r11[8] == 1021) && $r11[5] == 1
printf "handle=%#x\n", *(unsigned int *)$r11[4]
end
continue
end
tbreak *lower_sync_a64 if $x8 == 93
continue
p/d $x0
detach
quit
```

先从输出中找这两行，再找紧跟它们的 `nr=1068` 和 `nr=1053` 的返回值。完整顺序见[第 3 节](#failure)。

```text
VMO koid=0x80000000 object=0x80000000 type=1 rights=0x4090ef
Event object=0x80000000 type=5
```

本次两个创建调用都返回 `0x40000400`。`nr=1008` 的第二个参数同样出现了 `0x80000000`，在那个位置它表示 [RIGHT_SAME_RIGHTS](../../src/kernel_objects/types.rs#L198 "const:RIGHT_SAME_RIGHTS")，与对象编号碰巧相同。区分它们要看调用号和参数位置。

最后一次 `nr=1006` 返回 `-14`。退出系统调用的 `x0` 是 1，串口报告 `ZXSMOKE FAIL step=20`。**本实验复现了测试失败，完整测试没有通过。**

<a id="rights-lab"></a>

## 7. 实验 B　只给副本一项权限

使用与 A 相同的客体命令，做两次独立启动。这里用 GDB 改变本次客体请求的两个寄存器，程序文件保持原样。

1. 在 `HandleDuplicate` 入口改变 `x1`，指定副本的权限。第一轮用 `0x40`，第二轮只把下面的 `set $x1 = 0x40` 改成 `set $x1 = 0x04`。
2. 程序接下来本来要关闭副本。保留 `x0` 中的副本句柄，把这一次调用号从 1006 改成 1071，改为查询大小。这个查询只用第一个参数。
3. 读完返回值就断开 GDB 并结束本次 QEMU。由于替换了原程序的关闭操作，后续样例结果不作为本轮证据。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 1008
continue
info registers x0 x1
set $x1 = 0x40
tbreak *(lower_sync_a64+188)
continue
set $alias11 = $x0
p/x $alias11
tbreak *lower_sync_a64 if $x8 == 1006 && $x0 == $alias11
continue
set $x8 = 1071
tbreak *(lower_sync_a64+188)
continue
p/d *(unsigned long *)($sp+64)
p/d (long)$x0
disconnect
quit
```

两轮创建的副本都是 `0x40000401`，异常帧里保存的调用号都是 1071。第一次结果为 `8192`，第二次为 `-12`。`Read` 和 `GetProperty` 的作用由此区分开来。这个实验只查询大小，读取内容需要什么权限可对照 [require_process_object](../../src/syscall/syscall.rs#L2606 "fn:require_process_object") 和 `sys_vmo_read`。

## 8. 实验 C　看同一个 VMO 的两次映射

重新启动，在终端 A 输入 `testsc`。这次跟踪 Shell 直接调用的 `sys_vmar_map`，不经过用户态 `svc`。在本次构建中，`x0` 到 `x5` 依次是 VMAR 句柄、选项、区域偏移、VMO 句柄、对象偏移、长度。`x6` 指向输出变量，`x30` 是返回地址。在函数入口先保存输出指针，再在返回到调用者时读取它。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
break *0x40214494
continue
info registers x0 x1 x2 x3 x4 x5
set $out11 = $x6
tbreak *$x30
continue
x/gx $out11
continue
info registers x0 x1 x2 x3 x4 x5
set $out11 = $x6
tbreak *$x30
continue
x/gx $out11
detach
quit
```

| 调用 | VMAR | [映射选项](../../src/kernel_objects/types.rs#L348 "struct:VmOptions") | VMO | 对象偏移 | 长度 | 输出地址 |
| --- | --- | --- | --- | ---: | ---: | --- |
| 第一次 | `0x1000` | `0x3`，读写 | `0x1001` | 0 | 4096 | `0x70000000` |
| 第二次 | `0x1002` | `0x1`，只读 | `0x1001` | 0 | 4096 | `0x70001000` |

两次之间，测试调用 [sys_vmar_protect](../../src/syscall/syscall.rs#L14580 "fn:sys_vmar_protect") 把根区域里的第一条映射也改成只读。`detach` 后观察串口的 VMO 和 VMAR 段。本次看到下面两条结果后结束了这一轮，只核对内存对象相关步骤。

```text
[TEST] Testing Zircon VMO create/read/write... [OK] VMO handle 0x1001 preserved data
[TEST] Testing VMAR map/protect/allocate/unmap/destroy... [OK] root=0x1000, child=0x1002
```

## 9. 用三个问题自测

1. **把一个句柄整数复制给另一个变量，会得到独立的句柄吗？** 两个变量仍指向同一个槽。要让它们能独立关闭，需要通过内核复制句柄。
2. **句柄代数能避免本次 Event 和 VMO 混在一起吗？** 不能。代数用来识别槽位复用。这里在分配新槽之前，发布逻辑已经把两个内部对象当成了同一个。
3. **两个映射地址不同，是否一定有两份内容？** 不一定。先看对应的 VMO 和对象偏移。若还要确定 CPU 实际访问哪一物理页，就要进一步查当前页表。

**[下一课　文件系统](12-file-system.md)**　每次输入 `run /shared/hello.elf`，路径中的 `/shared` 从哪里来？程序打开文件后拿到的文件描述符和本课的句柄有什么关系？第十二课沿着一次文件读取继续追。
