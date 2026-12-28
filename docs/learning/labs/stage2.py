"""第 15 课。仅由 gdb-multiarch -nx -batch -x 运行，每轮自建一台无磁盘的 QEMU。"""

import subprocess
import tempfile
import time
from pathlib import Path

import gdb


ERET = 0x40200120
LOAD = ERET + 4
IPA = 0x402015A0
MARKER = 0x1122334455667788
L1, L2, L3 = 0x70000000, 0x70001000, 0x70002000
VBAR, SETUP, DATA = 0x70003000, 0x70003800, 0x70004000
VECTOR = VBAR + 0x400
BOOT_PAIR = 0x5800A3E1D69F03E0  # eret ; ldr x1, 0x402015a0
PAGE_ATTR = 0x77F  # L3 page, Normal WB, S2AP=01 (read-only), ISH, AF=1


def check(label, actual, expected):
    if actual != expected:
        raise gdb.GdbError(f"{label} 实测 {actual:#x}，预期 {expected:#x}")


def preflight():
    base = int(gdb.parse_and_eval("(unsigned long)&_start"))
    check("ELF _start", base, 0x40200000)
    if int(gdb.parse_and_eval("(unsigned long)&__stack_top")) > L1:
        raise gdb.GdbError("临时页与内核布局冲突")
    with Path("kernel8.img").open("rb") as image:
        image.seek(ERET - base)
        check("kernel8.img 的 eret 和 ldr", int.from_bytes(image.read(8), "little"), BOOT_PAIR)
        image.seek(IPA - base)
        check("kernel8.img 的常量和 ELF 符号", int.from_bytes(image.read(8), "little"),
              int(gdb.parse_and_eval("(unsigned long)&__bss_start")))


def reg(name):
    return int(gdb.parse_and_eval("$" + name))


def cmd(command):
    return gdb.execute(command, to_string=True)


def read64(address):
    return int.from_bytes(gdb.selected_inferior().read_memory(address, 8), "little")


def write64(address, value):
    gdb.selected_inferior().write_memory(address, value.to_bytes(8, "little"))


def step(count, pc, mode):
    cmd(f"si {count}")
    check("PC", reg("pc"), pc)
    check("PSTATE.M", reg("cpsr") & 15, mode)


def install_stage2(missing, vector=None):
    # 每轮都是新 RAM。只用 EL2 的临时页，不改 SMROS 镜像里的指令。
    ram = gdb.selected_inferior()
    ram.write_memory(L1, bytes(5 * 4096))
    write64(L1 + 8, L2 | 3)
    write64(L2 + 8, L3 | 3)
    write64(L3, 0x40200000 | PAGE_ATTR)
    write64(L3 + 8, 0 if missing else DATA | PAGE_ATTR)
    write64(DATA + (IPA & 0xFFF), MARKER)

    # x0..x6 只供本次单步使用。br x6 回到 SMROS 自己的 eret。
    setup = [
        0xD5033F9F,  # dsb sy
        0xD51C2100,  # msr vttbr_el2, x0
        0xD51C2141,  # msr vtcr_el2, x1
        0xD51CC002,  # msr vbar_el2, x2
        0xD51C1103,  # msr hcr_el2, x3
        0xD5033FDF,  # isb
        0xD61F00C0,  # br x6
    ]
    # 只处理本实验唯一的预期异常。GDB 校验异常后才允许继续单步。
    handler = vector if vector is not None else [
        0xF9000085,  # str x5, [x4]
        0xD5033F9F,  # dsb sy
        0xD50C83DF,  # tlbi vmalls12e1is
        0xD5033F9F,  # dsb sy
        0xD5033FDF,  # isb
        0xD69F03E0,  # eret
    ]
    for address, code in [(SETUP, setup), (VECTOR, handler)]:
        ram.write_memory(address, b"".join(word.to_bytes(4, "little") for word in code))
    if missing and vector is None:
        print(cmd(f"x/{len(setup)}i {SETUP}"), end="")
        print(cmd(f"x/{len(handler)}i {VECTOR}"), end="")
    values = [L1, 0x80023559, VBAR, 0x80000001, L3 + 8, DATA | PAGE_ATTR, ERET]
    for i, value in enumerate(values):
        cmd(f"set $x{i} = {value:#x}")
    cmd(f"set $pc = {SETUP:#x}")
    step(len(setup), ERET, 9)
    for name, value in zip(["VTTBR_EL2", "VTCR_EL2", "VBAR_EL2", "HCR_EL2"], values):
        check(name, reg(name), value)
    print(f"  L3[0]={read64(L3):#x}  L3[1]={read64(L3 + 8):#x}")


