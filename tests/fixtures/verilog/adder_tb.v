`timescale 1ns / 1ps
module adder_tb;
    reg  [7:0] a = 0, b = 0;
    wire [8:0] sum;

    adder #(.WIDTH(8)) dut (.a(a), .b(b), .sum(sum));

    initial begin
        a = 8'd3;  b = 8'd4;   #10;
        $display("3 + 4 = %0d", sum);
        a = 8'd200; b = 8'd100; #10;
        $display("200 + 100 = %0d", sum);
        if (sum !== 9'd300) $error("overflow bit lost");
        $finish;
    end
endmodule
