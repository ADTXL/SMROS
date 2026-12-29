#!/usr/bin/env python3
"""Validate the SMROS roadmap, derive current progress and render its dashboard."""
import argparse
from collections import Counter
from functools import lru_cache
from graphlib import CycleError, TopologicalSorter
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
FORK = Path("docs/fork")
CONFIG = FORK / "roadmap/tasks.yml"
BOARD = FORK / "OS_TASKS.md"
MATRIX = FORK / "OS_VERIFICATION.md"
LAYERS = {"unit_tests": "单测", "integration_tests": "集成", "system_tests": "系统",
          "formal_proof": "形式化证明", "concurrency_model": "并发模型", "documentation": "文档"}
OUTCOMES = {"TODO": "待测", "PASS": "通过", "FAIL": "失败", "RECHECK": "待复验", "NA": "—"}
LABELS = {"TODO": "未开始", "IN_PROGRESS": "进行中", "BLOCKED": "阻塞",
          "IMPLEMENTED": "待验收", "VERIFIED": "已验收", "RECHECK": "待复验"}
FIELDS = set("id title track phase round priority status depends_on finding next_action "
             "sources acceptance implementation_commit evidence blocker verification".split())


class UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        data = super().construct_mapping(node, deep)
        if len(data) != len(node.value):
            raise ValueError(f"第 {node.start_mark.line + 1} 行附近有重复 YAML 键")
        return data


def read_yaml(path):
    try:
        return yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueLoader)
    except (yaml.YAMLError, ValueError) as error:
        raise ValueError(f"{path}: {error}") from error


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def git(*args):
    return subprocess.run(["git", "--literal-pathspecs", *args], check=True,
                          capture_output=True, text=True).stdout.strip()


@lru_cache(None)
def commit(ref):
    require(text(ref) and re.fullmatch("[0-9a-f]{7,40}", ref), f"无效提交 {ref}")
    sha = git("rev-parse", "--verify", ref + "^{commit}")
    require(git("merge-base", sha, "HEAD") == sha, f"{ref} 不在当前分支历史中")
    return sha


def validate_task(t):
    require(isinstance(t, dict) and set(t) == FIELDS, f"任务字段缺失或多余 {t}")
    for key in ("id", "title", "finding", "next_action", "status"):
        require(text(t[key]) and "\n" not in t[key], f"{key} 需要非空单行文本")
    match = re.fullmatch(r"(HV-)?(P[01])-(?!00)[0-9]{2}", t["id"])
    require(match and t["track"] == ("HV" if match[1] else "OS") and
            t["phase"] == match[2], "ID、路线或阶段不匹配")
    for key in ("round", "priority"):
        require(type(t[key]) is int and t[key] > 0, f"{key} 需要正整数")
    for key in ("depends_on", "acceptance", "sources"):
        items = t[key]
        require(isinstance(items, list) and (items or key == "depends_on") and
                all(text(x) and "\n" not in x for x in items) and len(set(items)) == len(items),
                f"{key} 需要无重复的单行文本列表")
    plan = t["verification"]
    require(isinstance(plan, dict) and plan.keys() == LAYERS.keys(), "必须声明六类 verification")
    t["checks"] = {}
    t["inputs"] = set(t["sources"])
    for layer, spec in plan.items():
        require(isinstance(spec, dict) and type(spec.get("required")) is bool,
                f"{layer} 缺少 required")
        if not spec["required"]:
            require(layer in ("formal_proof", "concurrency_model") and
                    set(spec) == {"required", "reason"} and text(spec["reason"]),
                    f"{layer} 不允许豁免或缺少 reason")
            t["checks"][layer] = "NA"
            continue
        files = spec.get("files")
        require(set(spec) == {"required", "check", "files"} and text(spec["check"]) and
                isinstance(files, list) and files and all(text(f) for f in files),
                f"{layer} 缺少 check 或 files")
        t["inputs"].update(files)
        t["checks"][layer] = "TODO"
    for name in sorted(t["inputs"]):
        path = Path(name)
        require(not path.is_absolute() and ".." not in path.parts and path.is_file()
                and path.resolve().is_relative_to(ROOT), f"源码路径无效 {name}")
    status = t["status"]
    require(status in LABELS, f"未知状态 {status}")
    require((text(t["blocker"]) and "\n" not in t["blocker"]) if status == "BLOCKED"
            else t["blocker"] is None,
            "仅 BLOCKED 必须填写 blocker")
    if status in ("IMPLEMENTED", "VERIFIED", "RECHECK") or t["implementation_commit"] is not None:
        commit(t["implementation_commit"])
    if status in ("VERIFIED", "RECHECK") or t["evidence"] is not None:
        validate_evidence(t)


