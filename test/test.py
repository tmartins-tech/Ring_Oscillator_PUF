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


async def initialise(dut):
    """Independent reset/clock setup for each Cocotb test."""
    dut.clk.value = 0
    dut.rst_n.value = 0
    dut.ena.value = 1
    dut.ui_in.value = 0
    dut.uio_in.value = 6
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())
    await cycles(dut, 6)
    assert int(dut.uio_oe.value) == 0xF8
    dut.rst_n.value = 1
    await cycles(dut, 6)


async def check_saved(dut, expected_a, expected_b, expected_status):
    """Check both 24-bit values through the actual byte read port."""
    a = await read_count(dut, 0)
    b = await read_count(dut, 3)
    status = await addr(dut, 6)
    assert (a, b) == (expected_a, expected_b), (
        f"Saved counter values {(a, b)} != {(expected_a, expected_b)}"
    )
    assert status == expected_status, (
        f"Status {status:#04x} != {expected_status:#04x}"
    )
    assert (int(dut.uio_out.value) >> 6) & 1 == 1, "DONE must be high"
    return a, b


@cocotb.test()
async def test_b_faster_than_a(dut):
    """Physical comparator's B>A branch, using known clocks: A=256, B=512."""
    await initialise(dut)
    # Reserved test index 30 swaps derived test frequencies; normal mode is
    # entirely unchanged and can still select physical RO30 on both banks.
    await start(dut, idx=30, half_b=True)
    observed_a, observed_b = await wait_done(dut)
    assert (observed_a, observed_b) == (256, 512), (
        f"Unexpected test clock pulses: {observed_a}/{observed_b}"
    )
    await check_saved(dut, 256, 512, 0xC4)
    assert (int(dut.uio_out.value) & 0xE0) == 0x40, (
        "B>A: DONE=1, PUF=0, TIE=0 required"
    )
    await cycles(dut, 32)
    await check_saved(dut, 256, 512, 0xC4)


@cocotb.test()
async def test_no_pulses_invalid_not_tie(dut):
    """A dead RO (one or both sides) must not report a valid PUF bit."""
    await initialise(dut)
    # Special indices are effective ONLY when TEST_MODE=1.
    # 29=no A, 28=no B, 25=no A and no B.
    cases = (
        (29, 0, 512),
        (28, 512, 0),
        (25, 0, 0),
    )
    for index, expected_a, expected_b in cases:
        await start(dut, idx=index, half_b=False)
        pulses = await wait_done(dut)
        assert pulses == (expected_a, expected_b), (
            f"Index {index}: output pulses {pulses}, "
            f"expected {(expected_a, expected_b)}"
        )
        await check_saved(dut, expected_a, expected_b, 0x44)
        # Status 0x44 = TEST_MODE + DONE; VALID=0, TIE=0, PUF=0.
        assert (int(dut.uio_out.value) & 0xE0) == 0x40
        assert await addr(dut, 7) == 0


@cocotb.test()
async def test_overflow_status_invalidation_injected(dut):
    """Test overflow *handling*, not a real 24-bit counter wraparound.

    Indices 27/26 inject A/B overflow after capture.  This verifies the
    externally visible OVERFLOW/VALID/PUF/TIE status path in RTL and GL.
    It does NOT prove that the physical 24-bit ripple rollover detector
    correctly trips after 16,777,216 impulses.
    """
    await initialise(dut)
    for index, expected_status in ((27, 0x54), (26, 0x64)):
        await start(dut, idx=index, half_b=False)
        pulses = await wait_done(dut)
        assert pulses == (512, 512)
        await check_saved(dut, 512, 512, expected_status)
        assert (int(dut.uio_out.value) & 0xE0) == 0x40


@cocotb.test()
async def test_reset_in_the_middle_and_restart(dut):
    """Reset must abort a partial measurement and permit a clean restart."""
    await initialise(dut)
    await start(dut, idx=31, half_b=False)
    await cycles(dut, 103)
    # No result can yet be valid before 1024 reference-clock cycles.
    status = await addr(dut, 6)
    assert status & 0x08, "Expected BUSY before reset"
    assert not (status & 0x84), "Unexpected valid/DONE during measurement"
    dut.rst_n.value = 0
    await cycles(dut, 6)
    assert await read_count(dut, 0) == 0
    assert await read_count(dut, 3) == 0
    assert await addr(dut, 6) == 0
    assert (int(dut.uio_out.value) & 0xE0) == 0
    dut.rst_n.value = 1
    await cycles(dut, 6)
    await start(dut, idx=7, half_b=True)
    await wait_done(dut)
    await check_saved(dut, 512, 256, 0xC5)


@cocotb.test()
async def test_ena_abort_then_restart(dut):
    """Deasserting Tiny Tapeout enable mid-run must not publish DONE."""
    await initialise(dut)
    await start(dut, idx=31, half_b=False)
    await cycles(dut, 81)
    dut.ena.value = 0
    await cycles(dut, 6)
    status = await addr(dut, 6)
    assert (status & 0x8D) == 0, (
        f"Disabled circuit must not report VALID/BUSY/DONE/PUF: {status:#04x}"
    )
    assert (int(dut.uio_out.value) & 0xE0) == 0
    dut.ena.value = 1
    await cycles(dut, 6)
    await start(dut, idx=7, half_b=True)
    await wait_done(dut)
    await check_saved(dut, 512, 256, 0xC5)


@cocotb.test()
async def test_start_ignored_during_busy(dut):
    """A second START while RUN must not change active configuration."""
    await initialise(dut)
    await start(dut, idx=31, half_b=False)
    await cycles(dut, 50)
    # Deliberately request another measurement with a different TEST profile.
    dut.ui_in.value = (30 & 31) | (1 << 6) | (1 << 7) | (1 << 5)
    await cycles(dut, 5)
    dut.ui_in.value = (30 & 31) | (1 << 6) | (1 << 7)
    await wait_done(dut)  # Monitoring starts partway through this acquisition.
    await check_saved(dut, 512, 512, 0xC6)
    # A fresh START after DONE must work with a new test profile.
    await start(dut, idx=30, half_b=True)
    await wait_done(dut)
    await check_saved(dut, 256, 512, 0xC4)
