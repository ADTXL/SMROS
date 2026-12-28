"""第 16 课。由 gdb-multiarch -nx -batch -x 运行。只在临时 QEMU 中测试。"""

import sys
from pathlib import Path

import gdb

# GDB 不会自动把 -x 文件所在目录加入 Python 搜索路径。
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import stage2 as lab
    from stage2 import check, cmd, read64, reg, step
finally:
    sys.path.pop(0)


ENTRY, FIX, ARGS = 0x70006000, 0x70006400, 0x70006500
TOP, SIZE = 0x70008000, 0x110
FRAME = TOP - SIZE
GUEST = [0x1600000000000000 + i for i in range(31)]
PTE, DESC = lab.L3 + 8, lab.DATA | lab.PAGE_ATTR


def pair(first, second, offset, *, load=False):
    # STP/LDP Xt, Xt2, [sp, #offset] 的 64 位有符号偏移寻址形式。
    base = 0xA9400000 if load else 0xA9000000
    return base | ((offset // 8) << 15) | (second << 10) | (31 << 5) | first


def save_frame():
    return [
        0xD10443FF,  # sub sp, sp, #0x110
        *(pair(i, i + 1, 8 * i) for i in range(0, 30, 2)),
        0xD53C4100,  # mrs x0, sp_el1
        pair(30, 0, 0xF0),
        0xD53C4020,  # mrs x0, elr_el2
        0xD53C4001,  # mrs x1, spsr_el2
        pair(0, 1, 0x100),
    ]


def restore_frame():
    return [
        pair(0, 1, 0x100, load=True),
        0xD51C4020,  # msr elr_el2, x0
        0xD51C4001,  # msr spsr_el2, x1
        pair(30, 0, 0xF0, load=True),
        0xD51C4100,  # msr sp_el1, x0
        *(pair(i, i + 1, 8 * i, load=True) for i in range(28, -1, -2)),
        0x910443FF,  # add sp, sp, #0x110
    ]


def clear_state():
    # C 组在 BL 返回后、恢复前主动覆盖现场。栈与栈指针保持不动。
    return [
        *(0xAA1F03E0 | i for i in range(31)),  # mov xi, xzr
        0xD51C411F,  # msr sp_el1, xzr
        0xD51C403F,  # msr elr_el2, xzr
        0xD51C401F,  # msr spsr_el2, xzr
        0xD53C4100,  # mrs x0, sp_el1，读回刚写入的零
    ]


def branch(address, target, *, link=False):
    opcode = 0x94000000 if link else 0x14000000
    return opcode | (((target - address) // 4) & 0x3FFFFFF)


def emit(address, words):
    code = b"".join(w.to_bytes(4, "little") for w in words)
    gdb.selected_inferior().write_memory(address, code)


def check_gprs(expected):
    for i, value in enumerate(expected):
        check(f"x{i}", reg(f"x{i}"), value)


def show_registers(label):
    print(f"  {label} x4={reg('x4'):#x} x5={reg('x5'):#x} x30={reg('x30'):#x}")


def check_frame(guest_sp, pstate):
    check("SP_EL2", reg("sp"), FRAME)
    for i, value in enumerate(GUEST + [guest_sp, lab.LOAD, pstate]):
        check(f"frame[{i}]", read64(FRAME + 8 * i), value)
    print(f"  frame={FRAME:#x} slots=34/34 saved_x30={read64(FRAME + 0xf0):#x}")


def experiment(mode):
    lab.stop_at_eret()
    lab.install_stage2(True, vector=[branch(lab.VECTOR, ENTRY)])
    cmd(f"set $sp = {TOP:#x}")  # 当前是 EL2h，设置独立的 EL2 栈。
    save = save_frame() if mode != "A" else []
    restore = restore_frame() if mode != "A" else []
    clear = clear_state() if mode == "C" else []
    call = ENTRY + 4 * len(save)
    back = call + 4
    emit(ENTRY, save + [branch(call, FIX, link=True)] + clear + restore + [0xD69F03E0])
    lab.write64(ARGS, PTE)
    lab.write64(ARGS + 8, DESC)
    fix = [
        0x58000804,  # ldr x4, 0x70006500
        0x58000825,  # ldr x5, 0x70006508
        0xF9000085,  # str x5, [x4]
        0xD5033F9F,  # dsb sy
        0xD50C83DF,  # tlbi vmalls12e1is
        0xD5033F9F,  # dsb sy
        0xD5033FDF,  # isb
        0xD65F03C0,  # ret
    ]
    emit(FIX, fix)
    if mode == "B":
        print(cmd(f"x/{len(save) + len(restore) + 2}i {ENTRY}"), end="")
        print(cmd(f"x/{len(fix)}i {FIX}"), end="")

    step(1, lab.LOAD, 5)
    guest_sp, pstate = reg("sp"), reg("cpsr")
    for i, value in enumerate(GUEST):
        cmd(f"set $x{i} = {value:#x}")
    check_gprs(GUEST)
    print(f"  guest_sp={guest_sp:#x} pstate={pstate:#x}")
    show_registers("before fault")
    step(1, lab.VECTOR, 9)
    lab.check_fault()
    check("EL2 栈顶", reg("sp"), TOP)
    check_gprs(GUEST)
    step(1, ENTRY, 9)
    if save:
        step(len(save), call, 9)
        check_frame(guest_sp, pstate)

    step(1, FIX, 9)
    step(len(fix), back, 9)
    check("补表", read64(PTE), DESC)
    check("x4", reg("x4"), PTE)
    check("x5", reg("x5"), DESC)
    check("BL 返回地址", reg("x30"), back)
    show_registers("after ret")
    if clear:
        step(len(clear), back + 4 * len(clear), 9)
        check_gprs([0] * 31)
        check("ELR_EL2", reg("ELR_EL2"), 0)
        check("SPSR_EL2", reg("SPSR_EL2"), 0)
        print("  cleared x0..x30, SP_EL1, ELR_EL2, SPSR_EL2")
        check_frame(guest_sp, pstate)
    if restore:
        step(len(restore), back + 4 * (len(clear) + len(restore)), 9)
    check("退栈", reg("sp"), TOP)
    check("ELR_EL2", reg("ELR_EL2"), lab.LOAD)
    check("SPSR_EL2", reg("SPSR_EL2"), pstate)

    # 必须先在重试前核对 x1。重试成功后，ldr 会合法地改变它。
    step(1, lab.LOAD, 5)
    check("客体 SP", reg("sp"), guest_sp)
    check("客体 PSTATE", reg("cpsr"), pstate)
    expected = GUEST.copy()
    if mode == "A":
        expected[4], expected[5], expected[30] = PTE, DESC, back
    check_gprs(expected)
    show_registers("after eret")
    changed = [f"x{i}" for i in range(31) if reg(f"x{i}") != GUEST[i]]
    print(f"  before retry pc={reg('pc'):#x} changed={','.join(changed) or 'none'}")
    step(1, lab.LOAD + 4, 5)
    expected[1] = lab.MARKER
    check_gprs(expected)
    print(f"  after retry pc={reg('pc'):#x} x1={reg('x1'):#x} PASS", flush=True)


lab.main(experiment, ("A", "B", "C"))
