---
title: 文件系统
chapter: "12"
architecture: AArch64
last_reviewed_commit: c854693
last_verified_commit: c854693
verified_platform: QEMU 8.2.2 / virt GICv4 / Cortex-A710 / 4 vCPU / 2 GiB / c854693-dirty（文件标识见实验记录）
status: verified
---

# 第 12 课　文件系统

[学习首页](README.md) · [上一课　内核对象与权限](11-kernel-objects.md) · [文件描述符](#fd) · [动手复现](#lab)

**输入 `run /shared/hello.elf` 后，程序的字节从哪里来？** 本次运行中，内核从镜像内嵌的 `SMROS_HS_BLOB` 取出 70,312 字节。GDB 逐字节比较了这段数据和交给 ELF 解析器的缓冲区，两者完全相同。缓冲区的 SHA-256 也和宿主机的 `host_shared/hello.elf` 一致。

接着出现了一个容易看错的现象。跟踪用户程序的 `openat` 和 `read`，能看到它打开 `libc.so.6`，却看不到它打开 `hello.elf`。要解释这个现象，先把启动过程分成三段。

| 谁在执行 | 打开或读取什么 | 走哪条路径 |
| --- | --- | --- |
| Shell 处理 `run` | `/shared/hello.elf` | 直接调用 FxFS，读取并解析 ELF |
| 内核启动线程 | 再读主程序，并读 `/shared/lib/ld-linux-aarch64.so.1` | 准备用户地址空间，进入动态加载器 |
| 用户态动态加载器 | 找到并打开 `/shared/lib/libc.so.6` | 经 `svc` 请求 `openat`、`read`、`mmap`、`close` |

[实验 A](#snapshot) 追前两段，[实验 B](#read) 追第三段。最后用[实验 C](#seek)检查文件读到了哪里。

## 1. 先在 Shell 里找文件

按照[学习首页](README.md)启动四核快照环境。在客体 Shell 里逐行输入下面的命令。

```text
mount
ls /shared/hello.elf
cat /config/build-info/product
run /shared/hello.elf
```

本次输出节选如下。

```text
fxfs on / type fxfs (block-backed, synced)
host_shared on /shared type fxfs.snapshot+overlay (FxFS-local)
file  70312 bytes  /shared/hello.elf
SMROS-Fuchsia-minimal
run: /shared/hello.elf
  type: dynamic PIE
  interpreter: /lib/ld-linux-aarch64.so.1 -> /shared/lib/ld-linux-aarch64.so.1
  needed:
    libc.so.6 -> /shared/lib/libc.so.6
Hello, World!
  exit code: 0 (success)
```

[这里的 FxFS](../../src/user_level/services/fxfs.rs#L655 "struct:FxfsState") 是 SMROS 自己实现的简化对象存储。它维护目录项、文件对象、属性和日志，能将文件系统状态保存到虚拟块设备。`mount` 输出中的两行描述了不同层次。

- 根文件系统这次使用了虚拟块设备。`block-backed` 说明它有块设备作为后端，不能据此推断每次读取都发出了磁盘请求。
- `/shared` 使用构建时的文件快照和客体本地修改。程序启动后在宿主机改文件，运行中的客体不会自动看到这些修改。

还要区分两种“快照”。`/shared` 的快照决定初始文件内容从哪里来。学习首页里 QEMU 的 `snapshot=on` 决定这次运行的磁盘写入在退出时被丢弃。二者作用不同。

## 2. /shared 怎样从构建目录变成客体目录？

### 2.1 构建时把文件带进镜像

[build.rs 收集文件](../../build.rs#L61 "fn:collect_snapshot")，再由 [emit_host_share](../../build.rs#L1350 "fn:emit_host_share") 把文件打包成目标文件和静态库，并生成 `host_share.rs`。其中 [write_blob_object](../../build.rs#L920 "fn:write_blob_object") 定义符号 `SMROS_HS_BLOB`。[客体模块](../../src/user_level/services/host_share.rs#L7 "line:include!(concat!(env!(&quot;OUT_DIR&quot;), &quot;/host_share.rs&quot;));") 引入生成的代码，FxFS 可以按相对路径找到内嵌数据。

```text
宿主机 host_shared/hello.elf
            │ 构建时收集
            ▼
内核镜像 SMROS_HS_BLOB 中的一段字节
            │ 客体启动，建立目录项和文件元数据
            ▼
客体路径 /shared/hello.elf
```

如果想把修改过的宿主机程序带进客体，要更新镜像并重新启动，还要留意已有的本地修改。[mount share](../../src/user_level/services/user_shell.rs#L10913 "fn:cmd_mount") 能用当前镜像里的内容补齐缺失项，不能从宿主机实时下载新版文件。

### 2.2 挂载时先建立目录项

[FxfsState::mount](../../src/user_level/services/fxfs.rs#L791 "fn:mount") 在块设备可用时尝试[载入已有镜像](../../src/user_level/services/fxfs.rs#L1324 "fn:load_from_block")。首次建立文件系统时会创建 `/data`、`/config` 和 `/shared` 等目录。两条路径都会处理内嵌文件。

看[安装快照文件](../../src/user_level/services/fxfs.rs#L1976 "fn:install_host_share_without_persist")时最关键的几行。安装逻辑先跳过已记录删除的路径和已经存在的文件，再为新文件做下面的事。

<!-- source: src/user_level/services/fxfs.rs -->
```rust
let (parent_id, name) = self.parent_and_name(path.as_str())?;
let object_id = self.create_object(parent_id, name, FxfsNodeKind::File, &[])?;
if let Some(index) = self.find_object_index(object_id) {
    self.objects[index].attrs.size = file.data.len();
}
```

`&[]` 是空切片，`attrs.size` 却设成了内嵌文件的长度。于是 `ls` 可以显示 70,312 字节，而文件对象自身的 `data` 仍为空。这样就能省掉挂载时给每个内嵌文件再复制一份完整内容的开销。

### 2.3 读到这里，先猜一猜

如果 `data` 为空，`read` 会立刻返回 0 吗？要看它有没有另一个数据来源。

[读取分支](../../src/user_level/services/fxfs.rs#L2155 "fn:cursor_read_from_index") 先检查对象自己的 `data`。有内容就从中复制。为空时，尝试用[对象编号查找快照](../../src/user_level/services/fxfs.rs#L1410 "fn:host_share_snapshot_for_object")，还原相对路径、检查删除记录，再从[内嵌文件表](../../src/user_level/services/fxfs.rs#L615 "fn:fxfs_host_share_file_data")取数据。找不到快照才退回空数据。文件大小、文件内容的来源、已经读到的位置，是三个独立的问题。

## 3. 内核怎样找到 hello.elf？

### 3.1 路径逐级解析

先看两个数据结构。[目录项](../../src/user_level/services/fxfs.rs#L177 "struct:FxfsDirectoryEntry") 记录“在哪个目录下、叫什么、对应哪个对象”。[文件对象](../../src/user_level/services/fxfs.rs#L169 "struct:FxfsObject") 保存编号、类型、内容和属性。

<!-- source: src/user_level/services/fxfs.rs -->
```rust
struct FxfsDirectoryEntry {
    parent_id: u64,
    name: String,
    object_id: u64,
}
```

[resolve_object_id](../../src/user_level/services/fxfs.rs#L1466 "fn:resolve_object_id") 从[根对象 1](../../src/user_level/services/fxfs.rs#L19 "const:FXFS_ROOT_OBJECT_ID") 开始，按斜杠拆开绝对路径。每走一步都检查当前位置是否为目录，再用父目录编号和名字[查找子对象](../../src/user_level/services/fxfs.rs#L1418 "fn:child_object_id")。

```text
(根目录编号 1, "shared")        → shared 目录的对象编号
(shared 目录编号, "hello.elf")  → hello.elf 的对象编号，本次是 56
```

因此 `/shared/hello.elf` 和 `/data/hello.elf` 可以同名。查找时用的是父目录和文件名的组合。中间一层是普通文件时会返回 `NotDirectory`，找不到相应目录项时会返回 `NotFound`。

### 3.2 为什么读了两次主程序？

[cmd_run](../../src/user_level/services/user_shell.rs#L10492 "fn:cmd_run") 先调用 [resolve_run_path](../../src/user_level/services/user_shell.rs#L10007 "fn:resolve_run_path") 处理路径。输入 `run hello.elf` 时，它先找当前目录，如果找不到且参数中没有斜杠，再尝试 `/shared`。这是 Shell 提供的查找规则。

随后出现两次对主程序的完整读取请求。

1. [elf::load_from_fxfs](../../src/user_level/services/elf.rs#L425 "fn:load_from_fxfs") 查询文件大小、分配缓冲区、读取并解析 ELF。Shell 据此打印入口、解释器和依赖库等信息。
2. [prepare_dynamic_loader](../../src/user_level/services/run_elf.rs#L502 "fn:prepare_dynamic_loader") 在启动线程中用 [read_fxfs_file](../../src/user_level/services/run_elf.rs#L551 "fn:read_fxfs_file") 再读主程序和解释器，随后把它们的加载段映射到用户空间。

这两次都通过内核函数直接调用 FxFS。只在 `lower_sync_a64` 的系统调用入口打断点，会错过它们。实验 A 在 FxFS 层打断点，能看见两次请求来自不同的调用者。

<a id="fd"></a>

## 4. 用户态打开文件后，fd 到底指向什么？

### 4.1 第一次 openat 为什么报错？

用户态动态加载器要找到 `libc.so.6`。本次程序使用[启动器设置的默认库搜索路径](../../src/user_level/services/run_elf.rs#L30 "const:RUN_ELF_DEFAULT_LD_LIBRARY_PATH")。下面是实测的前两次尝试。

| `openat` 的路径参数 | 返回值 | 发生了什么 |
| --- | ---: | --- |
| `/shared/posixtest/lib/libc.so.6` | -2 | `ENOENT`，此候选路径没有找到文件 |
| `/shared/lib/libc.so.6` | 4 | 成功，获得文件描述符 4 |

两个调用都是 `dirfd = -100`（`AT_FDCWD`），路径本身是绝对路径。标志 `0x80000` 含 [O_CLOEXEC](../../src/syscall/syscall.rs#L670 "const:LINUX_O_CLOEXEC")，访问模式为只读。加载器在一个目录找不到就继续尝试下一个。因此排查启动失败时，还要看后续候选路径有没有成功。

本次 [sys_openat](../../src/syscall/syscall.rs#L10173 "fn:sys_openat") 校验参数，从用户空间[复制路径字符串](../../src/syscall/syscall.rs#L5978 "fn:linux_user_cstr")，为已有的普通文件[准备 FxFS 游标](../../src/syscall/syscall.rs#L6154 "fn:linux_prepare_fxfs_cursor")，建立兼容对象和描述符，最后把 fd 返回用户态。这里讲的是实测的绝对路径，不据此推断所有相对路径和 `dirfd` 组合都与 Linux 一致。

### 4.2 三种编号分别是什么？

[第十一课](11-kernel-objects.md)讲过对象句柄。这里又出现文件描述符和 FxFS 对象编号。沿当前进程的一次 `read(4, buf, 832)` 往下查，能看清各自的用途。

```text
当前进程的 fd = 4
    ↓  在描述符表找到 description_id
打开文件描述，记录 handle、状态标志、偏移和引用数
    ↓  用内部 handle 找 LinuxFxfsFileRecord
文件记录，包含路径和 FxfsCursor
    ↓  游标内有 object_id = 58、offset = 0
FxFS 中的 libc.so.6 文件对象
```

| 结构 | 保存的内容 | 为什么要单独保存 |
| --- | --- | --- |
| [LinuxDescriptorEntry](../../src/syscall/linux_process_memory_logic_shared.rs#L429 "struct:LinuxDescriptorEntry") | `fd`、`description_id`、`close_on_exec` | 每个进程按自己的 fd 查表，关闭标志属于单个描述符 |
| [LinuxOpenDescription](../../src/syscall/linux_process_memory_logic_shared.rs#L445 "struct:LinuxOpenDescription") | `handle`、对象类型、状态标志、位置、引用数 | 多个描述符可以引用同一次打开 |
| [LinuxFxfsFileRecord](../../src/syscall/syscall.rs#L1034 "struct:LinuxFxfsFileRecord") | `handle`、路径和游标 | 把兼容对象和实际的 FxFS 文件关联起来 |
| [FxfsCursor](../../src/user_level/services/fxfs.rs#L265 "struct:FxfsCursor") | `object_id`、`offset` | 确定从哪个文件的哪个字节开始读 |

[fd_handle_from_published](../../src/syscall/syscall.rs#L4731 "fn:fd_handle_from_published") 解析发布给用户的句柄，[fd_stored_object_id](../../src/syscall/handle_namespace.rs#L108 "fn:fd_stored_object_id") 选取内部对象编号存入打开文件描述。这里的 `handle` 用于兼容对象查找。FxFS 游标中的 `object_id` 则用于文件系统内的查找。`fd = 4`、内部 handle 和 `object_id = 58` 不能互换。

**为什么本次从 4 开始？** [安装进程资源](../../src/syscall/syscall.rs#L4213 "fn:install_process_resources")时，对空描述符列表取默认值 [COMPAT_FD_START = 3](../../src/syscall/syscall.rs#L646 "const:COMPAT_FD_START")，随后加 1 得到 `next_fd = 4`。[分配函数](../../src/syscall/syscall.rs#L3689 "fn:alloc_fd_for_description") 从这个提示值开始寻找可用编号。看到 4 不能推断 fd 3 一定已经打开。

### 4.3 如果两个 fd 都指向同一个文件呢？

先区分两种操作。下面是按源码推演的普通文件例子，假设文件足够长，每次读取都成功。

- **分别打开两次。** 这条普通文件路径每次创建新的兼容对象，[open_cursor](../../src/user_level/services/fxfs.rs#L2116 "line:fn open_cursor(&self, path: &str) -> Result<FxfsCursor, FxfsError> {") 将新游标从 0 开始。用第一个 fd 读了 10 字节，第二个 fd 仍从偏移 0 开始。
- **打开一次，再调用 [sys_dup](../../src/syscall/syscall.rs#L8882 "fn:sys_dup")。** 新 fd 沿用原来的 `handle`，[分配逻辑](../../src/syscall/syscall.rs#L3665 "fn:alloc_fd_with_flags") 查到同一份打开文件描述。用第一个 fd 读了 10 字节，第二个 fd 接着从偏移 10 开始。

[关闭 fd](../../src/syscall/syscall.rs#L8887 "fn:close_linux_fd_for_current_process") 会移除描述符并释放一份引用。等到最后一份引用消失，才清理关联的文件记录和兼容对象。仅仅关闭 fd 不会删除目录里的文件。

## 5. 一次 read 为什么进了四次 FxFS？

[sys_read](../../src/syscall/syscall.rs#L8777 "fn:sys_read") 先检查用户缓冲区能否写入。对这里的普通文件，它在内核里准备一块 [256 字节的临时缓冲区](../../src/syscall/syscall.rs#L710 "const:LINUX_IO_STAGING_BYTES")，分批读取，再把每一批[复制给用户](../../src/syscall/syscall.rs#L5849 "fn:linux_copy_to_user")。

[linux_fd_read_bytes](../../src/syscall/syscall.rs#L8574 "fn:linux_fd_read_bytes") 通过 [get_fd](../../src/syscall/syscall.rs#L3850 "fn:get_fd") 核对可读性。命中普通 FxFS 文件后，下面几行展示了游标和打开文件描述里的偏移如何保持一致。

<!-- source: src/syscall/syscall.rs -->
```rust
if let Some(file) = memory_state().linux_fxfs_file_mut(handle) {
    let read = fxfs::cursor_read(&mut file.cursor, out).map_err(|_| SysError::EIO)?;
    let offset = file.cursor.offset();
    let _ = memory_state().set_description_offset(record.description_id, offset);
    return Ok(read);
}
```

[FxFS 读游标](../../src/user_level/services/fxfs.rs#L2204 "line:fn cursor_read(&mut self, cursor: &mut FxfsCursor, out: &mut [u8]) -> Result<usize, FxfsError> {") 按实际复制的字节数前进。本次动态加载器发出一次 832 字节的 `read`，实验 B 在内核里看到如下四批。

| 批次 | 读取前的偏移 | 本批请求字节数 | 读取后的偏移 |
| --- | ---: | ---: | ---: |
| 1 | 0 | 256 | 256 |
| 2 | 256 | 256 | 512 |
| 3 | 512 | 256 | 768 |
| 4 | 768 | 64 | 832 |

**这里有一次用户系统调用、四次内核分批读取。** 磁盘 I/O 次数不能从这个 4 推出来。分批大小取决于软件缓冲区，和页大小、磁盘扇区大小是不同的概念。

如果离文件末尾只有 20 字节，却请求读取 256 字节呢？[fxfs_copy_from_data](../../src/user_level/services/fxfs.rs#L645 "fn:fxfs_copy_from_data") 只复制剩余的 20 字节，`sys_read` 看到本批不足 256 就结束循环。下次从末尾继续请求正数个字节，返回 0，这就是这里的文件结束（EOF）。

### mmap 会不会接着从偏移 832 读取？

观察加载器接下来的操作。本次它先从 fd 4 读取 ELF 头等信息，又对同一 fd 发出两次文件映射请求，文件偏移分别为 `0` 和 `0x19d000`。

[linux_read_mmap_contents](../../src/syscall/syscall.rs#L8163 "fn:linux_read_mmap_contents") 通过 [linux_fxfs_file_for_fd](../../src/syscall/syscall.rs#L9018 "fn:linux_fxfs_file_for_fd") 得到文件记录的副本，将副本中的游标定位到请求指定的偏移，再[读取映射内容](../../src/user_level/services/fxfs.rs#L2173 "line:fn cursor_read_for_mmap(")。原来供 `read` 使用的游标仍停在 832。实验 C 在关闭 fd 前查询了它。

映射建立后，加载器关闭 fd 4。程序随后仍能运行并向标准输出写入 14 字节。文件描述符的生命周期和已经建立的内存映射可以不同。

<a id="lab"></a>

## 6. 实验准备

三轮都用[学习首页](README.md)的四核快照环境，每轮重新启动。镜像标识为 `c854693-dirty`，审核时 `src/`、`build.rs` 和 `host_shared/` 的已跟踪文件与基线一致。实验 A 需要支持 Python 的 `gdb-multiarch`。

在宿主机仓库根目录核对文件、ELF 依赖和断点地址。

```bash
elf=target/aarch64-unknown-none/release/smros
sha256sum kernel8.img "$elf" host_shared/hello.elf \
    host_shared/lib/ld-linux-aarch64.so.1 host_shared/lib/libc.so.6
readelf -lW host_shared/hello.elf | grep interpreter
readelf -dW host_shared/hello.elf | grep NEEDED
od -An -tx1 -N16 host_shared/lib/libc.so.6
nm -C "$elf" | grep -E '(fxfs::read_file|::cursor_read_from_index|::host_share_snapshot_for_object)$'
gdb-multiarch -nx -batch "$elf" -ex 'x/i lower_sync_a64+188'
```

```text
a1d10dd50b5c8add873ee978b7e016a341793b3716e3115f8686dbf7976ef5cd  kernel8.img
a7577b661a71b95ac6479b99cfafdfb6f70167f860ad5f2d5b9b971052319160  target/aarch64-unknown-none/release/smros
6f81c44925881cd94df6fa8d93000acbe96006b7a74c89a12afa228d5e664531  host_shared/hello.elf
142f02374792bf5f62293efc3500d472dbbe280dc658cc60480eff73ad46f33c  host_shared/lib/ld-linux-aarch64.so.1
101106b8ae66601234e0b61f6ba21bcf0fed952ed8ceaa22fb2ada993c25ec3c  host_shared/lib/libc.so.6
```

| 断点 | 本次位置 | 观察目标 |
| --- | --- | --- |
| [fxfs::read_file](../../src/user_level/services/fxfs.rs#L2599 "line:pub fn read_file(path: &str, out: &mut [u8]) -> Result<usize, FxfsError> {") | `0x402599c8` | 路径、输出缓冲区及调用者 |
| `FxfsState::cursor_read_from_index` | `0x402459e8` | 对象编号、偏移、本次请求长度 |
| `FxfsState::host_share_snapshot_for_object` | `0x40246318` | 快照地址和长度 |
| [lower_sync_a64](../../src/kernel_lowlevel/ARM64/boot.rs#L552 "asm:lower_sync_a64") 加 188 字节 | `str x0, [sp]` | 返回值和未覆盖的原参数 |

下文的绝对地址、Rust 函数的寄存器分配和文件长度都针对本次构建。更换镜像后先核对符号、反汇编和实际文件。若客体已有覆盖内容，或者程序大小不再是 70,312 字节，实验 A 筛选的断点可能不会命中，可按 **Ctrl+C** 暂停检查。

每轮先在终端 A 定义首页的 Bash 函数，运行下面一行。

```bash
run_smros_lesson -S -gdb tcp:127.0.0.1:1234
```

再从终端 B 打开配套符号文件。

```bash
gdb-multiarch -nx target/aarch64-unknown-none/release/smros
```

在 B 执行对应小节的 GDB 命令。`commands ... end` 和 `python ... end` 要整块输入。当块外的 `continue` 让系统开始运行后，等终端 A 出现 `smros:/>`，输入下列命令，再回到 B 继续。

```text
run /shared/hello.elf
```

A、B 两轮在 `detach` 后等待串口输出退出码。C 轮取到查询结果即结束。每轮结束时在终端 A 按 **Ctrl+A** 再按 **X** 退出 QEMU。

<a id="snapshot"></a>

## 7. 实验 A　把文件追到内核镜像里的字节

第一处断点用长度筛选，再用 `x/17cb` 确认 17 个字符组成 `/shared/hello.elf`。Rust 的 `&str` 自带长度，按长度查看可避免把后面的内存也当作路径打印。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *0x402599c8 if $x3 == 70312
continue
info registers x1 x3
x/17cb $x0
set $dst12 = $x2
set $size12 = $x3
set $back12 = $x30
tbreak *0x402459e8
continue
info registers x1 x2 x3 x4 x5
set $obj12 = $x2
tbreak *0x40246318 if $x1 == $obj12
continue
tbreak *$x30
continue
info registers x0 x1
set $seed12 = $x0
x/8bx $seed12
tbreak *$back12
continue
x/8bx $dst12
python
import hashlib
def read12(name):
    addr = int(gdb.parse_and_eval(name))
    size = int(gdb.parse_and_eval("$size12"))
    return bytes(gdb.selected_inferior().read_memory(addr, size))
print(read12("$seed12") == read12("$dst12"))
print(hashlib.sha256(read12("$dst12")).hexdigest())
end
tbreak *0x402599c8 if $x3 == $size12
continue
x/17cb $x0
x/i $x30
detach
quit
```

按顺序看四个结果。

1. 第一次 `read_file` 的 `x0/x1` 给出路径地址和长度，`x2/x3` 给出目标缓冲区和容量。`x30` 是调用者的返回地址，保存它以便在复制完成后检查数据。
2. 在 `cursor_read_from_index` 处，`x1 = 55` 是本次数组下标，`x2 = 56` 是文件对象编号，`x3 = 0` 是起始偏移，`x5 = 70312` 是请求长度。下标与对象编号各有用途。
3. 快照查询返回 `x0 = 0x405ed4a9`，GDB 将它标为 `SMROS_HS_BLOB+2372905`，`x1 = 70312`。回到 `elf::load_from_fxfs` 后，Python 比较完整数据并计算摘要。
4. 再次命中同长度读取时，路径相同。`x/i $x30` 这次指向 `run_elf::read_fxfs_file`，对应启动线程准备用户空间的阶段。

本次第 3 步的输出节选如下。前四字节 `7f 45 4c 46` 是 ELF 文件标识。只看这四字节，无法判断两个 ELF 是否为同一份文件，完整比较和摘要提供了进一步证据。

```text
0x405ed4a9 <SMROS_HS_BLOB+2372905>:  0x7f 0x45 0x4c 0x46 0x02 0x01 0x01 0x00
0x4a3c6b18:                         0x7f 0x45 0x4c 0x46 0x02 0x01 0x01 0x00
True
6f81c44925881cd94df6fa8d93000acbe96006b7a74c89a12afa228d5e664531
```

<a id="read"></a>

## 8. 实验 B　把一次用户 read 和四批读取对上

重新启动。本轮用 `$reading12` 记录用户 `read` 是否正在执行。这样能把读取文件头时的 FxFS 调用与前面装载主程序、后面准备映射的调用分开。这个变量由 GDB 全局维护，适合这里的单线程程序。多线程并发跟踪需要再区分线程。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
set $reading12 = 0
break *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 63
commands
silent
set $reading12 = 1
printf "read fd=%lu count=%lu\n", $x0, $x2
continue
end
break *0x402459e8 if $reading12
commands
silent
printf "  object=%lu offset=%lu size=%lu\n", $x2, $x3, $x5
continue
end
break *(lower_sync_a64+188)
commands
silent
set $args12 = (unsigned long *)$sp
set $nr12 = $args12[8]
if $nr12 == 56
printf "openat dirfd=%d flags=%#lx ret=%ld\n", (int)$args12[0], $args12[2], (long)$x0
x/s $args12[1]
end
if $nr12 == 63
set $reading12 = 0
printf "read ret=%ld\n", (long)$x0
if (long)$x0 >= 16
x/16bx $args12[1]
end
end
if $nr12 == 222 && (int)$args12[4] >= 0
printf "mmap fd=%d offset=%#lx len=%#lx ret=%#lx\n", (int)$args12[4], $args12[5], $args12[1], $x0
end
if $nr12 == 57 || $nr12 == 64
printf "nr=%lu fd=%lu ret=%ld\n", $nr12, $args12[0], (long)$x0
end
continue
end
tbreak *lower_sync_a64 if $x8 == 94
continue
detach
quit
```

这是一次实测的主要输出。断点打印的是内核准备返回的结果，`x/16bx` 检查读完后的用户缓冲区。

```text
openat dirfd=-100 flags=0x80000 ret=-2
0x1fffdd00: "/shared/posixtest/lib/libc.so.6"
openat dirfd=-100 flags=0x80000 ret=4
0x1fffdd00: "/shared/lib/libc.so.6"
read fd=4 count=832
  object=58 offset=0 size=256
  object=58 offset=256 size=256
  object=58 offset=512 size=256
  object=58 offset=768 size=64
read ret=832
0x1fffdf90: 0x7f 0x45 0x4c 0x46 0x02 0x01 0x01 0x03
0x1fffdf98: 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00
mmap fd=4 offset=0 len=0x1bdf80 ret=0x12010000
mmap fd=4 offset=0x19d000 len=0x5000 ret=0x121bd000
nr=57 fd=4 ret=0
nr=64 fd=1 ret=14
```

把这 16 字节与第 6 节宿主机 `od` 的输出比较。它们与 `libc.so.6` 文件头一致。再看实验 A 的第八字节是 `0x00`，这里是 `0x03`，也能看出两次读取的内容有别。

脚本只打印 fd 非负的映射请求。末尾的 57 是 [close](../../src/syscall/syscall.rs#L8812 "fn:sys_close")，64 是 [write](../../src/syscall/syscall.rs#L8744 "fn:sys_write")。两轮正常运行都输出 `Hello, World!`，退出码为 0。复现时库的版本、候选路径、对象编号和批次可能变化，先追踪成功打开返回的 fd。

<a id="seek"></a>

## 9. 实验 C　在关闭前查询文件位置

新启动一轮，先记录这份动态加载器第一次 `read` 的 fd，再拦截对它的 `close`。在保存异常现场之前，用 GDB 将这一次请求换成 `lseek(fd, 0, SEEK_CUR)`。本次 [lseek 调用号](../../src/syscall/syscall.rs#L361 "const:ARM64_SYS_LSEEK")是 62，`SEEK_CUR` 为 1，表示以当前位置为基准。加 0 后，[sys_lseek](../../src/syscall/syscall.rs#L11345 "fn:sys_lseek") 返回当前游标偏移。

```gdb
set pagination off
set language c
target remote 127.0.0.1:1234
tbreak *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 63
continue
set $fd12 = $x0
p/d $fd12
tbreak *lower_sync_a64 if (($ESR_EL1 >> 26) & 63) == 0x15 && $x8 == 57 && $x0 == $fd12
continue
set $x8 = 62
set $x1 = 0
set $x2 = 1
tbreak *(lower_sync_a64+188)
continue
p/d *(unsigned long *)($sp+64)
p/d (long)$x0
disconnect
quit
```

本次三个读数依次是 `4、62、832`，分别对应文件描述符、替换后的调用号和当前位置。结合实验 B，可知两次文件映射没有把该 fd 的顺序读取位置从 832 改到别处。

这次只改变快照客体的寄存器，宿主机文件保持原样。原先的 `close` 没有执行，取到结果后直接结束本轮，不使用后续程序行为作证。

## 10. 用三个问题自测

1. **宿主机刚替换了 `hello.elf`，客体一定会运行新版吗？** 先看镜像内嵌的是哪个版本，再检查客体本地覆盖内容。可以按实验 A 比较实际读取的文件和宿主机文件。
2. **`read` 请求 832 字节，为什么看到四个偏移？** 内核按 256 字节分批，每次按实际读取量推进游标。用户收到的是这次系统调用的总读取量。
3. **`close(4)` 之后，`/shared/lib/libc.so.6` 就不存在了吗？** 关闭操作释放本次打开的引用。文件名和内容仍可留在文件系统中，已经建立的映射也有自己的生命周期。

**[下一课　驱动与 VirtIO](13-drivers-virtio.md)**　这次 `hello.elf` 的内容来自内嵌快照。但挂载时加载已有文件系统镜像，或者要把变更保存到虚拟磁盘时，内核怎样把缓冲区交给设备，又怎样得知传输完成？第十三课沿着 VirtIO 块设备继续追。
