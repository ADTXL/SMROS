#!/usr/bin/env python3
"""Exercise the public checker CLI against isolated Git history and worktrees."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = "scripts/check-learning-docs.py"


class Lessons(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        (self.root / "scripts").mkdir()
        shutil.copyfile(Path(__file__).with_name("check-learning-docs.py"), self.root / SCRIPT)
        self.docs = self.root / "docs/learning"
        self.docs.mkdir(parents=True)
        self.index = self.docs / "README.md"
        self.index.write_text("<!-- learning-status:start -->\n<!-- learning-status:end -->\n")
        self.config = self.docs / "dependencies.yml"
        self.config.write_text("chapters:\n  - document: 01-demo.md\n    sources: [src/demo.rs]\n")
        self.src = self.root / "src/demo.rs"
        self.src.parent.mkdir()
        self.src.write_text('pub extern "C" fn hello() {\n    print();\n}\n')
        self.git("init", "-q")
        self.git("add", "src")
        self.git("commit", "-qm", "initial")
        self.base = self.git("rev-parse", "HEAD")
        self.lesson = self.docs / "01-demo.md"
        self.lesson.write_text(f'''---
title: 问候
chapter: "01"
architecture: AArch64
last_reviewed_commit: "{self.base}"
last_verified_commit: null
verified_platform: null
status: reviewed
---

# 第 01 课　问候

[hello](../../src/demo.rs#L1 "fn:hello")
<!-- source: src/demo.rs -->
```rust
print();
```
''')
        self.check("--fix")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=self.root, env=self.env, text=True).strip()

    def check(self, *args, ok=True):
        proc = subprocess.run([sys.executable, SCRIPT, *args], cwd=self.root,
                              env=self.env, capture_output=True, text=True)
        output = proc.stdout + proc.stderr
        self.assertNotIn("Traceback", output)
        self.assertEqual(proc.returncode, 0 if ok else 1, output)
        return output

    def test_read_only_then_idempotent_repair(self):
        before = self.lesson.read_text()
        self.src.write_text("// fn hello() is not a definition\n" + self.src.read_text())
        self.assertIn("#L2", self.check(ok=False))
        self.assertEqual(before, self.lesson.read_text())
        self.check("--fix")
        self.assertEqual(before.replace("#L1", "#L2"), self.lesson.read_text())
        self.assertNotIn("已更新", self.check("--fix"))
        self.assertIn("待复核", self.check())

    def test_missing_and_ambiguous_symbols_never_rewritten(self):
        before = self.lesson.read_text()
        self.src.write_text(self.src.read_text().replace("hello", "hello_world"))
        self.assertIn("匹配 0 行", self.check("--fix", ok=False))
        self.src.write_text(self.src.read_text() + "fn hello() {}\nfn hello() {}\n")
        self.assertIn("匹配 2 行", self.check("--fix", ok=False))
        self.assertEqual(before, self.lesson.read_text())

    def test_unchanged_line_numbers_still_warn_after_commit(self):
        self.src.write_text(self.src.read_text() + "// new behavior\n")
        self.git("commit", "-qam", "change")
        self.env["GITHUB_ACTIONS"] = "true"
        self.assertIn("::warning file=docs/learning/01-demo.md::待复核", self.check())
        self.lesson.write_text(self.lesson.read_text().replace(self.base, self.git("rev-parse", "HEAD")))
        self.assertNotIn("待复核", self.check("--fix"))

    def test_unrelated_diff_is_quiet(self):
        (self.root / "other").write_text("new")
        self.git("add", "other")
        self.assertNotIn("待复核", self.check())

    def test_verification_requires_evidence(self):
        self.lesson.write_text(self.lesson.read_text().replace("status: reviewed", "status: verified"))
        self.assertIn("实测版本", self.check(ok=False))
        self.lesson.write_text(self.lesson.read_text().replace("commit: null", f'commit: "{self.base}"')
                               .replace("platform: null", "platform: QEMU"))
        self.assertIn("状态表", self.check(ok=False))
        self.check("--fix")
        self.assertIn("已实测", self.index.read_text())

    def test_removed_file_and_undeclared_source(self):
        (self.src.parent / "other.rs").write_text("")
        self.config.write_text(self.config.read_text().replace("demo.rs", "other.rs"))
        self.assertIn("未登记", self.check(ok=False))
        self.config.write_text(self.config.read_text().replace("other.rs", "missing.rs"))
        self.assertIn("文件不存在", self.check(ok=False))

    def test_unregistered_lesson(self):
        (self.docs / "02-more.md").write_text("draft")
        self.assertIn("dependencies.yml", self.check(ok=False))

    def test_broken_links_and_heading(self):
        base = self.lesson.read_text()
        for url in ("nosuch.md", "README.md#missing", "../../src/demo.rs#L1"):
            with self.subTest(url=url):
                self.lesson.write_text(base + f"[bad]({url})\n")
                self.check(ok=False)

    def test_snippet_mismatch(self):
        self.src.write_text(self.src.read_text().replace("print();", "log();"))
        self.assertIn("代码片段", self.check("--fix", ok=False))

    def test_excerpt_order_and_trace(self):
        self.lesson.write_text(self.lesson.read_text() + """
<!-- excerpt: src/demo.rs -->
```asm
print(); // simplified
}
```
<!-- trace -->
```asm
historical data
```
""")
        self.check()
        self.lesson.write_text(self.lesson.read_text().replace("print(); // simplified\n}", "}\nprint();"))
        self.assertIn("代码片段", self.check(ok=False))

    def test_template_can_be_registered_without_fake_verification(self):
        template = Path(__file__).resolve().parents[1] / "docs/learning/TEMPLATE.md"
        (self.docs.parent / "fork").mkdir()
        (self.docs.parent / "fork/LEARNING_DOCS.md").write_text("# Maintenance")
        shutil.copyfile(template, self.docs / "02-more.md")
        self.config.write_text(self.config.read_text() + "  - document: 02-more.md\n    sources: [src/demo.rs]\n")
        self.check("--fix")
        self.assertIn("草稿", self.index.read_text())
        self.check()

    def test_failed_fix_does_not_partially_update(self):
        self.src.write_text("// moved\n" + self.src.read_text())
        original = self.lesson.read_bytes()
        self.index.write_text(self.index.read_text() + "[broken](missing.md)\n")
        self.check("--fix", ok=False)
        self.assertEqual(original, self.lesson.read_bytes())

    def test_invalid_revision(self):
        self.lesson.write_text(self.lesson.read_text().replace(self.base, "HEAD"))
        self.assertIn("无效的版本号", self.check(ok=False))


if __name__ == "__main__":
    unittest.main(verbosity=2)
