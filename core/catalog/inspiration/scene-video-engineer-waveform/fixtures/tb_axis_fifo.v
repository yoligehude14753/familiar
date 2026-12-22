// Testbench for alexforencich/verilog-axis axis_fifo (MIT). Written for this package.
// Stimulus: source sends 12 single-beat frames back to back from cycle 3,
// sink holds m_axis_tready low until cycle 20, then accepts every cycle.
`timescale 1ns/1ps
module tb_axis_fifo;
reg clk = 1'b0;
reg rst = 1'b1;
always #5 clk = ~clk;
reg  [7:0] s_axis_tdata = 8'd0;
reg        s_axis_tvalid = 1'b0;
wire       s_axis_tready;
wire [7:0] m_axis_tdata;
wire       m_axis_tvalid;
reg        m_axis_tready = 1'b0;
wire       m_axis_tlast;
wire [3:0] status_depth;
integer cycle = 0;
integer sent = 0;
integer received = 0;
reg [1023:0] vcd_name;
axis_fifo #(
    .DEPTH(8), .DATA_WIDTH(8), .KEEP_ENABLE(0), .LAST_ENABLE(1),
    .ID_ENABLE(0), .DEST_ENABLE(0), .USER_ENABLE(0), .RAM_PIPELINE(1)
) dut (
    .clk(clk), .rst(rst),
    .s_axis_tdata(s_axis_tdata), .s_axis_tkeep(1'b1), .s_axis_tvalid(s_axis_tvalid),
    .s_axis_tready(s_axis_tready), .s_axis_tlast(1'b1), .s_axis_tid(8'd0),
    .s_axis_tdest(8'd0), .s_axis_tuser(1'b0),
    .m_axis_tdata(m_axis_tdata), .m_axis_tkeep(), .m_axis_tvalid(m_axis_tvalid),
    .m_axis_tready(m_axis_tready), .m_axis_tlast(m_axis_tlast), .m_axis_tid(),
    .m_axis_tdest(), .m_axis_tuser(),
    .pause_req(1'b0), .pause_ack(),
    .status_depth(status_depth), .status_depth_commit(), .status_overflow(),
    .status_bad_frame(), .status_good_frame()
);
initial begin
    if (!$value$plusargs("vcd=%s", vcd_name)) vcd_name = "axis_fifo.vcd";
    $dumpfile(vcd_name);
    $dumpvars(1, tb_axis_fifo.cycle);
    $dumpvars(0, tb_axis_fifo.dut);
end
always @(posedge clk) begin
    cycle <= cycle + 1;
    if (cycle == 2) rst <= 1'b0;
    if (s_axis_tvalid && s_axis_tready) begin
        $display("IN  cycle=%0d data=%0d", cycle, s_axis_tdata);
        sent = sent + 1;
        s_axis_tdata <= s_axis_tdata + 8'd1;
    end
    s_axis_tvalid <= (cycle >= 3) && (sent < 12);
    if (m_axis_tvalid && m_axis_tready) begin
        $display("OUT cycle=%0d data=%0d", cycle, m_axis_tdata);
        received = received + 1;
    end
    m_axis_tready <= (cycle >= 20);
    if (cycle == 45) begin
        $display("DONE sent=%0d received=%0d", sent, received);
        $finish;
    end
end
endmodule