def check_fault():
    esr, far, hpfar = reg("ESR_EL2"), reg("FAR_EL2"), reg("HPFAR_EL2")
    check("EC", esr >> 26 & 0x3F, 0x24)
    check("DFSC", esr & 0x3F, 7)
    check("FnV/S1PTW/WnR", esr & 0x4C0, 0)
    check("ELR_EL2", reg("ELR_EL2"), LOAD)
    check("SPSR_EL2.M", reg("SPSR_EL2") & 15, 5)
    check("FAR_EL2", far, IPA)
    # 本配置为 39 位 IPA，4 KiB 页，故障来自普通数据读取。
    ipa = ((hpfar >> 4 & 0x7FFFFFF) << 12) | (far & 0xFFF)
    check("IPA", ipa, IPA)
    print(f"  EL2 pc={reg('pc'):#x} ESR={esr:#x} ELR={reg('ELR_EL2'):#x}")
    print(f"  FAR={far:#x} HPFAR={hpfar:#x} IPA={ipa:#x}")
    check("补表前", read64(L3 + 8), 0)


def retry_fault():
    step(1, VECTOR, 9)
    check_fault()
    step(1, VECTOR + 4, 9)
    check("补表后", read64(L3 + 8), DATA | PAGE_ATTR)
    print(f"  L3[1]={read64(L3 + 8):#x}")
    step(5, LOAD, 5)
    print(f"  retry pc={reg('pc'):#x}")


def stop_at_eret():
    cmd(f"tbreak *{ERET:#x}")
    cmd("continue")
    check("SMROS eret", reg("pc"), ERET)
    check("EL2h", reg("cpsr") & 15, 9)
    check("ELR_EL2", reg("ELR_EL2"), LOAD)
    check("HCR_EL2", reg("HCR_EL2"), 0x80000000)
    check("SCTLR_EL1.M", reg("SCTLR") & 1, 0)
    check("SCTLR_EL2.M", reg("SCTLR_EL2") & 1, 0)
    check("eret + ldr", read64(ERET), BOOT_PAIR)
    bss = int(gdb.parse_and_eval("(unsigned long)&__bss_start"))
    check("BSS literal", read64(IPA), bss)
    return bss


def experiment(mode):
    bss = stop_at_eret()
    if mode != "A":
        install_stage2(mode == "C")
    step(1, LOAD, 5)
    print(f"  EL1 pc={reg('pc'):#x} HCR_EL2={reg('HCR_EL2'):#x}")
    if mode == "C":
        retry_fault()
    step(1, LOAD + 4, 5)
    check("x1", reg("x1"), bss if mode == "A" else MARKER)
    print(f"  pc={reg('pc'):#x} x1={reg('x1'):#x} PASS", flush=True)


def run(mode, test):
    print(f"[{mode}]", flush=True)
    with tempfile.TemporaryDirectory(prefix="smros-l15-") as tmp:
        sock = Path(tmp) / "gdb.sock"
        args = [
            "qemu-system-aarch64", "-accel", "tcg", "-M", "virt,gic-version=4,virtualization=on",
            "-cpu", "cortex-a710", "-smp", "1", "-m", "2G", "-display", "none", "-serial",
            "none", "-monitor", "none", "-nic", "none", "-kernel", "kernel8.img",
            "-S", "-gdb", f"unix:{sock},server=on,wait=off",
        ]
        with subprocess.Popen(args) as qemu:
            try:
                deadline = time.monotonic() + 5
                while not sock.exists():
                    if qemu.poll() is not None or time.monotonic() > deadline:
                        raise gdb.GdbError("QEMU 调试套接字未就绪")
                    time.sleep(0.02)
                cmd(f"target remote {sock}")
                test(mode)
            finally:
                qemu.terminate()
                qemu.wait()
                if gdb.selected_inferior().pid:
                    cmd("disconnect")


def main(test, cases):
    if gdb.selected_inferior().pid:
        raise gdb.GdbError("请用独立的 GDB 会话运行实验")
    cmd("set language c")
    cmd("set pagination off")
    preflight()
    for case in cases:
        run(case, test)


if __name__ == "__main__":
    main(experiment, ("A", "B", "C"))
