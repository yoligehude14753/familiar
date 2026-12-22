// Parameterized PicoRV32 measurement bench, derived from upstream testbench_ez.v (public domain).
`timescale 1 ns / 1 ps
module testbench;
`ifndef CFG_SHAMT
`define CFG_SHAMT 7
`endif
	parameter integer SHAMT = `CFG_SHAMT;
`ifndef CFG_BARREL_SHIFTER
`define CFG_BARREL_SHIFTER 0
`endif
	parameter integer BARREL_SHIFTER = `CFG_BARREL_SHIFTER;
`ifndef CFG_TWO_STAGE_SHIFT
`define CFG_TWO_STAGE_SHIFT 1
`endif
	parameter integer TWO_STAGE_SHIFT = `CFG_TWO_STAGE_SHIFT;
`ifndef CFG_ENABLE_COUNTERS
`define CFG_ENABLE_COUNTERS 1
`endif
	parameter integer ENABLE_COUNTERS = `CFG_ENABLE_COUNTERS;
`ifndef CFG_LATCHED_MEM_RDATA
`define CFG_LATCHED_MEM_RDATA 0
`endif
	parameter integer LATCHED_MEM_RDATA = `CFG_LATCHED_MEM_RDATA;
`ifndef CFG_CATCH_MISALIGN
`define CFG_CATCH_MISALIGN 1
`endif
	parameter integer CATCH_MISALIGN = `CFG_CATCH_MISALIGN;
`ifndef CFG_CATCH_ILLINSN
`define CFG_CATCH_ILLINSN 1
`endif
	parameter integer CATCH_ILLINSN = `CFG_CATCH_ILLINSN;
`ifndef CFG_ENABLE_PCPI
`define CFG_ENABLE_PCPI 0
`endif
	parameter integer ENABLE_PCPI = `CFG_ENABLE_PCPI;
`ifndef CFG_ENABLE_IRQ
`define CFG_ENABLE_IRQ 0
`endif
	parameter integer ENABLE_IRQ = `CFG_ENABLE_IRQ;
`ifndef CFG_ENABLE_MUL
`define CFG_ENABLE_MUL 0
`endif
	parameter integer ENABLE_MUL = `CFG_ENABLE_MUL;
`ifndef CFG_ENABLE_DIV
`define CFG_ENABLE_DIV 0
`endif
	parameter integer ENABLE_DIV = `CFG_ENABLE_DIV;
`ifndef CFG_COMPRESSED_ISA
`define CFG_COMPRESSED_ISA 0
`endif
	parameter integer COMPRESSED_ISA = `CFG_COMPRESSED_ISA;
`ifndef CFG_RUN_CYCLES
`define CFG_RUN_CYCLES 2000
`endif
	parameter integer RUN_CYCLES = `CFG_RUN_CYCLES;
	reg clk = 1;
	reg resetn = 0;
	wire trap;
	integer cycle = 0;
	always #5 clk = ~clk;
	always @(posedge clk) cycle <= cycle + 1;
	initial begin
		if ($test$plusargs("vcd")) begin
			$dumpfile("testbench.vcd");
			$dumpvars(0, testbench);
		end
		repeat (100) @(posedge clk);
		resetn <= 1;
		repeat (RUN_CYCLES) @(posedge clk);
		$display("done cycle=%0d trap=%0d", cycle, trap);
		$finish;
	end
	wire mem_valid;
	wire mem_instr;
	reg mem_ready;
	wire [31:0] mem_addr;
	wire [31:0] mem_wdata;
	wire [3:0] mem_wstrb;
	reg  [31:0] mem_rdata;
	always @(posedge clk) begin
		if (mem_valid && mem_ready && !mem_instr && mem_wstrb)
			$display("write cycle=%0d addr=0x%08x data=0x%08x", cycle, mem_addr, mem_wdata);
	end
	picorv32 #(
		.BARREL_SHIFTER(BARREL_SHIFTER),
		.TWO_STAGE_SHIFT(TWO_STAGE_SHIFT),
		.ENABLE_COUNTERS(ENABLE_COUNTERS),
		.LATCHED_MEM_RDATA(LATCHED_MEM_RDATA),
		.CATCH_MISALIGN(CATCH_MISALIGN),
		.CATCH_ILLINSN(CATCH_ILLINSN),
		.ENABLE_PCPI(ENABLE_PCPI),
		.ENABLE_IRQ(ENABLE_IRQ),
		.ENABLE_MUL(ENABLE_MUL),
		.ENABLE_DIV(ENABLE_DIV),
		.COMPRESSED_ISA(COMPRESSED_ISA)
	) uut (
		.clk(clk), .resetn(resetn), .trap(trap),
		.mem_valid(mem_valid), .mem_instr(mem_instr), .mem_ready(mem_ready),
		.mem_addr(mem_addr), .mem_wdata(mem_wdata), .mem_wstrb(mem_wstrb), .mem_rdata(mem_rdata)
	);
	reg [31:0] memory [0:255];
	initial begin
		memory[0] = 32'h 3fc00093;                        //       li   x1,1020
		memory[1] = 32'h 0000a023;                        //       sw   x0,0(x1)
		memory[2] = 32'h 0000a103;                        // loop: lw   x2,0(x1)
		memory[3] = (SHAMT << 20) | 32'h 00011193;        //       slli x3,x2,SHAMT
		memory[4] = 32'h 00110113;                        //       addi x2,x2,1
		memory[5] = 32'h 0020a023;                        //       sw   x2,0(x1)
		memory[6] = 32'h ff1ff06f;                        //       j    loop
	end
	always @(posedge clk) begin
		mem_ready <= 0;
		if (mem_valid && !mem_ready) begin
			if (mem_addr < 1024) begin
				mem_ready <= 1;
				mem_rdata <= memory[mem_addr >> 2];
				if (mem_wstrb[0]) memory[mem_addr >> 2][ 7: 0] <= mem_wdata[ 7: 0];
				if (mem_wstrb[1]) memory[mem_addr >> 2][15: 8] <= mem_wdata[15: 8];
				if (mem_wstrb[2]) memory[mem_addr >> 2][23:16] <= mem_wdata[23:16];
				if (mem_wstrb[3]) memory[mem_addr >> 2][31:24] <= mem_wdata[31:24];
			end
		end
	end
endmodule
