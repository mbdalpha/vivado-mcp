library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use work.counter_pkg.all;

entity counter is
  generic (WIDTH : positive := 4);
  port (
    clk    : in  std_logic;
    rst    : in  std_logic;
    enable : in  std_logic;
    count  : out std_logic_vector(WIDTH-1 downto 0)
  );
end entity counter;

architecture rtl of counter is
  signal value : unsigned(WIDTH-1 downto 0) := to_unsigned(RESET_VALUE, WIDTH);
begin
  process (clk)
  begin
    if rising_edge(clk) then
      if rst = '1' then
        value <= to_unsigned(RESET_VALUE, WIDTH);
      elsif enable = '1' then
        value <= value + 1;
      end if;
    end if;
  end process;
  count <= std_logic_vector(value) after 1 ns;
end architecture rtl;
