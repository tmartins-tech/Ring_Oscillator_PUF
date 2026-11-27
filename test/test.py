"""Digital RTL / gate-level test for RO-PUF V8.

Uses actual synthesizable on-chip TEST_MODE (never assumes an event-driven
ring oscillator will oscillate).  TEST_MODE forces 512 A edges per 1024
reference-clock cycles and either 512 or 256 B edges.  This verifies the
ripple count/readout, selection latch, comparator, TIE, and repeat behavior.
Does NOT establish electrical feasibility of RO or ripple carry timing.
"""
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, Timer


async def cycles(dut, n):
    await ClockCycles(dut.clk, n)
    await Timer(2, unit="ns")


async def addr(dut, a):
    dut.uio_in.value = a
    await Timer(3, unit="ns")
    return int(dut.uo_out.value)


async def read_count(dut, base):
    b0 = await addr(dut, base)
    b1 = await addr(dut, base + 1)
    b2 = await addr(dut, base + 2)
    return b0 | (b1 << 8) | (b2 << 16)


async def start(dut, idx, half_b):
    # ui6=TEST_MODE, ui7=TEST_SLOW_B, ui5=START, ui4:0=index
    dut.ui_in.value = (idx & 31) | (1 << 6) | (int(half_b) << 7)
    await cycles(dut, 5)
    dut.ui_in.value = (idx & 31) | (1 << 6) | (int(half_b) << 7) | (1 << 5)
    await cycles(dut, 5)
    dut.ui_in.value = (idx & 31) | (1 << 6) | (int(half_b) << 7)


async def wait_done(dut):
    # Include two startup stages, 1024 measured cycles and drain/capture.
    for _ in range(1200):
        await cycles(dut, 1)
        status = int(dut.uio_out.value)
        if (status >> 6) & 1:
            return
    raise AssertionError("DONE did not arrive within 1200 reference cycles")


@cocotb.test()
async def test_digital_self_test_and_byte_readout(dut):
    dut.clk.value = 0
    dut.rst_n.value = 0
    dut.ena.value = 1
    dut.ui_in.value = 0
    dut.uio_in.value = 6
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())
    await cycles(dut, 6)
    assert int(dut.uio_oe.value) == 0xF8
    assert int(dut.uio_out.value) & 0xE0 == 0
    dut.rst_n.value = 1
    await cycles(dut, 6)

    # Same test clock on both sides: exact tie, even after changing index.
    await start(dut, idx=31, half_b=False)
    # Change challenge while running; latched selector is unchanged.
    dut.ui_in.value = (1 << 6) | 2
    await wait_done(dut)
    a = await read_count(dut, 0)
    b = await read_count(dut, 3)
    assert (a, b) == (512, 512), f"expected (512,512), got ({a},{b})"
    status = await addr(dut, 6)
    assert status & 0xFF == 0xC6, f"TIE status error: {status:#04x}"
    assert (int(dut.uio_out.value) & 0xE0) == 0xC0, "DONE/TIE expected, PUF=0"

    # B test-clock is 1/2 A: 512 vs 256, unambiguous bit 1.
    await start(dut, idx=7, half_b=True)
    await wait_done(dut)
    a = await read_count(dut, 0)
    b = await read_count(dut, 3)
    assert (a, b) == (512, 256), f"expected (512,256), got ({a},{b})"
    status = await addr(dut, 6)
    assert status == 0xC5, f"non-tie status error: {status:#04x}"
    assert (int(dut.uio_out.value) & 0xE0) == 0x60, "PUF=1, DONE=1, TIE=0"

    # Captured results remain unchanged indefinitely after DONE.
    await cycles(dut, 40)
    assert await read_count(dut, 0) == 512
    assert await read_count(dut, 3) == 256
    assert await addr(dut, 7) == 0
    dut._log.info("V8 digital self-test: count, compare, tie and readout PASS")