def validate_evidence(t):
    name = t["evidence"]
    require(text(name) and re.fullmatch(t["id"] + r"-[A-Za-z0-9_-]+\.yml", name),
            "evidence 需要本任务的验收文件名")
    path = CONFIG.parent / "evidence" / name
    require(path.is_file() and path.resolve().parent == (CONFIG.parent / "evidence").resolve(),
            f"找不到验收记录 {path}")
    record = read_yaml(path)
    require(isinstance(record, dict) and record.get("task") == t["id"], "验收任务不匹配")
    verified = commit(record.get("verified_commit"))
    t["verified_commit"] = verified
    if t["implementation_commit"]:
        impl = commit(t["implementation_commit"])
        require(git("merge-base", impl, verified) == impl, "实测版本不包含实现提交")
    require(text(record.get("platform")), "验收记录缺少 platform")
    final = t["status"] in ("VERIFIED", "RECHECK")
    checks = record.get("checks")
    required = {k for k, spec in t["verification"].items() if spec["required"]}
    require(isinstance(checks, dict) and checks and checks.keys() <= required,
            "checks 缺失或含非必需项")
    for layer, item in checks.items():
        require(isinstance(item, dict) and item.get("status") in ("PASS", "FAIL")
                and item.get("check") == t["verification"][layer]["check"]
                and text(item.get("command")) and text(item.get("output")),
                f"{layer} 缺少匹配的检查项、状态、命令或实际输出")
        t["checks"][layer] = item["status"]
    if "system_tests" in checks or final:
        image = record.get("image_sha256")
        require(text(image) and re.fullmatch("[a-f0-9]{64}", image), "无效的镜像 SHA256")
    if not final:
        return
    require(all(t["checks"][k] == "PASS" for k in required), "必需验证项未全部通过")
    for key in ("command", "problem", "cause", "change", "limitations", "learning"):
        require(text(record.get(key)), f"验收记录缺少 {key}")
    results = record.get("results")
    require(isinstance(results, dict) and set(results) == set(t["acceptance"]),
            "验收结果必须逐条匹配 acceptance")
    for criterion, result in results.items():
        require(isinstance(result, dict) and result.get("status") == "PASS"
                and text(result.get("output")), f"缺少通过结果或实际输出 {criterion}")


def load_tasks():
    data = read_yaml(CONFIG)
    require(isinstance(data, dict) and isinstance(data.get("tasks"), list)
            and data["tasks"], "需要非空 tasks 清单")
    tasks = {}
    for task in data["tasks"]:
        try:
            validate_task(task)
        except ValueError as error:
            prefix = task.get("id", "?") if isinstance(task, dict) else "?"
            raise ValueError(f"{prefix}: {error}") from error
        key = task["id"]
        require(key not in tasks, f"重复 ID {key}")
        tasks[key] = task
    for key, task in tasks.items():
        missing = set(task["depends_on"]) - tasks.keys()
        require(not missing, f"{key} 依赖不存在 {sorted(missing)}")
    graph = TopologicalSorter({key: t["depends_on"] for key, t in tasks.items()})
    try:
        order = list(graph.static_order())
    except CycleError as error:
        raise ValueError(f"循环依赖 {' → '.join(error.args[1])}") from error
    # A prerequisite may have been re-tested on newer code. That alone does
    # not refresh the downstream task's older acceptance run.
    inputs = {}
    for key in order:
        t = tasks[key]
        inputs[key] = t["inputs"].union(*(inputs[d] for d in t["depends_on"]))
        t["waiting"] = [d for d in t["depends_on"] if tasks[d]["effective"] != "VERIFIED"]
        t["effective"] = t["status"]
        t["changed"] = []
        if t["evidence"]:
            if t["status"] == "VERIFIED":
                for dep in t["waiting"]:
                    require(tasks[dep]["effective"] == "RECHECK",
                            f"{key} 的前置任务 {dep} 尚未验收")
            paths = sorted(inputs[key])
            changed = git("diff", "--no-renames", "--name-only", "-z",
                          t["verified_commit"], "--", *paths)
            untracked = git("ls-files", "--others", "-z", "--", *paths)
            t["changed"] = sorted(set((changed + untracked).split("\0")) - {""})
            if t["changed"] or t["waiting"] or t["status"] == "RECHECK":
                if t["status"] == "VERIFIED":
                    t["effective"] = "RECHECK"
                for layer, outcome in t["checks"].items():
                    if outcome == "PASS":
                        t["checks"][layer] = "RECHECK"
    return tasks


