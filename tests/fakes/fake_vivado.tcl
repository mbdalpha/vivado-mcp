# Stubs for the Vivado commands vivado-mcp issues. Every call is recorded.
fconfigure stdout -buffering line
set ::calls {}
set ::reports [file join [file dirname [file dirname [info script]]] fixtures reports]
set ::boot [lindex $argv 0]
set ::mode [lindex $argv 1]

proc version {args} { return 2099.1 }
proc get_parts {args} { return [list xcku3p-ffva676-1-e xc7a35tcpg236-1] }
proc fake_calls {} { return $::calls }
proc current_design {args} { lappend ::calls [list current_design {*}$args]; return counter }
proc get_runs {args} { return [list synth_1 impl_1] }
proc get_property {args} {
  set prop [lindex $args 0]
  set obj [lindex $args 1]
  if {$prop eq "TOP"} { return counter }
  if {$prop eq "STATUS"} { return [expr {$obj eq "synth_1" ? "synth_design Complete!" : "write_bitstream Complete!"}] }
  if {$prop eq "PROGRESS"} { return 100% }
  if {$prop eq "DIRECTORY" && [info exists ::env(FAKE_RUN_DIR)] && $obj in {synth_1 impl_1}} {
    return [file join $::env(FAKE_RUN_DIR) $obj]
  }
  return ""
}
proc synth_design {args} {
  lappend ::calls [list synth_design {*}$args]
  set i [lsearch $args -top]
  if {$i >= 0 && [lindex $args [expr {$i + 1}]] eq "broken_top"} {
    puts "ERROR: \[Synth 8-439\] module 'missing' not found \[/src/broken_top.v:3\]"
    error "ERROR: \[Common 17-69\] Command failed: Synthesis failed - please see the console or run log file for details"
  }
  puts "WARNING: \[Synth 8-7129\] Port enable in module counter is either unconnected or has no load"
  puts "WARNING: \[Synth 8-7129\] Port enable in module counter is either unconnected or has no load"
  puts "synth_design completed successfully"
  return
}
proc get_hw_devices {args} { lappend ::calls [list get_hw_devices {*}$args]; return xc7a35t_0 }
proc fake_sleep {ms} { after $ms; return slept }
proc unknown {cmd args} {
  if {[string match bogus* $cmd]} { error "invalid command name \"$cmd\"" }
  lappend ::calls [list $cmd {*}$args]
  set canned [dict create report_utilization utilization_impl.rpt report_timing_summary timing_met.rpt report_power power.rpt]
  set i [lsearch $args -file]
  if {$i >= 0} {
    set target [lindex $args [expr {$i + 1}]]
    set f [open $target w]
    if {[dict exists $canned $cmd]} {
      set src [open [file join $::reports [dict get $canned $cmd]]]
      puts -nonewline $f [read $src]
      close $src
    } else {
      puts $f "fake $cmd"
    }
    close $f
    return
  }
  if {$cmd in {write_checkpoint write_bitstream write_schematic}} {
    set f [open [lindex $args end] w]; puts $f "fake"; close $f
    return
  }
  if {[lsearch $args -return_string] >= 0} { return "fake $cmd report" }
  return ""
}

source $::boot
if {$::mode eq "gui"} { vwait forever }
