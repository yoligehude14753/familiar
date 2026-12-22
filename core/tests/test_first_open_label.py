# 首次见面时用户自己告诉助理的事（origin=device:first_open）不能被说成「手机数据」。
from pam.chat.first_screen import LABELS
from pam.chat.intro import DEVICE_ORIGIN
from pam.mem.memory_source import ORIGIN_KIND_NAME


def test_first_open_has_own_label():
    source = DEVICE_ORIGIN.partition(":")[2]
    assert source in LABELS
    assert LABELS[source][0] != ORIGIN_KIND_NAME["device"][0]
