#!/usr/bin/env python3
"""Serial peer for the cold-boot runner. Reject unexpected command order."""

import os
import sys

mode = os.environ["FAKE_MODE"]
cpus = int(sys.argv[sys.argv.index("-smp") + 1])
print(f"Online CPUs: {cpus}/4")
print("smros_commit=abc1234")
command = input("smros:/> ")
print(command)
if mode == "zx":
    assert command == "run /shared/n6_zx_smoke.elf"
    print("ZXSMOKE begin\nZXSMOKE FAIL step=20")
    print("run: process finished\n  exit code: 1 (failure)", flush=True)
else:
    assert command in ("sched place cpu0", "sched place rr")
    print("scheduler place set to", command.split()[-1])
    assert input("smros:/> ") == "run /shared/n6_smp_stress.elf"
    print("SMPSTRESS begin\nSMPSTRESS S1 ok", flush=True)
    if mode != "missing":
        print("SMPSTRESS S2 ok", flush=True)
    if mode == "timeout":
        assert input("smros:/> ") == "ps"
        # A tardy success must not be attributed to the pre-timeout run.
        print("SMPSTRESS ok threads=8 yield=512 pipe_rounds=800 cpus_mask=3")
        print("run: process finished\n  exit code: 0 (success)")
        print("  TID  PID  State  Name  CPU  Bind")
        print("    2    1  Blocked  run_elf  0  0")
        print("  Total: 1 thread(s)")
        assert input("smros:/> ") == "sched stat"
        print("sched stat configured_cpus=4 online_cpus=4\nspurious_signal_wakes=0", flush=True)
    else:
        print("SMPSTRESS ok threads=8 yield=512 pipe_rounds=800 cpus_mask=1")
        print("run: process finished\n  exit code: 0 (success)", flush=True)
sys.stdin.read()
