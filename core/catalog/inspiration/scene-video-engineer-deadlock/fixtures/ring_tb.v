// Unidirectional N-router ring built only from upstream verilog-axis modules (MIT).
// Router i: input buffer r[i].buf (axis_fifo DEPTH entries) and output arbiter
// r[i].arb (axis_arb_mux, port 0 = local injection, port 1 = transit) whose output
// feeds the input buffer of router (i+1)%N. The buffer s_axis_tready is the credit.
// Packet byte: [7:5] destination router, [4:2] source router, [1:0] sequence.
// Router i injects INJECT packets to router (i+N-1)%N, i.e. N-1 hops, N-2 transit.
// +bubble=1 enables bubble flow control: a router injects only while the downstream
// buffer has at least BUBBLE_FREE free entries; transit traffic is never gated.
// Written for this package.
`timescale 1ns/1ps
module ring_tb;
parameter N = 4;
parameter DEPTH = 4;
parameter INJECT = 16;
parameter BUBBLE_FREE = 2;
parameter CYCLES = 600;
localparam AW = $clog2(DEPTH);
reg clk = 1'b0;
reg rst = 1'b1;
always #5 clk = ~clk;
integer cycle = 0;
reg [31:0] bubble = 0;
integer last_progress = 0;
reg [1023:0] vcd_name;


genvar i;
generate
for (i = 0; i < N; i = i + 1) begin : r
    // head of this router's input buffer
    wire [7:0] head_data;
    wire       head_valid;
    wire       head_ready;
    wire       head_eject = head_valid && (head_data[7:5] == i);
    wire       fwd_valid = head_valid && !head_eject;
    wire [1:0] arb_s_ready;
    // credit: free entries in the downstream buffer
    // link driven by this router's arbiter into the next router's buffer
    wire [7:0] out_data;
    wire       out_valid;
    wire       out_ready;
    wire [AW:0] depth;
    wire [AW:0] down_depth = r[(i+1)%N].depth;
    wire [AW:0] free_slots = DEPTH[AW:0] - down_depth;
    wire       room = (bubble == 0) || (free_slots >= BUBBLE_FREE);
    reg  [7:0] inj_data;
    reg [7:0]  sent = 0;
    reg [7:0]  got = 0;
    wire       inj_valid = !rst && (sent < INJECT[7:0]) && room;
    assign head_ready = head_eject ? 1'b1 : arb_s_ready[1];

    axis_fifo #(.DEPTH(DEPTH), .DATA_WIDTH(8), .KEEP_ENABLE(0), .LAST_ENABLE(1), .ID_ENABLE(0),
        .DEST_ENABLE(0), .USER_ENABLE(0), .RAM_PIPELINE(1)) buffer (
        .clk(clk), .rst(rst),
        .s_axis_tdata(r[(i+N-1)%N].out_data), .s_axis_tkeep(1'b1), .s_axis_tvalid(r[(i+N-1)%N].out_valid),
        .s_axis_tready(r[(i+N-1)%N].out_ready),
        .s_axis_tlast(1'b1), .s_axis_tid(8'd0), .s_axis_tdest(8'd0), .s_axis_tuser(1'b0),
        .m_axis_tdata(head_data), .m_axis_tkeep(), .m_axis_tvalid(head_valid), .m_axis_tready(head_ready),
        .m_axis_tlast(), .m_axis_tid(), .m_axis_tdest(), .m_axis_tuser(),
        .pause_req(1'b0), .pause_ack(), .status_depth(depth), .status_depth_commit(),
        .status_overflow(), .status_bad_frame(), .status_good_frame());

    axis_arb_mux #(.S_COUNT(2), .DATA_WIDTH(8), .KEEP_ENABLE(0), .ID_ENABLE(0), .DEST_ENABLE(0),
        .USER_ENABLE(0), .LAST_ENABLE(1), .ARB_TYPE_ROUND_ROBIN(0), .ARB_LSB_HIGH_PRIORITY(1)) arb (
        .clk(clk), .rst(rst),
        .s_axis_tdata({head_data, inj_data}), .s_axis_tkeep(2'b11), .s_axis_tvalid({fwd_valid, inj_valid}),
        .s_axis_tready(arb_s_ready), .s_axis_tlast(2'b11), .s_axis_tid(16'd0), .s_axis_tdest(16'd0),
        .s_axis_tuser(2'b00),
        .m_axis_tdata(out_data), .m_axis_tkeep(), .m_axis_tvalid(out_valid),
        .m_axis_tready(out_ready),
        .m_axis_tlast(), .m_axis_tid(), .m_axis_tdest(), .m_axis_tuser());

    localparam [2:0] DST = (i+N-1)%N;
    localparam [2:0] SRC = i;
    initial inj_data = {DST, SRC, 2'd0};

    always @(posedge clk) begin
        if (inj_valid && arb_s_ready[0]) begin
            sent = sent + 1;
            inj_data[1:0] <= inj_data[1:0] + 2'd1;
            last_progress = cycle;
        end
        if (head_eject) begin
            got = got + 1;
            last_progress = cycle;
            $display("EJECT cycle=%0d router=%0d src=%0d", cycle, i, head_data[4:2]);
        end
        if (fwd_valid && arb_s_ready[1]) last_progress = cycle;
    end
end
endgenerate

integer k, total_sent, total_got;
initial begin
    if (!$value$plusargs("bubble=%d", bubble)) bubble = 0;
    if (!$value$plusargs("vcd=%s", vcd_name)) vcd_name = "ring.vcd";
    $dumpfile(vcd_name);
`ifdef DUMP_ALL
    $dumpvars(0, ring_tb);