def stream(t):
    return "专项" if t["id"] in ("P1-06", "P1-07") else t["track"]


def group(t):
    if stream(t) == "专项":
        return "OS 存储与网络专项"
    return t["track"] + "-" + t["phase"]


def summary(tasks):
    groups = {}
    for t in tasks.values():
        groups.setdefault(group(t), []).append(t)
    groups["合计"] = list(tasks.values())
    yield "| 路线 | 总数 | " + " | ".join(LABELS.values()) + " | 验收率 |"
    yield "|---" + "|---:" * (len(LABELS) + 2) + "|"
    for label, items in groups.items():
        count = Counter(t["effective"] for t in items)
        cells = " | ".join(str(count[s]) for s in LABELS)
        yield f"| {label} | {len(items)} | {cells} | {count['VERIFIED']/len(items):.1%} |"


def reason(t):
    parts = []
    if t["blocker"]:
        parts.append(t["blocker"])
    if t["changed"]:
        parts.append("变更 " + "、".join(t["changed"]))
    if t["waiting"]:
        parts.append("等待 " + "、".join(t["waiting"]))
    return "。".join(parts)


def action(t):
    if t["effective"] == "RECHECK":
        return "复验 " + (reason(t) or t["next_action"])
    if t["effective"] == "VERIFIED":
        return "已验收"
    return reason(t) or t["next_action"]


def next_tasks(tasks):
    # Resume existing work first, then show the earliest available round per track.
    # Optional storage/network work must not hide later OS milestones.
    for track in ("OS", "HV", "专项"):
        ready = [t for t in tasks.values()
                 if stream(t) == track
                 and not t["waiting"] and t["effective"] not in ("BLOCKED", "VERIFIED")]
        if not ready:
            if track != "专项":
                yield f"- {track} 暂无可执行任务"
            continue
        first = min(t["round"] for t in ready)
        ready.sort(key=lambda t: (t["effective"] == "TODO", t["round"], t["priority"], t["id"]))
        for t in ready:
            if t["round"] == first or t["effective"] != "TODO":
                yield f"- {track} · {t['id']} {t['title']} · {LABELS[t['effective']]} · {action(t)}"


def alerts(tasks):
    for t in tasks.values():
        if t["effective"] in ("BLOCKED", "RECHECK"):
            yield f"- {t['id']} {LABELS[t['effective']]} · {action(t)}"


def details(t):
    yield f"{t['id']} {t['title']} · {t['effective']} · 第 {t['round']} 轮"
    yield "依赖  " + ("、".join(t["depends_on"]) or "无")
    yield "进展  " + t["finding"]
    yield "下一步  " + t["next_action"]
    if reason(t):
        yield "注意  " + reason(t)
    yield "验收条件"
    yield from ("  - " + item for item in t["acceptance"])
    yield "验证计划"
    for layer, label in LAYERS.items():
        spec = t["verification"][layer]
        yield f"  - {label} · {OUTCOMES[t['checks'][layer]]} · {spec.get('check') or spec['reason']}"
        for path in spec.get("files", []):
            yield f"    {path}"
    yield "关联文件"
    yield from ("  - " + path for path in t["sources"])
    if t["implementation_commit"]:
        yield "实现版本  " + t["implementation_commit"]
    if t["evidence"]:
        yield "实测版本  " + t["verified_commit"]
        yield "验收记录  " + str(CONFIG.parent / "evidence" / t["evidence"])


def verification_summary(tasks):
    yield "| 验证项 | 必需任务 | 通过 | 失败 | 待复验 | 待测 | 不适用 |"
    yield "|---|---:|---:|---:|---:|---:|---:|"
    for key, label in LAYERS.items():
        counts = Counter(t["checks"][key] for t in tasks.values())
        values = [len(tasks) - counts["NA"]] + [counts[x] for x in ("PASS", "FAIL", "RECHECK", "TODO", "NA")]
        yield f"| {label} | " + " | ".join(map(str, values)) + " |"


