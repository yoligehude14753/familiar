// Prob085 shift4 — 依据规格独立编写（未参考任何外部实现）
// 4-bit 右移寄存器；areset 异步、上升沿有效，复位清零；
// load 同步高有效装载 data[3:0]；ena 同步高有效右移（q[3] 补 0，q[0] 移出消失）；
// load 与 ena 同时为 1 时 load 优先。时序逻辑在 clk 上升沿触发。
module TopModule (
  input clk,
  input areset,
  input load,
  input ena,
  input [3:0] data,
  output [3:0] q
);

  reg [3:0] q_reg;

  always @(posedge clk or posedge areset) begin
    if (areset) begin
      q_reg <= 4'b0000;
    end else if (load) begin
      q_reg <= data;
    end else if (ena) begin
      q_reg <= {1'b0, q_reg[3:1]};
    end
  end

  assign q = q_reg;

endmodule
