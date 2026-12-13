# PTY 录制 / 回放 / 失败证据

验证入口是在真实 `make run` 的交互 shell 里输入 `hermes test-all smoke` 或 `hermes test-all sop`。`scripts/hermes-sop.sh` 不是这条路径的入口。

同一时刻只能有一个真 QEMU。launcher 固定占 7070。启动会占 QEMU 的命令必须包在 `flock -o -w 60 /tmp/smros-gate.lock` 里，并且带上 `SMROS_GATE_LOCK_HELD=1`，否则 launcher 会继承锁 fd，别的 smoke 会一直等。等锁超过 60 秒、本机没有 `qemu-system`、锁却被空闲的 `smros-vm-launcher` 占着时，工具会清掉那个空闲 launcher。有 QEMU 在跑就继续有界等待，不杀别人的进程。

## 五个用法

```bash
# 1. 录下你在 make run 里手敲的会话（tmux 里做长 SOP）
python3 scripts/smros-shell-record.py --smp 8

# 2. 把会话收成回归用例
python3 scripts/smros-shell-record.py --session latest --to-case my-failure --force

# 3. 离线快用例，或真机回放 smoke
python3 scripts/smros-shell-replay.py --suite fast
flock -o -w 60 /tmp/smros-gate.lock env SMROS_GATE_LOCK_HELD=1 \
  python3 scripts/smros-shell-replay.py --hermes smoke --smp 2

# 4. 失败证据包（summary、excerpt、repro.sh、cli-prompt.md）
python3 scripts/sop-bundle.py --run target/pty-runs/<最新目录>

# 5. 只取证，不改代码
SMROS_LOOP_FIX=0 bash scripts/sop-loop.sh --mode assist --stage session:latest
```

回放 smoke 的通过标准：guest 打出 `Hermes test-all result: PASS`，summarizer `overall=PASS`，`post-guest.log` 里 el0、skt、st 三行都是 PASS。

## 证据包

`target/pty-runs/<run>/bundle/`（同时有一份在 `target/sop-bundles/<时间>/`）：

| 文件 | 内容 |
|---|---|
| `summary.md` | 失败种类、签名、敲的命令、seed、最后一轮、拒收码 |
| `serial-excerpt.log` | 失败点前 300 行 + 后 100 行；停滞则是最后 400 行 |
| `repro.sh` | 可执行。同签名打印 `REPRODUCED` |
| `cli-prompt.md` | 给本地 CLI 的修复任务卡 |
| `signature.txt` | 12 位签名。时间戳、地址、迭代号、seed 变了也不变 |

手敲失败要变成回归：先 `record`，再 `--to-case`。用例只许放宽格式，不许删掉对失败的检测。一行命令不得超过 255 字节。

## 自动修复开关

`SMROS_LOOP_FIX` 默认是 0，闭环只取证。等 M3-6 和 M4-6 都进了 `origin/master` 再 `export SMROS_LOOP_FIX=1`。即使打开，也只提交并只推已经建好的 `wi/<WI-ID>/<卡>` 分支。master 上拒绝推送。

同签名连续失败会退出 20，不会用同一个补丁空转。

## 限制

- 回放用新盘。录制时如果盘已经存在，导出的用例会警告：状态可能复现不了，需要时加 `--disk-from`。
- 换 `QEMU_SMP` 会重新编译。
- 长 SOP 放在 tmux 里。终端断开后，guest 不能从同一个 host session 续跑。
- 不要在 guest 里敲 `exit`（死循环）。结束用 QEMU 的 Ctrl-A 然后 X。
- 不要嵌套 QEMU。post-guest 的 el0/skt/st 一定在这次 `make run` 退出之后再跑。
- 最终 8 核 SOP 仍由人手动完成：`record --smp 8`，在 shell 里敲 `hermes test-all sop`。

## 标定结果

（M2 真 QEMU 标定后填写：smoke smp2/smp4 耗时、pre-SOP 是否出现 `op=reboot`、advisory 拒收码、已知抖动。）
