#!/usr/bin/perl
# 干什么：给一条命令加超时（macOS 没有 timeout/gtimeout）：命令放进自己的进程组，超时先 TERM 整组、10 秒后 KILL，退出码 124；否则原样返回命令的退出码。
# 怎么跑：with_timeout.sh <秒> <命令> [参数...]；发版脚本每一步用它包一层（release_now.sh 的 step）。命令的 stdin 接 /dev/null（后台进程组读终端会被挂起）。
# 需要：系统自带 perl。Ctrl-C / TERM 会转发给整组。
use strict; use warnings; use POSIX ();
my $secs = shift @ARGV; die "用法: with_timeout.sh <秒> <命令...>\n" unless defined $secs && $secs =~ /^\d+$/ && @ARGV;
my $pid = fork() // die "fork: $!\n";
if ($pid == 0) {
  setpgrp(0, 0);
  open(STDIN, '<', '/dev/null');
  exec { $ARGV[0] } @ARGV or do { print STDERR "with_timeout: 无法执行 $ARGV[0]: $!\n"; POSIX::_exit(127) };
}
my $timed_out = 0;
sub kill_group { kill 'TERM', -$pid; for (1..10) { last if waitpid($pid, POSIX::WNOHANG()) > 0; sleep 1 } kill 'KILL', -$pid; }
$SIG{ALRM} = sub { $timed_out = 1; print STDERR "with_timeout: 超过 ${secs}s，终止: @ARGV\n"; kill_group(); };
$SIG{INT} = $SIG{TERM} = sub { kill_group(); exit 130 };
alarm $secs;
my $r; do { $r = waitpid($pid, 0) } while ($r == -1 && $!{EINTR});
my $st = $?;
alarm 0;
exit 124 if $timed_out;
exit(($st & 127) ? 128 + ($st & 127) : $st >> 8);
