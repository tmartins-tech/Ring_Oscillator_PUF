/*
 * RO-PUF V8 - 2 x 32 enabled, 15-inversion ring oscillators (SKY130 HD)
 *             2 x 24-bit asynchronous ripple counters, shared challenge
 *             1024 reference-clock-cycle acquisition, 8-bit read port
 *
 * A digital SELF-TEST mode uses derived reference clocks instead of ring
 * oscillators, allowing RTL AND gate-level checks of the whole readout path.
 *
 * Important: pre-silicon candidate; physical RO oscillation, ripple timing
 * and counter stop/capture must be assessed in extracted/SPICE simulations.
 * SPDX-License-Identifier: Apache-2.0
 */
`default_nettype none

// This simple functional model is used ONLY by RTL tests.  The physical
// design uses the actual SKY130 standard cells, not these model definitions.
`ifdef RTL_TEST
module sky130_fd_sc_hd__inv_2 (input wire A, output wire Y);
    assign Y = ~A;
endmodule
module sky130_fd_sc_hd__nand2_1 (input wire A, input wire B, output wire Y);
    assign Y = ~(A & B);
endmodule
// These models are used ONLY by RTL tests.  The GDS flow and gate-level
// tests use the real SKY130 HD cells below.
module sky130_fd_sc_hd__inv_1 (input wire A, output wire Y);
    assign Y = ~A;
endmodule
module sky130_fd_sc_hd__dfrtp_1 (
    input wire CLK, input wire D, input wire RESET_B, output reg Q
);
    always @(posedge CLK or negedge RESET_B)
        if (!RESET_B) Q <= 1'b0;
        else          Q <= D;
