// Testbench：按夹具周期结构驱动 DUT，逐周期打印上升沿后 1ns 采样的 q。
`timescale 1ns/1ps

module tb;
  reg clk;
  reg areset;
  reg load;
  reg ena;
  reg [3:0] data;
  wire [3:0] q;

  TopModule dut (
    .clk(clk),
    .areset(areset),
    .load(load),
    .ena(ena),
    .data(data),
    .q(q)
  );

  initial begin
    $dumpfile("wave.vcd");
    $dumpvars(0, tb);

    clk = 0;
    areset = 0; load = 0; ena = 0; data = 0;

    // cycle 0: areset=1 load=0 ena=0 data=6
    areset = 1; load = 0; ena = 0; data = 4'd6; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 0, q);
    // cycle 1: areset=1 load=0 ena=0 data=3
    areset = 1; load = 0; ena = 0; data = 4'd3; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 1, q);
    // cycle 2: areset=0 load=1 ena=0 data=7
    areset = 0; load = 1; ena = 0; data = 4'd7; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 2, q);
    // cycle 3: areset=0 load=1 ena=1 data=7
    areset = 0; load = 1; ena = 1; data = 4'd7; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 3, q);
    // cycle 4: areset=0 load=1 ena=0 data=14
    areset = 0; load = 1; ena = 0; data = 4'd14; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 4, q);
    // cycle 5: areset=0 load=1 ena=0 data=0
    areset = 0; load = 1; ena = 0; data = 4'd0; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 5, q);
    // cycle 6: areset=0 load=0 ena=1 data=15
    areset = 0; load = 0; ena = 1; data = 4'd15; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 6, q);
    // cycle 7: areset=0 load=1 ena=1 data=7
    areset = 0; load = 1; ena = 1; data = 4'd7; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 7, q);
    // cycle 8: areset=0 load=0 ena=0 data=13
    areset = 0; load = 0; ena = 0; data = 4'd13; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 8, q);
    // cycle 9: areset=0 load=0 ena=1 data=5
    areset = 0; load = 0; ena = 1; data = 4'd5; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 9, q);
    // cycle 10: areset=0 load=0 ena=1 data=4
    areset = 0; load = 0; ena = 1; data = 4'd4; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 10, q);
    // cycle 11: areset=0 load=0 ena=0 data=14
    areset = 0; load = 0; ena = 0; data = 4'd14; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 11, q);
    // cycle 12: areset=0 load=1 ena=0 data=1
    areset = 0; load = 1; ena = 0; data = 4'd1; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 12, q);
    // cycle 13: areset=0 load=1 ena=0 data=13
    areset = 0; load = 1; ena = 0; data = 4'd13; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 13, q);
    // cycle 14: areset=0 load=0 ena=0 data=11
    areset = 0; load = 0; ena = 0; data = 4'd11; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 14, q);
    // cycle 15: areset=0 load=1 ena=0 data=7
    areset = 0; load = 1; ena = 0; data = 4'd7; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 15, q);
    // cycle 16: areset=0 load=0 ena=1 data=5
    areset = 0; load = 0; ena = 1; data = 4'd5; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 16, q);
    // cycle 17: areset=0 load=1 ena=0 data=15
    areset = 0; load = 1; ena = 0; data = 4'd15; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 17, q);
    // cycle 18: areset=0 load=1 ena=0 data=5
    areset = 0; load = 1; ena = 0; data = 4'd5; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 18, q);
    // cycle 19: areset=0 load=0 ena=1 data=10
    areset = 0; load = 0; ena = 1; data = 4'd10; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 19, q);
    // cycle 20: areset=0 load=0 ena=0 data=0
    areset = 0; load = 0; ena = 0; data = 4'd0; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 20, q);
    // cycle 21: areset=0 load=1 ena=1 data=4
    areset = 0; load = 1; ena = 1; data = 4'd4; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 21, q);
    // cycle 22: areset=0 load=0 ena=0 data=4
    areset = 0; load = 0; ena = 0; data = 4'd4; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 22, q);
    // cycle 23: areset=0 load=1 ena=1 data=8
    areset = 0; load = 1; ena = 1; data = 4'd8; #1; @(posedge clk); #1; $display("cycle %0d q=%0d", 23, q);

    $finish;
  end

  always #5 clk = ~clk;
endmodule
