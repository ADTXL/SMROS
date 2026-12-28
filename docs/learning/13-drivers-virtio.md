---
title: 驱动与 VirtIO
chapter: "13"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: c854693
verified_platform: QEMU 8.2.2 / virt GICv4 / Cortex-A710 / 4 vCPU / 2 GiB / c854693-dirty（文件标识见实验记录）
status: verified
---

# 第 13 课　驱动与 VirtIO

[学习首页](README.md) · [上一课　文件系统](12-file-system.md) · [怎样判断完成](#completion) · [动手复现](#lab)

**FxFS 只想读 56 字节，为什么驱动申请了 512 字节，设备却报告写了 513 字节？** 这三个数字来自同一次开机读盘。把它们分清，就能看懂驱动怎样在文件系统和设备之间传递数据。

| 谁在计数 | 实测长度 | 数的是什么 |
| --- | ---: | --- |
| FxFS | 56 | 文件系统镜像的头部 |
| 块驱动 | 512 | 第 0 个扇区的全部数据 |
| QEMU 的 VirtIO 块设备 | 513 | 写入客体内存的 512 字节数据和 1 字节请求状态 |

上一课里，`hello.elf` 来自内核镜像内嵌的快照。这次把断点提前到 Shell 出现之前。挂载根文件系统时，SMROS 会先查磁盘上有没有可用的 FxFS 镜像。即使磁盘全是零，这次读取也能成功。

## 1. 文件系统要读哪一段？

从 [FxfsState::mount](../../src/user_level/services/fxfs.rs#L791 "fn:mount") 进入 [load_from_block](../../src/user_level/services/fxfs.rs#L1324 "fn:load_from_block")。本课的 128 MiB 磁盘能放两个镜像槽。FxFS 逐个检查，选取有效镜像中 `sequence` 最大的一个。每次先由 [load_image_from_slot](../../src/user_level/services/fxfs.rs#L1145 "fn:load_image_from_slot") 读头部。

<!-- source: src/user_level/services/fxfs.rs -->
```rust
let mut header = [0u8; FXFS_BLOCK_HEADER_LEN as usize];
let slot_offset = fxfs_slot_offset(slot, slot_size);
drivers::block_read_at(slot_offset, &mut header)
    .map_err(|_| FxfsError::StorageUnavailable)?;
if fxfs_header_is_blank(&header) {
    return Ok(None);
}
```

[头部长度](../../src/user_level/services/fxfs.rs#L30 "const:FXFS_BLOCK_HEADER_LEN") 是 56。先用 [fxfs_storage_layout](../../src/user_level/services/fxfs.rs#L499 "fn:fxfs_storage_layout") 算一遍第二个槽的位置，稍后可以拿它核对 GDB 里的扇区号。

```text
磁盘容量      128 × 1024 × 1024 = 134217728 字节 = 262144 个扇区
先留出一块    262144 - 1 = 262143 个扇区
均分后向下取整  floor(262143 / 2) = 131071 个扇区
槽 0 起点     字节偏移 0          → 扇区 0
槽 1 起点     字节偏移 67108352   → 扇区 131071 (0x1ffff)
```

这里有两个不同层次的结果。设备读盘成功，FxFS 拿到全零头部后判断槽为空。两个槽都为空时，`load_from_block` 返回 `NotFound`，`mount` 接着初始化文件系统。若块读取本身失败，上面的 `map_err` 会把错误转换为 `StorageUnavailable`。

## 2. 设备怎么知道去哪儿取请求？

**驱动**把上层的读写要求翻译成具体设备能执行的操作。**VirtIO** 约定虚拟机里的驱动与虚拟设备如何交换请求。本课中，SMROS 运行驱动，QEMU 模拟块设备。双方同时用到两类地址。

| 地址 | 用途 | 这次的例子 |
| --- | --- | --- |
| MMIO，内存映射 I/O | CPU 读写设备寄存器，查询身份、设置队列、发通知 | `0x0a003e00 + 0x50` 是队列通知寄存器 |
| 客体 RAM | 驱动与设备共用的队列和缓冲区 | `0x47d47000` 是队列起点，`0x47d48061` 存放扇区数据 |

开机时，[发现设备](../../src/user_level/drivers/mod.rs#L306 "fn:discover_linux_devices") 会读取 VirtIO MMIO 设备 ID。[attach_virtio](../../src/user_level/drivers/linux.rs#L490 "fn:attach_virtio") 匹配驱动，调用 [virtio_blk_probe](../../src/user_level/drivers/block.rs#L1018 "fn:virtio_blk_probe")。沿着 MMIO 分支读 [bind_at](../../src/user_level/drivers/block.rs#L225 "line:fn bind_at(&mut self, base: usize) -> Result<(), UserDriverError> {")、[finish_bind](../../src/user_level/drivers/block.rs#L280 "fn:finish_bind") 和 [setup_queue](../../src/user_level/drivers/block.rs#L325 "fn:setup_queue")，可以找到三步。

1. 核对设备身份。本次从 MMIO 起点读出的四个 32 位数依次为 `0x74726976`、`1`、`2`、`0x554d4551`，对应 VirtIO 魔数、legacy 接口版本、块设备 ID 和 QEMU 厂商标识。
2. 协商特性，初始化静态变量 `VIRTIO_QUEUE`，选中队列 0。这个版本把队列按 4096 字节对齐，写入页帧号 `QueuePFN`。实验读回 `0x47d47`，乘以 `4096` 正好是 `0x47d47000`。modern 分支分别设置三块区域的地址。
3. 读容量，设置 `DRIVER_OK`。本次容量为 `0x40000` 个扇区，设备状态寄存器为 `7`，即 `ACKNOWLEDGE | DRIVER | DRIVER_OK`。

**和第 7 课的 MMU 有什么关系？** 驱动把指针数值填进队列，设备要能用这些数值访问客体内存。实验 A 会对照 GDB 读出的描述符和 QEMU 按客体物理地址读出的同一项。这段内存的地址数值相同。回看[恒等映射与用户页表](07-mmu-virtual-memory.md)，用户进程里的任意 VA 没有这个保证。移植到其他平台时，还要按平台的 DMA 映射规则取得设备可用的地址。

## 3. 谁准备了 512 字节的缓冲区？

[block_read_at](../../src/user_level/drivers/mod.rs#L519 "fn:block_read_at") 接受字节偏移和输出切片。驱动的 [read_at](../../src/user_level/drivers/block.rs#L538 "line:fn read_at(&mut self, offset: usize, out: &mut [u8]) -> Result<usize, UserDriverError> {") 把偏移拆成扇区号和扇区内偏移。本次偏移为 0，剩余长度 56 小于 `BLOCK_SIZE`，走部分扇区分支。

```text
FxFS 的 header[56]                          0x5a3ebd40
        ↑ CPU 在 submit 成功后复制 data[0..56]
驱动的 VIRTIO_QUEUE.data[0..512]            0x47d48061
        ↑ QEMU 按描述符把扇区内容写到客体 RAM
磁盘扇区 0                                 文件偏移 0..512
```

驱动复用 [VirtioBlockQueue](../../src/user_level/drivers/block.rs#L120 "struct:VirtioBlockQueue") 中的 64 KiB 数组。这一次只用开头的 512 字节。大块对齐读取可以一次传多个扇区，每批最多 64 KiB。这里的两次数据移动要分开看。

- 从磁盘到 `data`，设备根据地址直接访问客体内存。这是客体看到的 DMA 行为，由 QEMU 模拟。
- 从 `data` 到 `header`，CPU 执行 `copy_from_slice`，只复制请求范围。把整个扇区写入 56 字节的数组会越界。

## 4. 一次读请求为什么要用三个描述符？

描述符描述一段内存。看 [VirtqDesc](../../src/user_level/drivers/block.rs#L84 "struct:VirtqDesc") 的字段，每项占 16 字节。

<!-- source: src/user_level/drivers/block.rs -->
```rust
struct VirtqDesc {
    addr: u64,
    len: u32,
    flags: u16,
    next: u16,
}
```

[submit](../../src/user_level/drivers/block.rs#L737 "fn:submit") 把三个描述符串起来。读下面这张表时，始终站在**设备**一侧看读写方向。

| 描述符 | 指向 | 地址 | 长度 | flags | 设备要做什么 |
| --- | --- | --- | ---: | --- | --- |
| `desc[0]` | 请求头 `req` | `0x47d48050` | 16 | `1 = NEXT` | 读取操作类型和扇区号，再去第 1 项 |
| `desc[1]` | 缓冲区 `data` | `0x47d48061` | 512 | `3 = WRITE \| NEXT` | 写入扇区数据，再去第 2 项 |
| `desc[2]` | 请求状态 `status` | `0x47d48060` | 1 | `2 = WRITE` | 写回操作结果，链到此结束 |

**为什么读盘会带 `WRITE`？** CPU 希望读到磁盘数据，所以设备需要向内存写。写盘时方向反过来，设备从内存中取数据，`desc[1].flags` 变为 `1`。请求头始终由设备读取，因此它的 16 字节不计入设备写回的长度。

注意这里有两个“头”。[VirtioBlkReq](../../src/user_level/drivers/block.rs#L113 "struct:VirtioBlkReq") 是驱动写给设备的 16 字节指令，本次 `request_type=0`、`reserved=0`、`sector=0`。FxFS 的 56 字节头部保存在磁盘上，只有文件系统会解读它。

<a id="completion"></a>

## 5. 设备和 CPU 怎样互相通知？

队列由三部分组成。描述符表说明数据在哪儿，`avail` 环列出驱动提交的请求，`used` 环列出设备完成的请求。**每提交一条链，`avail.idx` 增加 1**。即使用了三个描述符，这也只算一次提交。

```text
驱动                                           设备
填好 desc[0] → desc[1] → desc[2]
把链头编号 0 写进 avail.ring[0]
更新 avail.idx 为 1
写 QueueNotify，指定队列 0  ─────────────────→  取出链头，按 next 访问三段内存
                                               写数据，写请求状态
                                               写 used.ring[0] = { id: 0, len: 513 }
发现 used.idx 从 0 变为 1  ←─────────────────  更新 used.idx 为 1
确认中断状态，检查请求状态
把前 56 字节交给 FxFS
```

### 驱动怎么发布请求？

<!-- source: src/user_level/drivers/block.rs -->
```rust
let slot = (VIRTIO_QUEUE.avail.idx % VIRTIO_QUEUE_SIZE) as usize;
VIRTIO_QUEUE.avail.ring[slot] = 0;
memory_barrier();
VIRTIO_QUEUE.avail.idx = VIRTIO_QUEUE.avail.idx.wrapping_add(1);
memory_barrier();
let start_used = core::ptr::read_volatile(&raw const VIRTIO_QUEUE.used.idx);
self.notify_queue(0);
```

这里有三个容易混淆的 `0`。`ring[0]` 的下标表示环里的第一个位置，里面的值 `0` 指向 `desc[0]`，而 [notify_queue(0)](../../src/user_level/drivers/block.rs#L469 "fn:notify_queue") 写入的是队列号。第二次提交时换成 `ring[1]`，链头编号和队列号都还是 0。

两道 [memory_barrier](../../src/user_level/drivers/block.rs#L986 "fn:memory_barrier") 在 [ARM64 上执行 dsb sy](../../src/kernel_lowlevel/ARM64/cpu.rs#L180 "fn:mmio_barrier")。第一道保证先填好描述符和环项，再发布新索引。第二道让发布先于通知。否则设备看到新索引时，可能还会读到上一条请求的地址或长度。

### 设备完成后，CPU 一定要等中断吗？

本次路径靠**轮询**。`submit` 在通知前记下 `start_used`，循环用 `read_volatile` 重新读 `used.idx`。分三种情况看。

| 观察结果 | 驱动动作 |
| --- | --- |
| 索引没变，仍可等待 | 调用 [yield_now](../../src/kernel_objects/scheduler.rs#L2814 "fn:yield_now") 给其他线程运行机会，再检查 |
| 索引没变，达到 4096 次等待上限或 5 秒[截止时间](../../src/user_level/drivers/driver_logic.rs#L47 "fn:virtio_completion_timed_out") | 返回 `Timeout`，不保证一定等满 5 秒 |
| 索引变了 | 更新 `last_used_idx`，执行 [ack_interrupt](../../src/user_level/drivers/block.rs#L485 "fn:ack_interrupt")，读取请求状态字节。`0` 表示成功，其他值返回 `Io` |

[第 4 课](04-irq-preemption.md)里，CPU 进入中断处理函数后执行抢占逻辑。这里先看到 `used.idx` 改变，才去读中断状态寄存器并写回确认。实验 A 的寄存器值 `1` 说明有待确认的通知，不能由此断定 CPU 已进入 IRQ 处理函数。

**队列有 8 项，就能同时处理 8 笔读盘吗？** 看实现，每次 `submit` 都复用同一份请求头、状态字节和描述符 `0、1、2`。这条同步路径假定同一时刻只有一个在途请求，看到索引变化就检查共享状态，代码没有按 `used.ring[].id` 分发结果。若要支持并发，需要分别管理各请求的缓冲区和描述符生命周期，还要把完成项交给对应的等待者。

<a id="lab"></a>

## 6. 实验准备与记录

两轮都从[学习首页](README.md)的四核 QEMU 冷启动，保留 `snapshot=on`。本次使用已有镜像，串口显示 `smros_commit=c854693-dirty`，核对时 `src/` 与 `c854693` 一致。宿主机在 SMROS 根目录执行以下命令。

```bash
elf=target/aarch64-unknown-none/release/smros
sha256sum kernel8.img "$elf" target/learning/fxfs.img
nm -C "$elf" | grep -E 'block::(QemuVirtBlockDriver>::submit|VIRTIO_QUEUE|ACTIVE_VIRTIO_MMIO_BASE)|::drivers::block_read_at$'
```

```text
a1d10dd50b5c8add873ee978b7e016a341793b3716e3115f8686dbf7976ef5cd  kernel8.img
a7577b661a71b95ac6479b99cfafdfb6f70167f860ad5f2d5b9b971052319160  target/aarch64-unknown-none/release/smros
254bcc3fc4f27172636df4bf32de9f107f620d559b20d760197e452b97453917  target/learning/fxfs.img
```

磁盘是 128 MiB 全零文件。快照保留底盘原有内容，已有有效镜像时读取顺序可能不同。想从空盘复现，可以用 `mktemp` 创建独立文件，再用 `truncate -s 128M` 设置**新文件**大小，替换启动函数里的磁盘路径。保留自己的数据盘。

| 本次地址 | 含义 |
| --- | --- |
| `0x4027b164` | `drivers::block_read_at` 入口 |
| `0x40274d18` | `QemuVirtBlockDriver::submit` 入口 |
| `0x40274e04` | `str wzr, [x8, #80]` 即将写 `QueueNotify` |
| `0x40274e9c` | `str w9, [x8, #100]` 即将写 `InterruptACK` |
| `0x47d47000`、`0x47d59000` | `VIRTIO_QUEUE` 与保存当前 MMIO 基址的变量 |

**换了构建先重新定位。** 用 `nm` 找函数和静态变量，在 GDB 用 `x/110i` 加本机 `submit` 入口地址，找 MMIO 分支中偏移 `0x50` 和 `0x64` 的写操作。根据实际反汇编调整断点、寄存器和结构体偏移。本实验只覆盖 legacy MMIO。

每轮在终端一加载首页的 Bash 函数定义后，用下面的命令让客体停在开机前。若已在运行，先用 `Ctrl+A` 后按 `x` 退出。

```bash
run_smros_lesson -S -gdb tcp:127.0.0.1:1234
```

终端二启动 GDB，粘贴对应实验的完整命令。`detach` 后客体继续启动，在串口输入 `mount` 可看到 `fxfs on / type fxfs (block-backed, synced)`。两轮之间退出并重新启动 QEMU。

```bash
gdb-multiarch -nx target/aarch64-unknown-none/release/smros
```

## 7. 实验 A　跟着一次读请求走到返回

先记住 `x/4wx` 读取四个 32 位数，`x/2hx` 读取两个 16 位数。`avail` 和 `used` 的头两个字段依次是 `flags`、`idx`。先预测第一次通知前两边的 `idx` 各是多少。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *0x4027b164
continue
info registers x0 x1 x2 x30 cpsr
set $out13 = $x1
set $back13 = $x30
set $queue13 = 0x47d47000
set $avail13 = $queue13 + 0x80
set $used13 = $queue13 + 0x1000
set $mmio13 = *(unsigned long *)0x47d59000
p/x $mmio13
x/4wx $mmio13
x/wx $mmio13+0x40
x/wx $mmio13+0x70
x/2wx $mmio13+0x100
tbreak *0x40274e04
continue
x/i $pc
info registers x8
x/12wx $queue13
monitor xp /4wx 0x47d47010
set $req13 = *(unsigned long *)$queue13
set $data13 = *(unsigned long *)($queue13+16)
set $stat13 = *(unsigned long *)($queue13+32)
x/4wx $req13
x/bx $stat13
x/4hx $avail13
x/2hx $used13
tbreak *0x40274e9c
continue
info registers w9
x/2hx $used13
x/2wx $used13+4
x/bx $stat13
x/8bx $data13
tbreak *$back13
continue
x/8bx $out13
tbreak *0x40274e04
continue
x/4wx $req13
x/4hx $avail13
x/2hx $used13
detach
quit
```

### 对照五个停点

| 停点 | 这次看到的值 | 如何理解 |
| --- | --- | --- |
| 第一次 `block_read_at` | `x0=0`、`x1=0x5a3ebd40`、`x2=0x38` | 偏移 0，接收地址在 `x1`，长度 56。`cpsr & 0xf = 5` 表示 EL1h，源码目录名 `user_level` 无法说明当前特权级 |
| 第一次通知前 | `avail.idx=1`、`used.idx=0`、`status=0xff` | 驱动已发布，状态还是驱动填入的初值 |
| 确认中断前 | `w9=1`、`used.idx=1`、`id=0`、`len=0x201`、`status=0` | 链头 0 已完成，设备写回 513 字节，请求成功 |
| 回到 `0x40246ee8` | GDB 显示 `FxfsState::mount`，输出前 8 字节全零 | 回到了文件系统。仅凭全零无法证明发生过传输，要结合前面的索引和状态变化 |
| 第二次通知前 | `sector=0x1ffff`、`avail.idx=2`、`used.idx=1` | 开始检查第二个镜像槽，和第 1 节计算一致 |

### 亲手解码一行内存

在第一次通知前，`x/12wx` 的第二行和 `monitor xp` 按客体物理地址读出的内容相同。

```text
0x47d47010:  0x47d48061  0x00000000  0x00000200  0x00020003
```

按小端顺序，前两个字组成 64 位地址 `0x47d48061`。第三个字是长度 `0x200 = 512`。最后一个字的低 16 位 `3` 是 `flags`，高 16 位 `2` 是 `next`。沿着 `next` 看第三行，就能找到那多出的 1 字节。

## 8. 实验 B　只改 56 字节，为什么写之前还要读？

重新启动一次。下面按 `avail.idx` 记录每次发布，同一索引只打印一次。在首次 `FLUSH` 或索引达到 12 时结束跟踪。`next` 是第 0 项的后继，`len` 和 `flags` 属于第 1 项。写盘时额外打印数据的前四个字节。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
set $queue13 = 0x47d47000
set $prev13 = -1
break *0x40274e04
commands
silent
set $idx13 = *(unsigned short *)($queue13+130)
set $req13 = *(unsigned long *)$queue13
set $type13 = *(unsigned int *)$req13
if $idx13 != $prev13
  set $prev13 = $idx13
  printf "idx=%u type=%u sector=%lu next=%u", $idx13, $type13, *(unsigned long *)($req13+8), *(unsigned short *)($queue13+14)
  if $type13 != 4
    printf " len=%u flags=%u", *(unsigned int *)($queue13+24), *(unsigned short *)($queue13+28)
  end
  if $type13 == 1
    set $data13 = *(unsigned long *)($queue13+16)
    printf " data=%08x", *(unsigned int *)$data13
  end
  printf "\n"
end
if $type13 != 4 && $idx13 < 12
  continue
end
end
continue
detach
quit
```

```text
idx=1 type=0 sector=0 next=1 len=512 flags=3
idx=2 type=0 sector=131071 next=1 len=512 flags=3
idx=3 type=1 sector=131071 next=1 len=5120 flags=1 data=00000000
idx=4 type=0 sector=131081 next=1 len=512 flags=3
idx=5 type=1 sector=131081 next=1 len=512 flags=1 data=00000000
idx=6 type=0 sector=131071 next=1 len=512 flags=3
idx=7 type=1 sector=131071 next=1 len=512 flags=1 data=53465846
idx=8 type=4 sector=0 next=2
```

顺着 [sync_to_block](../../src/user_level/services/fxfs.rs#L1114 "fn:sync_to_block") 读，先看 `idx=3` 和 `idx=7`。它们都写扇区 131071，开头的四个字节却变了。

- `1、2` 检查两个槽。新建文件系统时 `active_slot=0`，第一次保存选槽 1。
- `3` 先用零占住头部位置，随正文写入 10 个完整扇区。`4、5` 在第 11 个扇区处理不足一扇区的尾部。
- `6、7` 回到槽 1 起点。[write_at](../../src/user_level/drivers/block.rs#L593 "line:fn write_at(&mut self, offset: usize, data: &[u8]) -> Result<usize, UserDriverError> {") 先读出整扇区，只替换开头 56 字节，再写回 512 字节。这样后面已经写好的 456 字节正文就保留下来。`0x53465846` 在小端内存里是 `46 58 46 53`，即 [FxFS 魔数](../../src/user_level/services/fxfs.rs#L28 "const:FXFS_BLOCK_MAGIC") `FXFS`。
- `8` 发出 [FLUSH](../../src/user_level/drivers/block.rs#L722 "line:fn flush(&mut self) -> Result<(), UserDriverError> {")。这条请求没有数据段，`desc[0].next=2`，直接跳到状态字节。这里 `sector=0` 不代表改写第 0 扇区。

这个断点记录的是提交动作。`FLUSH` 只在协商支持时发送，未支持时本实现执行内存屏障。实验采用快照，退出后底盘哈希保持不变，不能据此验证断电持久性。

## 9. 用三个问题自测

1. **从字节偏移 500 开始读 56 字节，要读几次盘？** 两次。先取扇区 0 的最后 12 字节，再取扇区 1 的前 44 字节。
2. **看到 `used.idx` 变了就能把数据交给 FxFS 吗？** 还要检查状态字节。操作已完成和操作成功是两个判断。
3. **第 9 次提交会写到 `avail.ring[8]` 吗？** 提交前 `idx=8`，`8 % 8 = 0`，复用第 0 项。发布后 `idx=9`，环下标和累计索引各有用途。

**[下一课　虚拟化对照](14-virtualization.md)**　这次从客体看到了 QEMU 提供的设备。第十四课换到虚拟机管理者的角度，对照线程切换和 vCPU 切换，看看还需要保存哪些寄存器和地址转换状态。
