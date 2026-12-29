# 保存任务验收证据

[开发路线](../../OS_ROADMAP.md) · [看板](../../OS_TASKS.md) · [任务清单](../tasks.yml)

每次验收单独保存一个 YAML 文件，命名如 `P0-01-20261229-01.yml`。后缀可用字母、数字、下划线与连字符。保留旧文件，在清单的 `evidence` 填本轮记录的文件名。结果按记录派生，不在清单中重复手填通过状态。

开发中可先填部分记录，只需要 `task`、`verified_commit`、`platform` 与已执行的 `checks`，执行系统测试还需 `image_sha256`。检查项可填 `PASS` 或 `FAIL`，未填项显示待测。失败时在 `finding` 记录失败位置和下一步。换版本应另存文件并重新执行相应检查。最终验收时所有必需项和全部业务验收条件均须通过。

以下为格式示意。请用实际数据替换占位内容。可通过 `git rev-parse HEAD` 和 `sha256sum kernel8.img` 记录实测源码和本次运行镜像，确保镜像确实来自该提交。多组配置的命令、镜像和对应输出要能逐一核对。

```yaml
task: P0-01
verified_commit: "<包含实现提交的实测提交号>"
platform: "<QEMU 版本、机器、CPU、核数、内存与放置配置>"
image_sha256: "<实测镜像的 64 位小写十六进制 SHA256>"
problem: "<原始现象和复现条件>"
cause: "<根因及定位依据>"
change: "<修复内容>"
command: |
  <可复现实验的命令，按执行顺序填写>
checks:
  unit_tests:
    check: 交错分配 VMO 与 Event，覆盖边界及耗尽
    status: PASS
    command: "<执行的单测命令与具体用例>"
    output: "<实际输出及退出状态>"
  formal_proof:
    check: Verus · 活对象身份唯一，转移后旧句柄失效且权限不增加
    status: PASS
    command: "<证明和变异验证命令>"
    output: "<目标函数、实际证明结果、反例或变异结果及可信假设>"
  # 再逐项填写 integration_tests、system_tests 和 documentation
results:
  保持用户句柄 ABI，n6_zx_smoke 全部通过:
    status: PASS
    output: |
      <粘贴实际串口输出与退出码>
  # 将清单中其他 acceptance 原文逐条列为键，填写各自的 status 和 output
limitations: "<未覆盖场景或限制>"
learning: "<相关章节及需要更新的内容，或说明无需更新的原因>"
```

`checks` 中的 `check` 必须与清单的同名检查项文本一致，豁免项不填。系统测试记录具体镜像与串口结果，文档检查写明审核范围和实际执行的检查。

`results` 对应 `acceptance`。每条验收条件都要有独立结果，只有全部为 `PASS` 且有实际输出才可引用为通过记录。检查器不会运行记录中的命令。提交前核对输出和来源，原始大日志可另附归档位置及校验值。
