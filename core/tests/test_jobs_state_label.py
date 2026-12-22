# 运行中心每行的状态短词由 Core 写（S11-F4）：统一词表里每个词（含 orphaned）在中英文下都有人话，端上不再自己翻译。
from __future__ import annotations

import pytest

from pam.jobs import vocab
from pam.jobs.ui import state_label


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_jobs_ui_state_label_covers_vocab(lang):
    for word in vocab.WORDS:
        text = state_label(word, lang)
        assert text and text != word, (lang, word)
    assert state_label("orphaned", "zh") == "已中断，没人接着做"


def test_state_label_unknown_word_passes_through():
    assert state_label("not_a_state", "zh") == "not_a_state"
