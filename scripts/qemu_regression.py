#!/usr/bin/env python3
"""Run independent cold boots against one existing AArch64 kernel image."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
# vCPUs, scheduler placement, timeout (seconds)
CASES = {
    "1-cpu0": (1, "cpu0", 40),
    "4-cpu0": (4, "cpu0", 40),
    "4-rr": (4, "rr", 90),
    "zx-first": (4, None, 40),
}
SMP = "run /shared/n6_smp_stress.elf"
ZX = "run /shared/n6_zx_smoke.elf"


def match_int(pattern, text):
    match = re.search(pattern, text, re.M)
    return int(match[1]) if match else None


def analyze(case, serial, rc):
    cpus, place, _ = CASES[case]
    online = match_int(r"^Online CPUs: (\d+)/", serial)
    exits = re.findall(r"^\s*exit code: (-?\d+) \(([^)]+)\)", serial, re.M)
    guest_exit = int(exits[0][0]) if len(exits) == 1 else None
    mask = match_int(r"cpus_mask=(\d+)", serial)
    errors = []
    if rc:
        errors.append("deadline" if rc == 124 else "smoke failed")
    if online != cpus:
        errors.append("unexpected online CPU count")
    if place and f"scheduler place set to {place}\n" not in serial:
        errors.append("placement not confirmed")
    if exits != [("0", "success")] or serial.find("exit code:") < serial.find("run: process finished"):
        errors.append("missing or unsuccessful guest exit")
    if place:
        stages = [
            ("begin", r"SMPSTRESS begin$"),
            ("S1", r"SMPSTRESS S1 ok$"),
            ("S2", r"SMPSTRESS S2 ok$"),
            ("S3", r"SMPSTRESS ok threads=8 yield=512 pipe_rounds=800 cpus_mask=\d+$"),
        ]
        if mask is not None and (mask <= 0 or mask >= 1 << cpus or (place == "cpu0" and mask != 1)):
            errors.append("invalid S1 CPU mask")
    else:
        stages = [("begin", r"ZXSMOKE begin$"), ("rounds=64", r"ZXSMOKE ok rounds=64$")]
    last = "boot" if online is not None else None
    offset = 0
    for name, pattern in stages + [("finished", r"run: process finished$")]:
        match = re.search(pattern, serial[offset:], re.M)
        if not match:
            errors.append(f"missing or out of order: {name}")
            break
        last = name
        offset += match.end()
    failure = re.search(r"(?:ZXSMOKE FAIL|SMPSTRESS FAIL|The futex facility|\[FAIL\]|KERNEL PANIC).*", serial)
    if failure:
        errors.append(failure[0])
    return dict(status="FAIL" if errors else "PASS", errors=errors, online_cpus=online,
                s1_cpu_mask=mask, last_stage=last, guest_exit=guest_exit, smoke_exit=rc)


def snapshot(serial):
    # Restrict parsing to the TID table. The preceding process list has
    # different columns and may include names that look like thread states.
    serial = re.split(r"TID +PID +State +Name +CPU", serial)[-1]
    rows = re.findall(r"^ *([0-9]+) +\d+ +(\w+) +(\w+) +([0-9*]+) +", serial, re.M)
    return dict(threads=[dict(tid=int(tid), state=state, name=name, cpu=cpu)
                         for tid, state, name, cpu in rows],
                ps_complete=" thread(s)" in serial,
                sched_complete="spurious_signal_wakes=" in serial)


def run_case(case, directory, image, timeout=None):
    cpus, place, default = CASES[case]
    seconds = timeout or default
    commands = [f"sched place {place}", SMP] if place else [ZX]
    directory.mkdir()
    log = directory / "serial.log"
    started = time.monotonic()
    # Wait for the guest exit even if a success marker is missing. The parser
    # checks the full sequence independently of the transport's exit status.
    with tempfile.TemporaryDirectory(prefix="smros-fxfs-") as disk:
        env = {**os.environ, "ARCH": "aarch64-unknown-none", "KERNEL_IMAGE": str(image),
               "QEMU_SMP": str(cpus), "FXFS_DISK": str(Path(disk) / "fresh.img"),
               "SMROS_ST_COMMANDS": "\n".join(commands), "SMROS_ST_LOG": str(log),
               "SMROS_ST_TIMEOUT": str(seconds), "SMROS_ST_DIAGNOSTICS": "1",
               "SMROS_ST_REQUIRED_PATTERNS": "run: process finished|exit code:"}
        env.pop("SMROS_ST_FATAL_REGEX", None)
        with (directory / "driver.log").open("w") as out:
            proc = subprocess.run(["bash", "scripts/smoke-qemu.sh"], cwd=ROOT, env=env,
                                  stdout=out, stderr=subprocess.STDOUT)
    driver = (directory / "driver.log").read_text(errors="replace")
    serial = log.read_text(errors="replace") if log.exists() else ""
    before = Path(str(log) + ".deadline")
    result = analyze(case, before.read_text(errors="replace") if before.exists() else serial,
                     proc.returncode)
    if proc.returncode == 124:
        result["diagnostics"] = snapshot(serial)
    for key in ("git_head", "git_dirty", "qemu_argv", "utc"):
        match = re.search("^" + key + "=(.*)$", driver, re.M)
        result[key] = match[1].strip() if match else None
    result["git_dirty"] = result["git_dirty"] == "true" if result["git_dirty"] else None
    revision = re.search(r"^smros_commit=(.*)$", serial, re.M)
    result.update(case=case, commands=commands, timeout_s=seconds, vcpus=cpus,
                  placement=place, elapsed_s=round(time.monotonic() - started, 3),
                  image_commit=revision[1] if revision else None)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--timeout", type=int, help="override per-case deadline in seconds")
    parser.add_argument("--output", type=Path, default=ROOT / "target/qemu-regression")
    args = parser.parse_args()
    if args.timeout is not None and args.timeout < 1:
        parser.error("timeout must be positive")
    image = Path(os.environ.get("KERNEL_IMAGE", ROOT / "kernel8.img")).resolve()
    if not image.is_file():
        parser.error(f"missing image {image}")
    digest = hashlib.sha256()
    with image.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    sha = digest.hexdigest()
    args.output.mkdir(exist_ok=True, parents=True)
    root = Path(tempfile.mkdtemp(dir=args.output.resolve(), prefix="run-"))
    print(f"Cold boot reports: {root}", flush=True)
    failed = False
    for case in dict.fromkeys(args.case or CASES):
        result = run_case(case, root / case, image, args.timeout)
        result["image_sha256"] = sha
        (root / case / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        failed |= result["status"] != "PASS"
        line = ("{case} {status} online={online_cpus} last={last_stage} "
                "guest_exit={guest_exit} smoke_exit={smoke_exit} elapsed={elapsed_s}s").format(**result)
        print(line, result["errors"], flush=True)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
                print(f"- `{line}`", file=summary)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
