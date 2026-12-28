# 让学习文档跟上源码

[学习首页](../learning/README.md) · [章节模板](../learning/TEMPLATE.md) · [依赖清单](../learning/dependencies.yml) · [检查器](../../scripts/check-learning-docs.py)

改过内核或同步上游后，在仓库根目录先运行 `make learning-check`。它会列出需要复核的章节，也会报告断链、缺失符号和失配的代码片段。检查器不会修改文件。

## 本地操作

使用 Python 3.9 以上版本、PyYAML 6.x 和 Git。Ubuntu 可使用 `python3-yaml`。缺少依赖时也可以先激活虚拟环境，再执行 `python3 -m pip install PyYAML==6.0.2`。本地仓库需要能解析章节记录的 Git 提交。

| 命令 | 用途 |
| --- | --- |
| `make learning-check` | 只读检查全部章节和首页。警告返回 0，错误返回非零 |
| `make learning-fix` | 只更新可唯一定位的源码行号及首页审核表。存在无法判定的引用时停止写入 |
| `make learning-test` | 在临时 Git 仓库中模拟行号变化、符号丢失等情况，无需编译或启动 QEMU |

### 看到“待复核”时

例如第一课的一项依赖是 `Makefile`。新增不相关的构建目标也可能触发提醒。用提示中的审核版本和文件名查看实际差异。

```bash
git diff c854693 -- Makefile
```

1. 逐项核对正文、源码入口、图示、命令和历史结果。即使这次 PR 没改文档，之前尚未复核的依赖变化也会出现。
2. 如果只有行号移动，运行 `make learning-fix`。如果函数改名、摘录不再成立或设计发生变化，先人工修改对应章节。
3. 审核过已经提交的源码后，把 `last_reviewed_commit` 更新为对应的源码提交。未提交的代码没有可引用的提交号，在 PR 中记录结论即可。使用 squash 合入时，需要确保文档引用的提交在合入后仍可访问。
4. 只有实际重跑实验后，才修改 `last_verified_commit`、`verified_platform` 和实验记录。保留旧观测值及其版本，便于读者区分不同镜像。审核过新版但只实测过旧版时，用 `reviewed` 并保留旧实测字段。
5. 再运行 `make learning-fix` 和 `make learning-check`，检查文档差异。自动修复不会把代码标为已审核，也不会修改实测记录。

## 新增章节

复制 [TEMPLATE.md](../learning/TEMPLATE.md) 到 `docs/learning/02-thread-context.md` 等章节文件。按顺序填写开头的 YAML 信息，文件名、`chapter` 和一级标题中的编号一致。标题使用 `# 第 02 课　标题` 的格式，课号后是全角空格。

| 字段 | 约定 |
| --- | --- |
| `chapter`、`title`、`architecture` | 章节编号用引号保留前导零，题名与一级标题一致，架构写明适用范围 |
| `last_reviewed_commit` | 最近对照阅读过的源码版本。草稿可填 `null` |
| `last_verified_commit`、`verified_platform` | 同时填写实际使用的镜像版本和平台，未实测时都填 `null` |
| `status` | `draft` 草稿、`reviewed` 已审核、`verified` 已实测。状态记录该章的审核或实验历史 |

提交号使用 7 至 40 位可解析的十六进制字符串，建议加引号。首页表格由这些字段生成。当前工作区相对历史版本的变化由检查命令和 CI 单独报告。

在 [dependencies.yml](../learning/dependencies.yml) 的 `chapters` 下追加一项。以下为示例。

```yaml
  - document: 02-thread-context.md
    sources:
      - src/kernel_lowlevel/ARM64/thread.rs
      - src/kernel_lowlevel/ARM64/context_switch.S
      - src/kernel_objects/scheduler.rs
```

每项填写相对仓库根目录的具体文件。把会影响讲解或实验的间接依赖也登记在内。改动跟踪以文件为单位，定位链接以符号为单位。首页引用的源码应归属于至少一章。

## 给源码链接指定定位依据

使用普通 Markdown 相对链接，把定位标记写进双引号包围的链接标题。新链接可以先写 `#L1`，再用 `make learning-fix` 填充实际行号。

```markdown
[内核入口](../../src/main.rs#L587 "fn:kernel_main")
[切换入口](../../src/kernel_lowlevel/ARM64/context_switch.S#L34 "asm:context_switch")
[启动栈](../../linker/kernel.ld#L56 "line:.stack (NOLOAD) : ALIGN(16)")
```

支持 `fn:`、`struct:`、`enum:`、`const:`、`asm:` 和 `line:`。同名方法可改用 `line:` 指定唯一的整行声明，行内的双引号写成 `&quot;`。该模式合并连续空白。避免在标签中再手写行号。

检查器只处理正文中的单行内联相对链接、简单标题锚点和显式 `id`。不请求外部 URL。定位按源码单行匹配，对跨行声明、宏展开、条件编译分支和同名定义需要人工判断。

## 给代码块标明来源

在 Rust 和汇编代码围栏的正上方放一行标记，路径相对仓库根目录。

| 标记 | 检查方式 |
| --- | --- |
| `<!-- source: src/kernel_lowlevel/ARM64/boot.rs -->` | 在源文件中匹配完整连续片段，忽略各行首尾空白 |
| `<!-- excerpt: src/kernel_lowlevel/ARM64/context_switch.S -->` | 用于省略部分指令的汇编节选，忽略 `//` 注释和空白差异，检查剩余行在文件中依次出现 |
| `<!-- trace -->` | GDB 反汇编等历史记录，保留原始观测 |
| `<!-- example -->` | 教学伪代码，需在正文中说明简化之处 |

代码块使用行首三个反引号。摘录检查无法证明指令来自同一个函数，也无法证明注释对代码的解释正确。对照 [第一课](../learning/01-boot-to-hello.md) 查看具体写法。

## CI 如何处理

[CI-ARM64](CI_ARM64.md) 的 `learning-docs` 任务使用完整历史，在 GitHub 托管的 Linux runner 上执行测试和只读检查。CI 不会改写仓库。

- **警告**。依赖文件相对上次审核发生变化，或审核版本与实测版本的依赖内容不一致。它们提示需要阅读差异。
- **失败**。版本不可解析、章节漏登记、文件或锚点缺失、定位不唯一、行号或状态表过期、代码摘录失配等。
- **仍需人工判断**。设计是否变化、未登记的间接依赖、命令行为及运行时结果。该任务不运行章节中的 Shell、GDB 或 QEMU 命令。
