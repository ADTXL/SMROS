# SMROS 仓库协作规则

适用于 `ADTXL/SMROS` 的所有 AI Agent，包括代码、脚本、配置和文档变更。

**默认通过 Pull Request（PR）交付。** “提交”“push”“推到 GitHub”均不代表允许直接推送到 `master`。只有用户明确要求将**本次变更直接推送到 master** 时，才可例外。此授权不延续到后续任务。

1. 开始前检查工作区和当前分支。新任务从最新的 `origin/master` 创建独立分支，例如 `feat/...`、`fix/...` 或 `docs/...`。继续已有任务时沿用对应分支。保留用户的本地改动。
2. 运行与改动相关的检查。仅提交本次任务涉及的文件。
3. 用户要求发布变更时，只推送任务分支，在 **ADTXL/SMROS** 内创建或更新目标为 `master` 的 PR。核对目标仓库，避免误投上游。
4. 在 PR 中说明改动、验证结果和已知问题。向用户返回 PR 链接和 CI 状态，区分等待中、通过、失败和未运行。CI 通过后仍由用户审核并合入。不要自行合并或开启自动合并。
5. 如果无法创建 PR，保留任务分支，说明阻塞原因，并在分支已推送时提供创建 PR 的链接。不要改为直接推送到 `master`。

上游定时同步任务继续遵守 [上游同步规则](docs/fork/UPSTREAM_SYNC.md) 中禁止直推的规定。CI 检查见 [CI-ARM64](docs/fork/CI_ARM64.md)。

## 学习文档与源码同步

- 修改内核、构建入口或同步上游前，查阅 [dependencies.yml](docs/learning/dependencies.yml)，找出受影响章节。新增重要子系统时评估是否需要补充学习路线。
- 修改后核对相关章节的原理、调用路径、数据结构和操作结果。按[维护说明](docs/fork/LEARNING_DOCS.md)登记新增依赖，必要时用 `make learning-fix` 修正行号和状态表，再执行 `make learning-check`。改动检查工具时还要运行 `make learning-test`。
- 阅读源码后才能更新审核版本，重现实验后才能更新实测版本和平台。保留旧实验对应的版本。PR 中列出受影响的章节、更新或无需更新的依据、已运行的检查和待验证项。

## OS 与虚拟化路线交接

- 继续 SMROS 路线开发时，先看 [路线](docs/fork/OS_ROADMAP.md) 和 [任务清单](docs/fork/roadmap/tasks.yml)，运行 `make os-status`、`make os-next`。用户指定任务时按指定范围工作，否则优先恢复已开始的任务，用 `make os-task ID=P0-01` 这类命令核对依赖和验收条件。
- 结束时在清单中记录实际进展、未运行或未通过的测试、阻塞原因和下次动作，补齐新增源码及测试依赖。实现和实测分开登记，只有逐项通过并保存[验收记录](docs/fork/roadmap/evidence/README.md)后才标记 VERIFIED。保留历史证据，未提交的实现不要填虚构提交号。
- 每项功能按[验证方法](docs/fork/OS_VALIDATION.md)同步单元、集成、系统测试及适用的证明和并发模型。Bug 修复保留旧版失败与修复后通过证据。将新增测试、证明、模型、文档登记到对应 `verification.*.files`，同步维护 Verus 分类。变更并发协议或证明边界时重新审视豁免理由。区分宿主行覆盖率、串口里程碑和证明范围，未运行的项目不报通过。
- 运行 `make os-update` 生成[验证看板](docs/fork/OS_VERIFICATION.md)和[看板](docs/fork/OS_TASKS.md)，再运行 `make os-check` 和 `make learning-check`。修改路线工具时运行 `make os-test`。向用户说明完成项、未验证项和下一步。