`else
    $dumpvars(1, ring_tb.cycle);
    $dumpvars(0, ring_tb.r[0].out_valid, ring_tb.r[0].out_ready, ring_tb.r[0].depth, ring_tb.r[0].head_valid, ring_tb.r[0].head_data, ring_tb.r[0].head_eject, ring_tb.r[0].fwd_valid, ring_tb.r[0].arb_s_ready, ring_tb.r[0].inj_valid, ring_tb.r[0].sent, ring_tb.r[0].got, ring_tb.r[0].down_depth);
    $dumpvars(0, ring_tb.r[1].out_valid, ring_tb.r[1].out_ready, ring_tb.r[1].depth, ring_tb.r[1].head_valid, ring_tb.r[1].head_data, ring_tb.r[1].head_eject, ring_tb.r[1].fwd_valid, ring_tb.r[1].arb_s_ready, ring_tb.r[1].inj_valid, ring_tb.r[1].sent, ring_tb.r[1].got, ring_tb.r[1].down_depth);
    $dumpvars(0, ring_tb.r[2].out_valid, ring_tb.r[2].out_ready, ring_tb.r[2].depth, ring_tb.r[2].head_valid, ring_tb.r[2].head_data, ring_tb.r[2].head_eject, ring_tb.r[2].fwd_valid, ring_tb.r[2].arb_s_ready, ring_tb.r[2].inj_valid, ring_tb.r[2].sent, ring_tb.r[2].got, ring_tb.r[2].down_depth);
    $dumpvars(0, ring_tb.r[3].out_valid, ring_tb.r[3].out_ready, ring_tb.r[3].depth, ring_tb.r[3].head_valid, ring_tb.r[3].head_data, ring_tb.r[3].head_eject, ring_tb.r[3].fwd_valid, ring_tb.r[3].arb_s_ready, ring_tb.r[3].inj_valid, ring_tb.r[3].sent, ring_tb.r[3].got, ring_tb.r[3].down_depth);
`endif
end

always @(posedge clk) begin
    cycle <= cycle + 1;
    if (cycle == 2) rst <= 1'b0;
    if (cycle == CYCLES) begin
        total_sent = r[0].sent + r[1].sent + r[2].sent + r[3].sent;
        total_got = r[0].got + r[1].got + r[2].got + r[3].got;
        $display("SUMMARY bubble=%0d injected=%0d delivered=%0d last_progress_cycle=%0d depth=%0d,%0d,%0d,%0d",
                 bubble, total_sent, total_got, last_progress,
                 r[0].depth, r[1].depth, r[2].depth, r[3].depth);
        $finish;
    end
end
endmodule
