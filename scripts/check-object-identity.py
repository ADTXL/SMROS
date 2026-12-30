#!/usr/bin/env python3
"""P0-01: check repeated EL0 operations and quiescent cap audit snapshots."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
AUDIT = "cap audit result=PASS"
ZX = "ZXSMOKE ok rounds=64"
TRANSFER = "CASE channel-transfer-dup RESULT PASS rejected-intact"
RACE = "SMP7 handle PASS wins=1 rounds=100 cpus_mask=15"
FIELDS = ("live", "zombie", "revoked", "retired", "slots", "vmos", "events", "channels", "signals")


def check(serial):
    # A cold first command is covered independently by qemu_regression.py.
    # Here both snapshots must be taken while no test process is running.
    if re.search(r"\bFAIL\b|KERNEL PANIC|\[PANIC\]|ELF launch-failed", serial):
        raise ValueError("guest failure")
    if not re.search(r"^Online CPUs: 4/", serial, re.M):
        raise ValueError("four online CPUs required")
    audits = re.findall(r"cap audit result=.*", serial)
    if len(audits) != 2 or any(not a.startswith(AUDIT + " ") for a in audits):
        raise ValueError("expected two successful audits")
    counts = []
    for audit in audits:
        stats = dict(re.findall(r"(\w+)=(\w+)", audit))
        if stats.get("tables") != "checked" or any(stats.get(k) != "0" for k in
                ("violations", "unreferenced", "dangling_objects")):
            raise ValueError("incomplete or inconsistent audit")
        counts.append({key: int(stats[key]) for key in FIELDS})
    if counts[0] != counts[1]:
        raise ValueError(f"live resources changed: {counts}")
    milestones = re.findall(
        r"cap audit result=PASS|CASE channel-transfer-dup RESULT [^\n]+|"
        r"scheduler place set to \w+|ZXSMOKE ok rounds=\d+|SMP7 handle PASS[^\n]*|"
        r"run: process finished|exit code: [^\n]+", serial)
    expected = [AUDIT, TRANSFER]
    for result in (ZX, ZX, RACE):
        if result == RACE:
            expected.append("scheduler place set to rr")
        expected.extend([result, "run: process finished", "exit code: 0 (success)"])
    if milestones != expected + [AUDIT]:
        raise ValueError(f"missing or unexpected guest results: {milestones}")
    return counts[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, help="only validate an existing serial log")
    parser.add_argument("--output", type=Path, default=ROOT / "target" / "p0-01")
    args = parser.parse_args()
    log = args.log
    if log is None:
        output = args.output.resolve()
        output.mkdir(exist_ok=True, parents=True)
        run = Path(tempfile.mkdtemp(dir=output))
        log = run / "serial.log"
        print(f"Serial log: {log}", flush=True)
        # The final stat is a unique marker after the second audit.
        commands = ["cap audit", "sectest channel-transfer-dup",
                    "run /shared/n6_zx_smoke.elf", "run /shared/n6_zx_smoke.elf",
                    "sched place rr", "run /shared/s7_handle_race.elf", "cap audit", "cap stat"]
        with tempfile.TemporaryDirectory() as temp:
            env = {**os.environ, "ARCH": "aarch64-unknown-none", "QEMU_SMP": "4",
                   "SMROS_ST_COMMANDS": "\n".join(commands), "SMROS_ST_LOG": str(log),
                   "SMROS_ST_REQUIRED_PATTERNS": "cap stat used=", "SMROS_ST_DIAGNOSTICS": "1",
                   "FXFS_DISK": str(Path(temp) / "fresh.img")}
            completed = subprocess.run(["bash", "scripts/smoke-qemu.sh"], env=env, cwd=ROOT)
            if completed.returncode:
                return completed.returncode
    try:
        counts = check(log.read_text(errors="replace"))
    except (ValueError, KeyError) as error:
        print(f"P0-01 FAIL: {error}")
        return 1
    print(f"P0-01 PASS: 128 ZX rounds, 100 close races, unchanged counts {counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
