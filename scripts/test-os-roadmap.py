#!/usr/bin/env python3
"""Exercise the roadmap CLI offline, using an isolated Git history per case."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path("scripts/check-os-roadmap.py")
CONFIG = Path("docs/fork/roadmap/tasks.yml")


class Coverage(unittest.TestCase):
    def test_planned_ids(self):
        tasks = yaml.safe_load((ROOT / CONFIG).read_text(encoding="utf-8"))["tasks"]
        expected = {f"{prefix}-{n:02}" for prefix, count in
                    [("P0", 6), ("P1", 7), ("HV-P0", 5), ("HV-P1", 6)]
                    for n in range(1, count + 1)}
        self.assertEqual(expected, {item["id"] for item in tasks})


class Roadmap(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env["GIT_CONFIG_GLOBAL"] = os.devnull
        self.env["GIT_CONFIG_NOSYSTEM"] = "1"
        for name in ("ST_COVERAGE_DIR", "SMROS_COVERAGE_DIR", "SMROS_ST_PROMPT",
                     "SMROS_ST_REQUIRED_PATTERNS"):
            self.env.pop(name, None)
        (self.root / "scripts").mkdir()
        shutil.copy(ROOT / SCRIPT, self.root / SCRIPT)
        shutil.copy(ROOT / "scripts/roadmap_coverage.py", self.root / "scripts")
        self.config = self.root / CONFIG
        self.board = self.config.parents[1] / "OS_TASKS.md"
        self.records = self.config.parent / "evidence"
        self.records.mkdir(parents=True)
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.tasks = []
        for i in (1, 2):
            path = f"source-{i}"
            (self.root / path).write_text("baseline")
            layers = ("unit_tests", "integration_tests", "system_tests", "formal_proof",
                      "concurrency_model", "documentation")
            plan = {k: dict(required=True, check=k, files=[path]) for k in layers}
            self.tasks.append(dict(verification=plan, id=f"P0-0{i}", title=f"任务 {i}", track="OS", phase="P0",
                                   round=i, priority=1, status="TODO", finding="调查中",
                                   next_action="测试", depends_on=[] if i == 1 else ["P0-01"],
                                   sources=[path], acceptance=["运行", "回收"],
                                   implementation_commit=None, evidence=None, blocker=None))
        self.git("add", "source-1", "source-2")
        self.git("commit", "-qm", "initial")
        self.base = self.git("rev-parse", "HEAD")
        self.save()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root,
                                       env=self.env, text=True).strip()

    def save(self):
        self.config.write_text(yaml.safe_dump({"tasks": self.tasks}), encoding="utf-8")

    def cli(self, *args, error=None):
        out = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.root,
                             env=self.env, capture_output=True, text=True)
        if error is None:
            self.assertEqual(0, out.returncode, out.stderr)
        else:
            self.assertNotEqual(0, out.returncode)
            self.assertIn(error, out.stderr)
            self.assertNotIn("Traceback", out.stderr)
        return out.stdout

    def verify(self, index=0, **overrides):
        task = self.tasks[index]
        task.update(status="VERIFIED", implementation_commit=self.base,
                    evidence=task["id"] + "-01.yml")
        record = dict(task=task["id"], verified_commit=self.base, platform="QEMU",
                      command="run app", image_sha256="a" * 64, problem="timeout",
                      cause="wait", change="wake", limitations="1 CPU", learning="10",
                      results={c: dict(status="PASS", output="exit 0") for c in task["acceptance"]})
        record["checks"] = {key: dict(status="PASS", check=spec["check"], command="make test",
                                      output="ok") for key, spec in task["verification"].items()
                            if spec["required"]}
        record.update(overrides)
        (self.records / task["evidence"]).write_text(yaml.safe_dump(record), encoding="utf-8")
        self.save()

    def test_missing_layer_and_exemptions(self):
        plans = self.tasks[0]["verification"]
        del plans["formal_proof"]
        self.save()
        self.cli("check", error="六类")
        plans["formal_proof"] = dict(required=False, reason="")
        self.save()
        self.cli("check", error="reason")
        plans["formal_proof"]["reason"] = "script-only"
        self.verify()
        self.assertIn("script-only", self.cli("task", "P0-01"))
        self.assertIn("50.0%", self.cli("status"))
        plans["unit_tests"] = dict(required=False, reason="skip")
        self.save()
        self.cli("check", error="不允许豁免")

    def test_required_proof_cannot_be_missing_failed_or_mismatched(self):
        self.verify()
        record = yaml.safe_load((self.records / self.tasks[0]["evidence"]).read_text())
        checks = record["checks"]
        proof = checks.pop("formal_proof")
        self.verify(checks=checks)
        self.cli("check", error="未全部通过")
        proof["status"] = "FAIL"
        checks["formal_proof"] = proof
        self.verify(checks=checks)
        self.cli("check", error="未全部通过")
        proof.update(status="PASS", check="unrelated")
        self.verify(checks=checks)
        self.cli("check", error="formal_proof")

    def test_partial_record_and_stale_matrix(self):
        self.cli("update")
        self.verify(checks={"unit_tests": dict(check="unit_tests", status="PASS",
                                               command="ut", output="ok"),
                            "formal_proof": dict(check="formal_proof", status="FAIL",
                                                 command="prove", output="counterexample")})
        self.tasks[0].update(status="IMPLEMENTED")
        self.save()
        self.cli("update")
        out = self.cli("coverage")
        self.assertIn("单测 | 2 | 1 | 0", out)
        self.assertIn("形式化证明 | 2 | 0 | 1", out)
        self.assertIn("0.0%", self.cli("status"))
        (self.board.parent / "OS_VERIFICATION.md").write_text("stale")
        self.cli("check", error="OS_VERIFICATION.md")

    def test_change_to_proof_or_test_invalidates_verification(self):
        for layer in ("formal_proof", "unit_tests"):
            self.tasks[0]["verification"][layer]["files"] = ["source-2"]
            self.verify()
            self.assertIn("VERIFIED", self.cli("task", "P0-01"))
            (self.root / "source-2").write_text("changed")
            self.assertIn("RECHECK", self.cli("task", "P0-01"))
            self.assertIn("形式化证明 | 2 | 0 | 0 | 1", self.cli("coverage"))
            (self.root / "source-2").write_text("baseline")
            self.tasks[0]["verification"][layer]["files"] = ["source-1"]

    def test_verus_counts_source_files_once_and_excludes_macro_exceptions(self):
        (self.root / "src").mkdir()
        for file in ("helper.rs", "entry.S", "new.rs"):
            (self.root / "src" / file).touch()
        (self.root / "docs/VERUS_COVERAGE.md").write_text(
            "- `src/helper.rs::unproved_macro`\n  - 待证明\n"
            "## Classified Source Files\n- `src/helper.rs`\n  - 待证明\n"
            "- `src/entry.S`\n  - 公理或可信计算基\n- `src/removed.rs`\n  - 已证明\n")
        out = self.cli("coverage")
        self.assertIn("共 3 个文件", out)
        self.assertIn("未登记 1", out)
        self.assertIn("待证明 1", out)
        self.assertNotIn("已证明 1", out)

    def test_local_host_report(self):
        self.assertIn("暂无报告", self.cli("coverage"))
        report = self.root / "target/coverage/ut/html/index.html"
        report.parent.mkdir(parents=True)
        report.write_text("<table><tr><th>Filename</th><th>Line Coverage</th><th>Region Coverage</th></tr>"
                          "<tr><td>Totals</td><td><pre>85.20% (852/1000)</pre></td><td>90%</td></tr></table>")
        self.assertIn("85.20% (852/1000)", self.cli("coverage"))
        self.assertNotIn("90%", self.cli("coverage"))

    def test_it_only_is_optional_and_distinct_from_combined(self):
        self.assertNotIn("coverage-it-only", self.cli("coverage"))
        for mode, value in [("it", "88%"), ("it-only", "26%")]:
            report = self.root / f"target/coverage/{mode}/html/index.html"
            report.parent.mkdir(parents=True)
            report.write_text("<table><tr><th>File</th><th>Line Coverage</th></tr>"
                              f"<tr><td>Totals</td><td>{value}</td></tr></table>")
        out = self.cli("coverage")
        self.assertRegex(out, r"混合.*88%")
        self.assertRegex(out, r"仅集成.*26%")

    def test_report_uses_skt_contract_and_custom_patterns(self):
        log = self.root / "serial.log"
        report = self.root / "target/coverage/st/index.html"
        script = ROOT / "scripts/write-smoke-html-report.sh"
        patterns = subprocess.check_output(["bash", ROOT / "scripts/smoke-qemu.sh",
                                            "--print-required-patterns"], env=self.env,
                                           text=True).strip().split("|")
        self.assertIn("ZXSMOKE ok rounds=", patterns)
        self.assertIn("SMPSTRESS ok", patterns)
        log.write_text("\n".join(p for p in patterns if p != "SMPSTRESS ok"))
        subprocess.run(["bash", script, log, report], env=self.env, check=True, capture_output=True)
        self.assertIn(f"({len(patterns)-1}/{len(patterns)})", self.cli("coverage"))
        self.env["SMROS_ST_REQUIRED_PATTERNS"] = "ZXSMOKE ok rounds=|missing"
        subprocess.run(["bash", script, log, report], env=self.env, check=True, capture_output=True)
        self.assertIn("50.00% milestone coverage (1/2)", self.cli("coverage"))

    def test_board_read_only_and_idempotent(self):
        self.cli("check", error="os-update")
        self.assertFalse(self.board.exists())
        self.cli("update")
        before = self.board.read_bytes()
        self.cli("update")
        self.assertEqual(self.board.read_bytes(), before)
        self.cli("check")
        self.tasks[0]["finding"] = "updated"
        self.save()
        self.cli("check", error="过期")
        self.assertEqual(self.board.read_bytes(), before)

    def test_next_and_task(self):
        self.assertIn("P0-01", self.cli("next"))
        self.assertNotIn("P0-02", self.cli("next"))
        self.assertIn("等待 P0-01", self.cli("task", "P0-02"))
        self.cli("task", "absent", error="有效任务")
        self.verify()
        self.assertIn("P0-02", self.cli("next"))

    def test_duplicate_task_and_yaml_keys(self):
        self.tasks.append(self.tasks[0].copy())
        self.save()
        self.cli("update", error="重复 ID")
        self.config.write_text("tasks: []\ntasks: []\n")
        self.cli("check", error="重复 YAML")

    def test_invalid_id_status_and_source(self):
        for changes, error in [({"id": "P1-xx"}, "ID"), ({"status": "DONE"}, "未知状态"),
                               ({"sources": ["../foo"]}, "源码路径"), ({"acceptance": []}, "acceptance")]:
            with self.subTest(changes=changes):
                original = self.tasks[0].copy()
                self.tasks[0].update(changes)
                self.save()
                self.cli("update", error=error)
                self.tasks[0] = original

    def test_dependencies(self):
        self.tasks[0]["depends_on"] = ["P0-03"]
        self.save()
        self.cli("check", error="依赖不存在")
        self.tasks[0]["depends_on"] = ["P0-02"]
        self.save()
        self.cli("check", error="循环依赖")

    def test_blocked(self):
        self.tasks[0]["status"] = "BLOCKED"
        self.save()
        self.cli("check", error="blocker")
        self.tasks[0]["blocker"] = "缺日志"
        self.save()
        self.assertIn("缺日志", self.cli("status"))
        self.assertNotIn("P0-01", self.cli("next"))

    def test_implemented_needs_commit_and_does_not_count(self):
        self.tasks[0].update(status="IMPLEMENTED")
        self.save()
        self.cli("update", error="无效提交")
        self.tasks[0]["implementation_commit"] = "deadbeef"
        self.save()
        self.cli("check", error="Git")
        self.tasks[0]["implementation_commit"] = self.base
        self.save()
        self.assertIn("| 合计 | 2 | 1 | 0 | 0 | 1 | 0 | 0 | 0.0%", self.cli("status"))

    def test_missing_or_wrong_evidence(self):
        self.tasks[0].update(status="VERIFIED", implementation_commit=self.base)
        self.save()
        self.cli("check", error="evidence")
        self.tasks[0]["evidence"] = "P0-01-missing.yml"
        self.save()
        self.cli("check", error="找不到验收")
        self.verify(task="P0-02")
        self.cli("update", error="任务不匹配")
        self.verify(image_sha256="missing")
        self.cli("check", error="SHA256")

    def test_results(self):
        self.verify(results={})
        self.cli("update", error="逐条匹配")
        for status, output in [("FAIL", "error"), ("PASS", " ")]:
            self.verify(results={s: dict(status=status, output=output)
                                 for s in self.tasks[0]["acceptance"]})
            self.cli("update", error="实际输出")

    def test_implementation_after_test(self):
        self.verify()
        (self.root / "source-1").write_text("later")
        self.git("commit", "-qam", "later")
        self.tasks[0]["implementation_commit"] = self.git("rev-parse", "HEAD")
        self.save()
        self.cli("check", error="不包含实现")

    def test_unverified_dependency(self):
        self.verify(1)
        self.cli("update", error="前置任务")

    def test_stale_and_reverify(self):
        self.verify()
        self.verify(1)
        self.cli("update")
        self.assertIn("100.0%", self.cli("status"))
        before = self.config.read_bytes()
        (self.root / "source-1").write_text("changed")
        self.assertIn("source-1", self.cli("check", error="过期"))
        self.assertIn("RECHECK", self.cli("task", "P0-02"))
        self.assertNotIn("P0-02", self.cli("next"))
        self.cli("update")
        self.assertEqual(before, self.config.read_bytes())
        self.git("commit", "-qam", "changed")
        self.env["GITHUB_ACTIONS"] = "true"
        self.assertIn("::warning", self.cli("check"))
        self.assertIn("| 合计 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | 0.0%", self.cli("status"))
        later = self.git("rev-parse", "HEAD")
        self.verify(verified_commit=later)
        self.assertIn("50.0%", self.cli("status"))
        self.assertIn("P0-02", self.cli("next"))
        self.verify(1, verified_commit=later)
        self.assertIn("100.0%", self.cli("status"))

    def test_unrelated_and_untracked_changes(self):
        self.verify()
        (self.root / "source-2").write_text("other edit")
        self.assertIn("VERIFIED", self.cli("task", "P0-01"))
        (self.root / "new.rs").write_text("untested")
        self.tasks[0]["sources"].append("new.rs")
        self.save()
        self.assertIn("RECHECK", self.cli("task", "P0-01"))
        self.git("add", "new.rs")
        self.assertIn("RECHECK", self.cli("task", "P0-01"))

    def test_explicit_work_precedes_new_work(self):
        self.tasks[1].update(status="IN_PROGRESS", depends_on=[])
        self.save()
        rows = self.cli("next").splitlines()
        self.assertIn("P0-02", rows[0])
        self.assertIn("P0-01", rows[1])

    def test_optional_work_does_not_hide_os_milestone(self):
        self.tasks[0].update(id="P1-06", phase="P1", round=4)
        self.tasks[1].update(id="P1-02", phase="P1", round=5, depends_on=[])
        self.save()
        upcoming = self.cli("next")
        self.assertIn("P1-06", upcoming)
        self.assertIn("P1-02", upcoming)

    def test_manual_recheck_persists(self):
        self.verify()
        self.tasks[0]["status"] = "RECHECK"
        self.save()
        self.assertIn("RECHECK", self.cli("task", "P0-01"))
        self.assertIn("P0-01", self.cli("next"))


if __name__ == "__main__":
    unittest.main()
