#!/usr/bin/perl
# 干什么：按「多久没有进展」判卡住：命令连续 <秒> 既没有任何输出、IDLE_WATCH 目录里也没有文件变化，才终止整个进程组（TERM，10 秒后 KILL），退出码 124。不设总时长，慢但一直有进展的照常等。
# 怎么跑：[IDLE_WATCH=目录1:目录2] with_idle_timeout.sh <秒> <命令> [参数...]；release_now.sh 的 step 用它包每一步。输出原样转出（stdout+stderr 合并），stdin 接 /dev/null。
# 需要：系统自带 perl。Ctrl-C / TERM 转发给整组；命令正常结束时不杀它留下的后台进程（如 Gradle daemon）。
use strict; use warnings; use POSIX (); use IO::Select; use File::Find ();
my $idle = shift @ARGV;
die "用法: with_idle_timeout.sh <秒> <命令...>\n" unless defined $idle && $idle =~ /^\d+$/ && @ARGV;
my @watch = grep { -d } split /:/, ($ENV{IDLE_WATCH} // '');
pipe(my $r, my $w) or die "pipe: $!\n";
my $pid = fork() // die "fork: $!\n";
if ($pid == 0) {
  setpgrp(0, 0);
  open(STDIN, '<', '/dev/null'); open(STDOUT, '>&', $w); open(STDERR, '>&', $w); close $r;
  exec { $ARGV[0] } @ARGV or do { print STDERR "with_idle_timeout: 无法执行 $ARGV[0]: $!\n"; POSIX::_exit(127) };
}
close $w;
sub kill_group { kill 'TERM', -$pid; for (1..10) { last if waitpid($pid, POSIX::WNOHANG()) > 0; sleep 1 } kill 'KILL', -$pid; }
$SIG{INT} = $SIG{TERM} = sub { kill_group(); exit 130 };
# 监视目录里有没有比 $since 新的文件（找到一个就停）
sub changed_since {
  my $since = shift; my $hit = 0;
  eval { File::Find::find({ no_chdir => 1, wanted => sub { my $m = (lstat $_)[9]; if (defined $m && $m > $since) { $hit = 1; die "hit\n" } } }, @watch) };
  return $hit;
}
my $sel = IO::Select->new($r); my $last = time; my $next_scan = 0; my $st;
while (1) {
  if ($sel->count) {
    if ($sel->can_read(5)) { my $n = sysread($r, my $buf, 65536); if ($n) { syswrite(STDOUT, $buf); $last = time } else { $sel->remove($r) } }
  } else { sleep 1 }
  if (waitpid($pid, POSIX::WNOHANG()) == $pid) {
    $st = $?;
    while ($sel->count && $sel->can_read(0.2)) { my $n = sysread($r, my $b, 65536); last unless $n; syswrite(STDOUT, $b) }
    last;
  }
  my $now = time;
  if (@watch && $now - $last >= 30 && $now >= $next_scan) { $next_scan = $now + 30; $last = $now if changed_since($last); }
  if (time - $last >= $idle) {
    print STDERR "with_idle_timeout: 连续 ${idle}s 没有输出" . (@watch ? "、监视目录也没有文件变化" : "") . "，判定卡住: @ARGV\n";
    kill_group(); waitpid($pid, 0); exit 124;
  }
}
exit(($st & 127) ? 128 + ($st & 127) : $st >> 8);
