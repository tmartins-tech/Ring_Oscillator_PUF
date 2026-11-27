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
    # The byte read port is combinational.  Gate-level SKY130 simulation has
    # cell delays, so 3 ns is not enough to assume the address-to-data mux
    # has settled.  Allow a generous read access time, then verify stability.
    # The captured counters do not change while DONE is high.
    dut.uio_in.value = a
    await Timer(40, unit="ns")
    value = int(dut.uo_out.value)
    await Timer(20, unit="ns")
    value_check = int(dut.uo_out.value)
    assert value == value_check, (
        f"Read bus unstable at address {a}: {value:#04x} -> {value_check:#04x}"
    )
    return value_check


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
    # Also observe the physical TEST_A/TEST_B monitor pins while running.
    # This distinguishes a wrong test-clock source from an incorrect ripple
    # counter if the gate-level netlist disagrees with RTL.
    prev = int(dut.uio_out.value)
    prev_a = (prev >> 3) & 1
    prev_b = (prev >> 4) & 1
    observed_a = observed_b = 0
    for _ in range(1200):
        await ClockCycles(dut.clk, 1)
        # Allow registered test clocks and their GL output paths to settle.
        await Timer(7, unit="ns")
        pins = int(dut.uio_out.value)
        now_a = (pins >> 3) & 1
        now_b = (pins >> 4) & 1
        observed_a += int(now_a and not prev_a)
        observed_b += int(now_b and not prev_b)
        prev_a, prev_b = now_a, now_b
        if (pins >> 6) & 1:
            dut._log.info(
                "Observed test output pulses: A=%d B=%d",
                observed_a, observed_b
            )
            return observed_a, observed_b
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
    observed_a, observed_b = await wait_done(dut)
    a = await read_count(dut, 0)
    b = await read_count(dut, 3)
    assert (observed_a, observed_b) == (512, 512), (
        f"TEST CLOCK GENERATOR: expected 512/512 output pulses, "
        f"observed {observed_a}/{observed_b}; saved {a}/{b}"
    )
    assert (a, b) == (512, 512), (
        f"RIPPLE COUNT/CAPTURE: 512/512 pulses observed; "
        f"saved {a}/{b} (expected 512/512)"
    )
    status = await addr(dut, 6)
    assert status & 0xFF == 0xC6, f"TIE status error: {status:#04x}"
    assert (int(dut.uio_out.value) & 0xE0) == 0xC0, "DONE/TIE expected, PUF=0"

    # B test-clock is 1/2 A: 512 vs 256, unambiguous bit 1.
    await start(dut, idx=7, half_b=True)
    observed_a, observed_b = await wait_done(dut)
    a = await read_count(dut, 0)
    b = await read_count(dut, 3)
    assert (observed_a, observed_b) == (512, 256), (
        f"TEST CLOCK GENERATOR: expected 512/256 output pulses, "
        f"observed {observed_a}/{observed_b}; saved {a}/{b}"
    )
    assert (a, b) == (512, 256), (
        f"RIPPLE COUNT/CAPTURE: 512/256 pulses observed; "
        f"saved {a}/{b} (expected 512/256)"
    )
    status = await addr(dut, 6)
    assert status == 0xC5, f"non-tie status error: {status:#04x}"
    assert (int(dut.uio_out.value) & 0xE0) == 0x60, "PUF=1, DONE=1, TIE=0"

    # Captured results remain unchanged indefinitely after DONE.
    await cycles(dut, 40)
    assert await read_count(dut, 0) == 512
    assert await read_count(dut, 3) == 256
    assert await addr(dut, 7) == 0
    dut._log.info("V8 digital self-test: count, compare, tie and readout PASS")
