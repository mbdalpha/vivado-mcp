library ieee;
use ieee.std_logic_1164.all;

entity mux4_tb is
end entity mux4_tb;

architecture sim of mux4_tb is
  signal d_tb   : std_logic_vector(3 downto 0) := "0000";
  signal sel_tb : std_logic_vector(1 downto 0) := "00";
  signal y_tb   : std_logic;
begin
  uut : entity work.mux4
    port map (d => d_tb, sel => sel_tb, y => y_tb);

  stimulus : process
  begin
    d_tb <= "1010"; sel_tb <= "00"; -- Case A
    wait for 20 ns;
    assert y_tb = '0' report "sel=00 should pass d(0)" severity error;
    sel_tb <= "01"; -- Case B
    wait for 20 ns;
    assert y_tb = '1' report "sel=01 should pass d(1)" severity error;
    sel_tb <= "10"; -- Case C
    wait for 20 ns;
    sel_tb <= "11"; -- Case D
    wait for 20 ns;
    report "mux4 test finished";
    wait;
  end process;
end architecture sim;