endmodule
`endif

(* keep_hierarchy = "yes" *)
module ro_puf_v8_ring15 (
    input  wire en,
    output wire osc
);
    // 14 inverters + 1 inverting NAND = 15 inverting stages.
    // The NAND holds the loop inactive when en=0.
    (* keep = "true" *) wire [14:0] node;
    (* keep = "true", dont_touch = "true" *)
    sky130_fd_sc_hd__nand2_1 u_nand (
        .A(node[14]), .B(en), .Y(node[0])
    );
    genvar j;
    generate
        for (j = 0; j < 14; j = j + 1) begin : g_inv
            (* keep = "true", dont_touch = "true" *)
            sky130_fd_sc_hd__inv_2 u_inv (
                .A(node[j]), .Y(node[j+1])
            );
        end
    endgenerate
    assign osc = node[14];
endmodule

// Ripple counter, 24-bit modulo count + sticky overflow.
// This is a true ripple topology: only bit zero is clocked by the selected
// oscillator; each following bit toggles on the falling edge of previous Q.
// After stopping the oscillator the bits must be left to settle before capture.
(* keep_hierarchy = "yes" *)
module ro_puf_v8_ripple24 (
    input  wire       clk_edges,
    input  wire       rst_count_n,
    output wire [23:0] count,
    output reg        overflow
);
    // Explicit SKY130 implementation rather than Yosys-inferred toggle FFs.
    // One resettable DFF and one inverter per stage.  The inverter provides
    // both D = ~Q for toggling and the positive-going edge that clocks the
    // following stage when the preceding Q falls.
    // This prevents synthesis from remapping the ripple stages into a
    // different FF/clock polarity.  It does NOT prove electrical performance.
    (* keep = "true" *) wire [23:0] q;
    (* keep = "true" *) wire [23:0] q_bar;
    genvar k;
    generate
        for (k = 0; k < 24; k = k + 1) begin : g_bit
            wire stage_clk;
            if (k == 0) begin : g_first
                assign stage_clk = clk_edges;
            end else begin : g_next
                assign stage_clk = q_bar[k-1];
            end

            (* keep = "true", dont_touch = "true" *)
            sky130_fd_sc_hd__inv_1 u_toggle_inv (
                .A(q[k]), .Y(q_bar[k])
            );
            (* keep = "true", dont_touch = "true" *)
            sky130_fd_sc_hd__dfrtp_1 u_count_ff (
                .CLK(stage_clk), .D(q_bar[k]),
                .RESET_B(rst_count_n), .Q(q[k])
            );
        end
    endgenerate

    // Set on FIRST 24-bit rollover and remain set until reset.
    wire rollover_clk = ~q[23];
    always @(posedge rollover_clk or negedge rst_count_n) begin
        if (!rst_count_n)
            overflow <= 1'b0;
        else
            overflow <= 1'b1;
    end
    assign count = q;
endmodule

module tt_um_tmartins_ro_puf_v8 (
    input  wire [7:0] ui_in,
    output wire [7:0] uo_out,
    input  wire [7:0] uio_in,
    output wire [7:0] uio_out,
    output wire [7:0] uio_oe,
    input  wire       ena,
    input  wire       clk,
    input  wire       rst_n
);
    // ui[4:0]  common RO index 0..31
    // ui[5]    START rising edge (2-stage synchronized)
    // ui[6]    TEST_MODE: use digital test clocks, no oscillators
    // ui[7]    TEST_SLOW_B: B = 1/2 A when TEST_MODE=1; else B=A
    // In TEST_MODE only, reserved challenge indices inject diagnostics:
    //   30: B faster than A (with TEST_SLOW_B=1)
    //   29: no pulses on A; 28: no pulses on B; 25: neither pulses
    //   27: simulated A overflow; 26: simulated B overflow
    // These are TEST ONLY cases; all 32 indices select physical ROs normally.
    // uio[2:0] INPUT: byte address for uo_out[7:0]
    // uio[3]   OUTPUT: active oscillator/test signal A (optional monitor)
    // uio[4]   OUTPUT: active oscillator/test signal B (optional monitor)
    // uio[5]   OUTPUT: PUF_BIT (1 if A>B, 0 otherwise)
    // uio[6]   OUTPUT: DONE (stays high until next start)
    // uio[7]   OUTPUT: TIE (counts equal; valid only with DONE)

    localparam [2:0] S_IDLE    = 3'd0;
    localparam [2:0] S_CLEAR   = 3'd1;
    localparam [2:0] S_ARM     = 3'd2;
    localparam [2:0] S_RUN     = 3'd3;
    localparam [2:0] S_DRAIN   = 3'd4;
    localparam [2:0] S_CAPTURE = 3'd5;

    localparam [9:0] LAST_RUN   = 10'd1023; // 1024 full clk periods
    localparam [4:0] LAST_DRAIN = 5'd15;    // 16 clk periods after stop

    reg [2:0] state;
    reg [9:0] run_cycles;
    reg [4:0] drain_cycles;
    reg [4:0] selected_index;
    // Registered counter reset control: a combinational decode of `state`
    // can glitch during S_RUN -> S_DRAIN (3'b011 -> 3'b100), producing a
    // spurious asynchronous reset and false ripple carry. Hold the reset
    // release through a dedicated flop instead.
    reg       count_reset_n_q;
    reg       test_mode_q, test_slow_b_q;
    reg       done_q, puf_bit_q, tie_q, ov_a_q, ov_b_q;
    reg [23:0] saved_a, saved_b;

    reg start_meta, start_sync, start_delay;
    wire start_pulse = start_sync & ~start_delay;
    wire running = ena && rst_n && (state == S_RUN);
    wire ro_running = running && !test_mode_q;
    // Asynchronous counter reset is asserted on START and is released by
    // a REGISTERED control during CLEAR -> ARM. It stays high for the
    // entire measurement, drain and capture; no combinational state decode
    // is allowed on the asynchronous reset input of a ripple stage.
    wire rst_count_n = rst_n && ena && count_reset_n_q;

    (* keep = "true" *) wire [31:0] bank_a, bank_b;
    genvar i;
    generate
        for (i = 0; i < 32; i = i + 1) begin : g_banks
            wire local_enable = ro_running && (selected_index == i);
            (* keep = "true", dont_touch = "true" *)
            ro_puf_v8_ring15 u_ring_a (.en(local_enable), .osc(bank_a[i]));
            (* keep = "true", dont_touch = "true" *)
            ro_puf_v8_ring15 u_ring_b (.en(local_enable), .osc(bank_b[i]));
        end
    endgenerate
    // A MUX is still needed for readout; the decoder enables ONLY one RO
    // in each bank. Both selectors are latched at START.
    wire selected_a = bank_a[selected_index];
    wire selected_b = bank_b[selected_index];

    // Digital self-test: both clocks come from registered flip-flop outputs.
    // Keep ALL self-test sequential logic on the same positive edge as the
    // reference controller.  This avoids a separate inverted-clk domain in
    // the synthesized netlist.  A toggles once per reference clock (512
    // rising edges / 1024 cycles).  B toggles every second reference cycle
    // when TEST_SLOW_B=1 (256 rising edges / 1024 cycles).
    // Both flops are reset to known levels whenever the run is inactive.
    (* keep = "true" *) reg test_a_q;
    (* keep = "true" *) reg test_b_half_q;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            test_a_q      <= 1'b0;
            test_b_half_q <= 1'b0;
        end else if (!running) begin
            test_a_q      <= 1'b0;
            test_b_half_q <= 1'b0;
        end else begin
            test_a_q <= ~test_a_q;
            if (test_a_q)
                test_b_half_q <= ~test_b_half_q;
        end
    end
    // TEST_MODE diagnostics. Reserved index codes affect only the source
    // of the test clocks, never the physical RO selection or 1024-cycle gate.
    wire test_swap = (selected_index == 5'd30) && test_slow_b_q;
    wire test_silent_a = (selected_index == 5'd29) ||
                         (selected_index == 5'd25);
    wire test_silent_b = (selected_index == 5'd28) ||
                         (selected_index == 5'd25);
    wire test_a = test_silent_a ? 1'b0 :
                  test_swap ? test_b_half_q : test_a_q;
    wire test_b = test_silent_b ? 1'b0 :
                  test_swap ? test_a_q :
                  test_slow_b_q ? test_b_half_q : test_a_q;
    wire edge_clk_a = test_mode_q ? test_a : selected_a;
    wire edge_clk_b = test_mode_q ? test_b : selected_b;

    wire [23:0] raw_a, raw_b;
    wire raw_ov_a, raw_ov_b;
    // Overflow injection tests the capture/status/invalidation path, NOT the
    // 2^24-pulse rollover of the physical ripple counter. The latter is not
    // reachable within a 1024-reference-cycle digital self-test window.
    wire overflow_a_seen = raw_ov_a ||
                           (test_mode_q && selected_index == 5'd27);
    wire overflow_b_seen = raw_ov_b ||
                           (test_mode_q && selected_index == 5'd26);
    (* keep = "true", dont_touch = "true" *)
    ro_puf_v8_ripple24 u_counter_a (
        .clk_edges(edge_clk_a), .rst_count_n(rst_count_n),
        .count(raw_a), .overflow(raw_ov_a)
    );
    (* keep = "true", dont_touch = "true" *)
    ro_puf_v8_ripple24 u_counter_b (
        .clk_edges(edge_clk_b), .rst_count_n(rst_count_n),
        .count(raw_b), .overflow(raw_ov_b)
    );

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state          <= S_IDLE;
            run_cycles     <= 10'd0;
            drain_cycles   <= 5'd0;
            selected_index <= 5'd0;
            count_reset_n_q <= 1'b0;
            test_mode_q    <= 1'b0;
            test_slow_b_q  <= 1'b0;
            start_meta     <= 1'b0;
            start_sync     <= 1'b0;
            start_delay    <= 1'b0;
            saved_a        <= 24'd0;
            saved_b        <= 24'd0;
            done_q         <= 1'b0;
            puf_bit_q      <= 1'b0;
            tie_q          <= 1'b0;
            ov_a_q         <= 1'b0;
            ov_b_q         <= 1'b0;
        end else begin
            start_meta  <= ui_in[5];
            start_sync  <= start_meta;
            start_delay <= start_sync;
            if (!ena) begin
                state        <= S_IDLE;
                count_reset_n_q <= 1'b0;
                run_cycles   <= 10'd0;
                drain_cycles <= 5'd0;
                done_q       <= 1'b0;
                puf_bit_q    <= 1'b0;
                tie_q        <= 1'b0;
                ov_a_q       <= 1'b0;
                ov_b_q       <= 1'b0;
            end else begin
                case (state)
                    S_IDLE: begin
                        if (start_pulse) begin
                            count_reset_n_q <= 1'b0;
                            selected_index <= ui_in[4:0];
                            test_mode_q    <= ui_in[6];
                            test_slow_b_q  <= ui_in[7];
                            done_q         <= 1'b0;
                            puf_bit_q      <= 1'b0;
                            tie_q          <= 1'b0;
                            ov_a_q         <= 1'b0;
                            ov_b_q         <= 1'b0;
                            state          <= S_CLEAR;
                        end
                    end
                    S_CLEAR: begin
                        run_cycles     <= 10'd0;
                        drain_cycles   <= 5'd0;
                        count_reset_n_q <= 1'b1;
                        state          <= S_ARM;
                    end
                    S_ARM: begin
                        state <= S_RUN;
                    end
                    S_RUN: begin
                        if (run_cycles == LAST_RUN) begin
                            run_cycles   <= 10'd0;
                            drain_cycles <= 5'd0;
                            state        <= S_DRAIN;
                        end else begin
                            run_cycles <= run_cycles + 10'd1;
                        end
                    end
                    S_DRAIN: begin
                        if (drain_cycles == LAST_DRAIN)
                            state <= S_CAPTURE;
                        else
                            drain_cycles <= drain_cycles + 5'd1;
                    end
                    S_CAPTURE: begin
                        // Both clocks have stopped and the ripple carry chain
                        // has had 16 reference cycles to settle.
                        saved_a <= raw_a;
                        saved_b <= raw_b;
                        ov_a_q  <= overflow_a_seen;
                        ov_b_q  <= overflow_b_seen;
                        // No-pulse detection: a stopped oscillator cannot
                        // yield a meaningful A/B frequency comparison.
                        // This detects a zero count, not a RO that stalls
                        // after producing one or more pulses.
                        if (overflow_a_seen || overflow_b_seen ||
                            raw_a == 24'd0 || raw_b == 24'd0) begin
                            puf_bit_q <= 1'b0; // invalid, not a PUF response
                            tie_q     <= 1'b0;
                        end else begin
                            puf_bit_q <= (raw_a > raw_b);
                            tie_q     <= (raw_a == raw_b);
                        end
                        done_q <= 1'b1;
                        state  <= S_IDLE;
                    end
                    default: state <= S_IDLE;
                endcase
            end
        end
    end

    wire busy = (state != S_IDLE);
    wire valid_result = done_q && !ov_a_q && !ov_b_q &&
                        (saved_a != 24'd0) && (saved_b != 24'd0);
    reg [7:0] read_byte;
    always @* begin
        case (uio_in[2:0])
            3'b000: read_byte = saved_a[7:0];
            3'b001: read_byte = saved_a[15:8];
            3'b010: read_byte = saved_a[23:16];
            3'b011: read_byte = saved_b[7:0];
            3'b100: read_byte = saved_b[15:8];
            3'b101: read_byte = saved_b[23:16];
            3'b110: read_byte = {valid_result, test_mode_q, ov_b_q,
                                ov_a_q, busy, done_q, tie_q, puf_bit_q};
            default: read_byte = 8'd0;
        endcase
    end
    assign uo_out  = read_byte;
    assign uio_out = {tie_q, done_q, puf_bit_q,
                      (running ? (test_mode_q ? test_b : selected_b) : 1'b0),
                      (running ? (test_mode_q ? test_a : selected_a) : 1'b0),
                      3'b000};
    assign uio_oe  = 8'b11111000;
    wire _unused = &{uio_in[7:3], 1'b0};
endmodule
`default_nettype wire
