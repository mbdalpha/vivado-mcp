library ieee;
use ieee.std_logic_1164.all;

-- 4-to-1 multiplexer with a modelled gate delay.
entity mux4 is
  port (
    d   : in  std_logic_vector(3 downto 0);
    sel : in  std_logic_vector(1 downto 0);
    y   : out std_logic
  );
end entity mux4;

architecture behavioural of mux4 is
begin
  with sel select
    y <= d(0) after 3 ns when "00",
         d(1) after 3 ns when "01",
         d(2) after 3 ns when "10",
         d(3) after 3 ns when others;
end architecture behavioural;