def matrix(tasks):
    lines = ["# SMROS 测试与证明看板", "", "<!-- 由 make os-update 生成 -->", "",
             "[开发进度](OS_TASKS.md) · [实测基线](OS_BASELINE.md) · [验证方法](OS_VALIDATION.md) · [证据格式](roadmap/evidence/README.md)", "",
             "按任务统计验收证据。待测表示尚无本轮证据。破折号表示不适用，具体原因见任务详情。"
             "本地代码覆盖率与串口里程碑请用 `make os-coverage` 查看。", "",
             *verification_summary(tasks), "", "## 逐项结果", "",
             "| 任务 | 进度 | " + " | ".join(LAYERS.values()) + " | 证据 |",
             "|---|---|" + "---|" * (len(LAYERS) + 1)]
    for t in tasks.values():
        link = f"[记录](roadmap/evidence/{t['evidence']})" if t["evidence"] else "—"
        values = [OUTCOMES[t["checks"][key]] for key in LAYERS]
        lines.append(f"| {t['id']} {t['title']} | {LABELS[t['effective']]} | " +
                     " | ".join(values) + f" | {link} |")
    lines += ["", "## 证明与并发验证范围", "",
              "以下为计划验证的性质。测试场景、关联文件和豁免理由可用 `make os-task ID=P0-01` 查询。", "",
              "| 任务 | 形式化证明 | 并发模型 |", "|---|---|---|"]
    for t in tasks.values():
        cells = []
        for key in ("formal_proof", "concurrency_model"):
            spec = t["verification"][key]
            cells.append((spec.get("check") or "不适用 · " + spec["reason"]).replace("|", "\\|"))
        lines.append(f"| {t['id']} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def board(tasks):
    lines = ["# SMROS 开发进度", "",
             "<!-- 自动生成，请编辑 roadmap/tasks.yml 后运行 make os-update -->", "",
             "[路线与维护说明](OS_ROADMAP.md) · [任务清单](roadmap/tasks.yml) · "
             "[验证看板](OS_VERIFICATION.md) · [实测基线](OS_BASELINE.md) · [完整性评估](OS_COMPLETENESS.md)", "",
             "仅计入当前有效的已验收任务。P2、P3 尚未拆分。运行 `make os-status` 查看工作区实时进度。", "",
             *summary(tasks), "", "## 下一批可执行任务", "", *next_tasks(tasks), "",
             "## 阻塞与复验", "", *(list(alerts(tasks)) or ["暂无。"]), "",
             "## 任务明细", "", "用 `make os-task ID=P0-01` 查看单项验收条件和依赖文件。"]
    for track in ("OS", "HV"):
        lines += ["", "### " + ("通用操作系统" if track == "OS" else "硬件虚拟化"), "",
                  "| 编号 | 轮次 | 任务 | 有效状态 | 前置任务 | 当前进展 | 下一步 | 实现与验收 |",
                  "|---|---:|---|---|---|---|---|---|"]
        for t in tasks.values():
            if t["track"] != track:
                continue
            evidence = t["implementation_commit"] or "—"
            if t["evidence"]:
                evidence += f" [记录](roadmap/evidence/{t['evidence']})"
            cells = [t["id"], str(t["round"]), t["title"], LABELS[t["effective"]],
                     "、".join(t["depends_on"]) or "—", t["finding"], action(t), evidence]
            lines.append("| " + " | ".join(c.replace("|", "\\|").replace("\n", " ")
                                             for c in cells) + " |")
    return "\n".join(lines) + "\n"


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["status", "next", "task", "update", "check", "coverage"])
    parser.add_argument("id", nargs="?")
    args = parser.parse_args()
    tasks = load_tasks()
    if args.command == "task":
        require(args.id in tasks, "请指定有效任务，例如 make os-task ID=P0-01")
        print(*details(tasks[args.id]), sep="\n")
    elif args.command == "coverage":
        from roadmap_coverage import local_reports
        print(*verification_summary(tasks), "", *local_reports(), sep="\n")
    elif args.command == "next":
        print(*next_tasks(tasks), sep="\n")
    elif args.command == "status":
        print(*summary(tasks), "", *alerts(tasks), *next_tasks(tasks), sep="\n")
    else:
        for t in tasks.values():
            if t["effective"] == "RECHECK" or t["changed"]:
                prefix = f"::warning file={CONFIG}::" if os.getenv("GITHUB_ACTIONS") else "WARN "
                print(prefix + t["id"] + " " + action(t))
        for path, expected in [(BOARD, board(tasks)), (MATRIX, matrix(tasks))]:
            if args.command == "update":
                path.write_text(expected, encoding="utf-8")
                print(f"已生成 {path}")
            else:
                require(path.is_file() and path.read_text(encoding="utf-8") == expected,
                        f"{path} 缺失或已过期，请运行 make os-update")
        if args.command == "check":
            print(f"进度与验收记录检查通过，共 {len(tasks)} 项。静态检查不重跑实验。")


if __name__ == "__main__":
    os.chdir(ROOT)
    try:
        run()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Git 校验失败，请核对提交和历史完整性。{exc.stderr.strip()}")
    except (OSError, ValueError) as exc:
        sys.exit(f"ERROR {exc}")
