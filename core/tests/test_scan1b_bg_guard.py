# 补扫·核心1b：后台动用户机器的护栏（bg_guard）的根治回归：
#   后台判「只读」只看第一个词：env rm、awk system()、sort -o 这类名单里的命令自带的写法放过去了；局域网地址另有一套比 lan_guard 窄的正则。
# 运行：cd core && uv run pytest tests/test_scan1b_bg_guard.py -q
import pytest

from pam.tasking import bg_guard


@pytest.mark.parametrize("cmd", [
    "env rm -rf ~/Documents/x", "command rm -rf x", "/usr/bin/env FOO=1 rm x",
    "awk 'BEGIN{system(\"rm -rf x\")}'", "sort -o out.txt in.txt", "find . -fprint out.txt",
    "ifconfig en0 down", "date -s 2020-01-01",
])
def test_read_only_not_fooled_by_listed_command_with_write_switch(cmd):
    assert not bg_guard.read_only_command(cmd)


@pytest.mark.parametrize("cmd", ["env", "env FOO=1 ls -la", "command -v git", "awk '{print $1}' a.txt", "sort -u a.txt | head", "date +%Y-%m-%d", "ifconfig"])
def test_read_only_still_allows_plain_reads(cmd):
    assert bg_guard.read_only_command(cmd)


@pytest.mark.parametrize("cmd,host", [
    ("curl -X POST http://2130706433/x", "2130706433"), ("nc 127.1 22", "127.1"),
    ("curl -d a http://[::1]:8080/", "::1"), ("scp f me@192.168.1.5:/tmp", "192.168.1.5"), ("curl -d a http://0x7f000001/", "0x7f000001"),
])
def test_lan_targets_same_reading_as_lan_guard(cmd, host):
    assert host in bg_guard.lan_targets(cmd)


def test_lan_targets_ignores_public():
    assert bg_guard.lan_targets("curl -d a https://example.com/api") == [] and bg_guard.lan_targets("curl http://8.8.8.8/") == []
