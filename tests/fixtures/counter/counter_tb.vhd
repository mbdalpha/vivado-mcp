library ieee;
use ieee.std_logic_1164.all;

entity counter_tb is
end entity counter_tb;

architecture sim of counter_tb is
  constant PERIOD : time := 10 ns;
  signal clk    : std_logic := '0';
  signal rst    : std_logic := '1';
  signal enable : std_logic := '0';
  signal count  : std_logic_vector(3 downto 0);
begin
  clk <= not clk after PERIOD / 2;

  dut : entity work.counter
    generic map (WIDTH => 4)
    port map (clk => clk, rst => rst, enable => enable, count => count);

  stimulus : process
  begin
    wait for 2 * PERIOD;
    rst <= '0';
    enable <= '1';
    wait until rising_edge(clk);
    wait for 5 * PERIOD;
    enable <= '0';
    wait for 2 * PERIOD;
    assert count = "0110" report "count should be 6" severity failure;
    wait;
  end process;
end architecture sim;
