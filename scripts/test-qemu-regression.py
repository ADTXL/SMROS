#!/usr/bin/env python3
"""Unit and fake-QEMU integration coverage for the P0-06 cold boots."""

import json
import os
import runpy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import qemu_regression as runner


GOOD = """Online CPUs: 4/4
scheduler place set to cpu0
SMPSTRESS begin
smros:/> SMPSTRESS S1 ok
SMPSTRESS S2 ok
SMPSTRESS ok threads=8 yield=512 pipe_rounds=800 cpus_mask=1
run: process finished
  exit code: 0 (success)
"""


class ParseTests(unittest.TestCase):
    def test_required_sequence(self):
        self.assertEqual(runner.analyze("4-cpu0", GOOD, 0)["status"], "PASS")
        for old, new in [("4/4", "1/4"), ("cpu0", "rr"), ("S1 ok", "S2 ok"),
                         ("800", "8000"), ("mask=1", "mask=3"), ("finished", ""),
                         ("0 (success)", "1 (failure)"), ("exit code:", "exit:")]:
            with self.subTest(old=old):
                self.assertEqual(runner.analyze("4-cpu0", GOOD.replace(old, new), 0)["status"], "FAIL")

    def test_early_exit_is_not_a_timeout(self):
        serial = GOOD.split("SMPSTRESS S1")[0] + (
            "The futex facility returned an unexpected error code.\n"
            "run: process finished\n  exit code: 134 (failure)\n")
        result = runner.analyze("4-rr", serial.replace("cpu0", "rr"), 1)
        self.assertEqual(result["guest_exit"], 134)
        self.assertEqual(result["last_stage"], "begin")
        self.assertNotIn("deadline", result["errors"])
        self.assertEqual(result["status"], "FAIL")

    def test_silent_shell_does_not_supply_a_snapshot(self):
        captured = runner.snapshot("smros:/> SMPSTRESS S2 ok\n")
        self.assertFalse(captured["ps_complete"] or captured["sched_complete"])
        self.assertEqual(captured["threads"], [])

    def test_smoke_failure_overrides_complete_guest_log(self):
        for rc in [1, 124]:
            self.assertEqual(runner.analyze("4-cpu0", GOOD, rc)["status"], "FAIL")

    def test_zx_round_count(self):
        serial = "Online CPUs: 4/4\nZXSMOKE begin\nZXSMOKE ok rounds=64\n" + GOOD[GOOD.index("run:"):]
        self.assertEqual(runner.analyze("zx-first", serial, 0)["status"], "PASS")
        self.assertEqual(runner.analyze("zx-first", serial.replace("64", "640"), 0)["status"], "FAIL")


class IdentityLogTests(unittest.TestCase):
    def test_resource_and_stale_handle_gate(self):
        gate = runpy.run_path(str(runner.ROOT / "scripts/check-object-identity.py"))
        audit = ("cap audit result=PASS cpu=0 live=3 zombie=0 revoked=0 free=9 retired=0 "
                 "tables=checked slots=3 violations=0 unreferenced=0 dangling_objects=0 "
                 "vmos=0 events=0 channels=0 signals=0")
        exit_ok = "run: process finished\n  exit code: 0 (success)"
        serial = "\n".join(["Online CPUs: 4/4", audit, "CASE channel-transfer-dup RESULT PASS rejected-intact",
                            "ZXSMOKE ok rounds=64", exit_ok, "ZXSMOKE ok rounds=64", exit_ok,
                            "scheduler place set to rr", "SMP7 handle PASS wins=1 rounds=100 cpus_mask=15",
                            exit_ok, audit])
        self.assertEqual(gate["check"](serial)["live"], 3)
        for before, after in [("signals=0", "signals=1"), ("tables=checked", "tables=skipped"),
                              ("cpus_mask=15", "cpus_mask=1"), ("CPUs: 4/", "CPUs: 1/"),
                              ("set to rr", "set to cpu0"), ("wins=1", "wins=2"), ("rounds=100", "rounds=99"),
                              ("rejected-intact", "unexpected"), ("violations=0", "violations=1"),
                              ("exit code: 0", "exit code: 1"), ("events=0", "events=1")]:
            with self.subTest(mutation=after), self.assertRaises(ValueError):
                gate["check"](serial.replace(before, after, 1))


class ColdBootTests(unittest.TestCase):
    def run_fake(self, mode, *cases):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            image = output / "kernel8.img"
            image.write_bytes(b"fake")
            env = {**os.environ, "FAKE_MODE": mode, "KERNEL_IMAGE": str(image),
                   "QEMU_SYSTEM": str(runner.ROOT / "scripts/testdata/fake-qemu-regression.py"),
                   "GITHUB_STEP_SUMMARY": str(output / "summary")}
            cmd = [sys.executable, str(runner.ROOT / "scripts/qemu_regression.py"),
                   "--output", tmp, "--timeout", "6"]
            for case in cases:
                cmd.extend(["--case", case])
            done = subprocess.run(cmd, env=env, capture_output=True, timeout=40, text=True)
            self.assertEqual(done.returncode, int(mode != "pass"), done.stderr + done.stdout)
            results = {}
            for case in cases:
                folder = next(output.glob("run-*/" + case))
                result = json.loads((folder / "result.json").read_text())
                self.assertIn(case + " " + result["status"], (output / "summary").read_text())
                self.assertIn("-smp " + str(runner.CASES[case][0]), result["qemu_argv"])
                self.assertEqual(result["image_commit"], "abc1234")
                results[case] = result
            return results

    def test_cpu0_fresh_disks(self):
        results = self.run_fake("pass", "1-cpu0", "4-cpu0")
        drives = [r["qemu_argv"].split("-drive ")[1].split(" ")[0] for r in results.values()]
        self.assertNotEqual(*drives)

    def test_missing_stage_even_with_success_exit(self):
        results = self.run_fake("missing", "1-cpu0", "4-cpu0")
        for result in results.values():
            self.assertEqual(result["guest_exit"], 0)
            self.assertEqual(result["last_stage"], "S1")
            self.assertEqual(result["status"], "FAIL")

    def test_first_command_failure(self):
        result = self.run_fake("zx", "zx-first")["zx-first"]
        self.assertIn("ZXSMOKE FAIL step=20", result["errors"])
        self.assertEqual(result["guest_exit"], 1)

    def test_timeout_keeps_original_progress_and_captures_waiters(self):
        result = self.run_fake("timeout", "4-rr")["4-rr"]
        self.assertEqual(result["smoke_exit"], 124)
        self.assertEqual(result["last_stage"], "S2")
        self.assertIsNone(result["guest_exit"])
        snapshot = result["diagnostics"]
        self.assertTrue(snapshot["ps_complete"] and snapshot["sched_complete"])
        self.assertEqual(snapshot["threads"], [dict(tid=2, name="run_elf", state="Blocked", cpu="0")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
