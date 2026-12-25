# 在 SMROS 中使用宿主机模型

本分支的 `hermes ask` 和 `hermes ui` 通过 VirtIO TCP 访问宿主机。Rust 客体负责读取系统状态，Python 标准库桥接程序负责和模型服务交换 Chat Completions 消息。每次提问独立处理。没有启动上游 Hermes Agent 的 Python 运行时。

## 本地运行

在具备项目 ARM64 编译环境和 QEMU 的 x86_64 Linux 主机上，从仓库根目录运行以下命令。首次下载约 1.4 GB，之后无需联网。下载的文件保存在 Git 忽略的 `.tools/llm` 下。

```bash
make hermes-setup
make run-hermes
```

安装脚本按 SHA-256 检查 [llama.cpp b13710](https://github.com/ggml-org/llama.cpp/releases/tag/b13710) 和 [Ollama 分发的 Qwen3 1.7B](https://ollama.com/library/qwen3:1.7b) 模型文件。默认使用 CPU 推理。模型服务监听宿主机 127.0.0.1 的 18081 端口，使用每次启动随机生成的密钥。桥接程序监听 127.0.0.1 的 7071 端口。前台 QEMU 使用 4 个 vCPU、2 GiB 内存和独立磁盘 `target/hermes/fxfs.img`。删除 target 或运行 `make clean` 会清除这块磁盘和里面的会话记录。

在串口提示符下试用以下命令。

```text
hermes ask 17 乘以 23 等于多少？
hermes ask 查询在线CPU数量和剩余内存。
hermes ask Use uptime and fxfs to show uptime and file count.
cat /data/hermes/sessions/host.log
cat /data/hermes/tools/host.log
```

回复中的方括号标出宿主机配置的模型名。调用工具后，客体直接打印原始读数，便于和回答核对。小模型可能漏选工具或读错数值。串口命令行总长限制为 255 字节，中文请用 `hermes ask`。全屏 UI 的编辑和渲染仍以 ASCII 为主。

按 Ctrl+A 后按 X 退出 QEMU，配套进程会随之关闭。已有其他 QEMU 实例时，独立磁盘可避免争用原有 `smros-fxfs.img`。已运行的旧内核需要重新启动才能使用新命令。

## 使用现有模型服务

在一个终端运行 `make hermes-bridge`。另一个终端通过 `make run` 启动普通客体。不要同时启动 `make run-hermes` 或 `make hermes-local`，三者共用 7071 端口。若仅需托管本地模型和桥接程序，使用 `make hermes-local`。

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| SMROS_LLM_BASE_URL | http://127.0.0.1:11434/v1 | 自动追加 /chat/completions，远程地址须用 HTTPS |
| SMROS_LLM_MODEL | qwen3:1.7b | 服务端已提供的模型名 |
| SMROS_LLM_API_KEY | 空 | 仅在桥接程序所在的终端设置，作为 Bearer 凭据 |

如使用已安装的 [Ollama](https://docs.ollama.com/api/openai-compatibility)，先启动服务并准备模型，再启动桥接程序。

```bash
ollama pull qwen3:1.7b
make hermes-bridge
```

若使用 [vLLM](https://docs.vllm.ai/en/stable/features/tool_calling/)，需在服务端为所选模型启用对应工具解析器和自动工具选择。假设该服务使用模型别名 smros-model，可这样连接。

```bash
SMROS_LLM_BASE_URL=http://127.0.0.1:8000/v1 SMROS_LLM_MODEL=smros-model make hermes-bridge
```

其他兼容服务须接受非流式 Chat Completions、tools、temperature 和 max_tokens，并返回标准 tool_calls 列表。仅在可信主机运行。桥接端口不对局域网开放，也没有逐客户端身份认证。同一宿主机上的进程及能访问回环地址的虚拟机可能使用此端口。配置云端时，当前问题和工具返回的客体统计会发送至所选服务，可能产生费用。不要把密钥写进客体、仓库或命令行参数。

## 工具边界与验证

每个问题使用一个 TCP 连接。客体发送一行 `ASK1 <prompt>`，模型选择工具后，桥接程序发送 `CALL <name>`，客体回传 `RESULT <snapshot>`。模型再次推理，最后返回 `OK <model> <answer>` 或 `ERR <code>`。双方限制工具名称与次数，主机只接受空 JSON 参数，客体仅接受精确名称。每种工具每次问题最多调用一次。

- `cpuinfo` 读取架构与在线 CPU 数。
- `meminfo` 读取页分配器的总量、已分配和空闲 KiB。
- `uptime` 读取客体单调计时器秒数。
- `fxfs` 读取挂载状态、文件数、目录数和块设备字节数。

模型不能调用 `hermes exec`、任意命令、宿主机进程或文件读取功能。提示和回答以明文写入客体会话日志，工具读数写入审计日志。两份日志各自超过 16 KiB 时轮换清空。历史不回传模型。没有可用服务时会报错。显式使用 `hermes ask --demo hello` 可运行原有离线模板。

`make hermes-bridge-test` 在本机启动临时 HTTP 和 TCP 监听端口，验证协议、凭据隔离、工具调用、错误和输入限制，不下载模型。它也由 `make launcher-test` 运行。`hermes test`、`testsc` 和 `make skt` 保留离线测试路径。验证真实推理时需要另行运行上面的交互命令。若启动失败，检查端口占用、`target/hermes/llama.log` 与 QEMU 用户网络配置。桥接程序为单会话串行服务，适合本地开发。
