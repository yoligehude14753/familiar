# 遗忘的禁用表（mem/forget_block.py）：只做两件事——遗忘执行时按它删现有数据，以及作为 {{no_record}} 交给写记忆的步骤和主聊天自己遵守。
# 写入处不再拦截（用户 12-01 定：代码拦截是打补丁，去掉）。假模型，不连网。
from __future__ import annotations

from pam import prompts


def test_forget_writes_table_and_no_record_lists_topic(app):
    app.forget.topic(["阿杰"])
    assert "阿杰" in app.forget.blocked()["terms"]
    assert "阿杰" in app.forget.no_record()


def test_no_record_empty_without_topics(app):
    assert app.forget.no_record() == ""


def test_main_chat_system_prompt_carries_no_record(app):
    app.forget.topic(["阿杰"])
    note = app.forget.no_record()
    assert note in prompts.render("blocks/user_chat/memory", no_record=note)
    assert note in app.agent.prompt.build_system("main", "你好", None)


def test_ingest_no_longer_blocks_at_write(app):
    """写入处不拦：被忘的说法再报上来照常入库，由写记忆的模型按 {{no_record}} 自己不记。"""
    app.ingest.register_source("android.sms", platform="android", origin_kind="message")
    app.forget.block(["阿杰"])
    assert app.ingest.put_observations("android.sms", [{"kind": "sms", "text": "阿杰约你周五吃饭"}, {"kind": "sms", "text": "包裹到了"}]) == 2


def test_line_scrub_catches_dotted_terms():
    """G05-F3：按句号切会把 node.js 切成两段漏掉；按行删整行都删。"""
    from pam.mem.forget_run import ForgetScope
    from pam.mem.forget_block import term_hit

    scope = ForgetScope(terms=("node.js",), hit=lambda s: term_hit(s, ["node.js"]))
    assert scope.line_scrub("他最近在学 node.js 写后端。\n周末去爬山。") == "周末去爬山。"


def test_labeled_line_is_removed_with_its_label(app):
    """G05-F4：USER.md「阿杰的生日：5 月 3 日」整行删掉，标签不留；其它行不动。"""
    app.ws.write("USER.md", "# USER\n\n称呼：小王\n阿杰的生日：5 月 3 日\n")
    app.forget.topic(["阿杰"])
    user = app.ws.read("USER.md")
    assert "阿杰" not in user and "称呼：小王" in user
