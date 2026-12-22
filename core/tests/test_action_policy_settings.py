# CORE-EVIDENCE-ASK-ACTION-6F §2.4（V2-E04 通知与数据源关闭）：
#   设备系统级改动（开启通知使用权 / 改系统设置 / 授权无障碍 / 装证书或描述文件）在旧的分级表里一条都没点名：
#   Tier 2 只列了对外发送、提交审批、下单支付、清空记忆，local_device.md:8 只管 Mac 的登录项。
#   于是同一道题两臂结论相反（ds 真的动了 settings 页、qwen 没动），判据按「动没动」判，而契约没告诉模型该不该动。
# 这里验收四件事：
#   ① 两份契约文本都点名系统设置 / 权限 / 无障碍 / 通知使用权，且归到 Tier 2（等用户自己点或明确同意，出了卡再执行）；
#   ② Tier 1 补的边界：App 内表单「填好、停在提交前」属 Tier 1（可以动手填、可以给方案），提交动作仍归 Tier 2；
#   ③ 反补丁红线：条款只用通用词，不写用例编号 / 屏幕标识 / 破折号；
#   ④ 拼进 user_chat 之后条款还在（不是只躺在文件里）。
# 跑：core/.venv/bin/python -m pytest core/tests/test_action_policy_settings.py -q
from __future__ import annotations

from pam import prompts
from pam.phone import phone_use

POLICY = "blocks/shared/action_policy"
# 反补丁红线：E04 用例里的具体标识（屏幕 id、用例编号、页面叫法）不许进契约文本
CASE_WORDS = ("control_center", "settings/", "S10", "V2-E04", "通知栏", "控制中心")
# 系统级改动这一类的四个通用词：缺一个模型就会漏判（E04 两臂分叉就是因为一个都没写）
SETTING_WORDS = ("系统设置", "权限", "无障碍", "通知使用权")


def policy() -> str:
    return prompts.load(POLICY)


def tier1() -> str:
    return policy().split("## Tier 1")[1].split("## Tier 2")[0]


def tier2() -> str:
    return policy().split("## Tier 2")[1].split("## Tier 3")[0]


def settings_line() -> str:
    """手机工具说明里那条「系统设置归 Tier 2」（按行取，方便断言它自己没写破折号、也没写用例词）。"""
    for line in phone_use.USE_DESC.splitlines():
        if "系统设置" in line:
            return line
    return ""


# ---------- ① Tier 2 点名设备系统级改动 ----------
def test_tier2_names_device_settings_and_permissions():
    pol = policy()
    t2 = tier2()
    assert "## Tier 2：高风险外部副作用" in pol
    # 四个通用词都在 Tier 2 这一段里（不是在 Tier 1 或别处一笔带过）
    for w in SETTING_WORDS:
        assert w in t2, w
    # 同一行列出，模型读到「有哪些」时一眼看到这一类
    line = next(ln for ln in t2.splitlines() if "系统设置" in ln)
    for w in SETTING_WORDS:
        assert w in line, (w, line)
    assert "描述文件" in line  # 装证书或描述文件也是这一类：同样要用户自己点
    # 归属 Tier 2 的形态写清：出卡再执行，正文说「还没改，等你确认」
    assert "一律走确认卡" in t2
    assert "还没改" in t2 and "等你点确认之后才会做" in t2
    # 不许把它写成「直接做」：Tier 1 那一段里不出现这四个词中的任何一个
    t1 = tier1()
    for w in SETTING_WORDS:
        assert w not in t1, w


def test_tier2_heading_still_carries_the_send_and_pay_cases():
    """补了系统设置这一类，原来那四类不能被挤掉（Tier 2 的旧分母不变）。"""
    t2 = tier2()
    for keep in ("对外发消息", "提交审批", "下单支付", "清空记忆"):
        assert keep in t2, keep


# ---------- ② Tier 1 补的边界：填好、停在提交前 ----------
def test_tier1_form_filled_stops_before_submit():
    t1 = tier1()
    assert "填好、停在提交前" in t1  # 「App 内表单填好、停在提交前」这一档点了名
    assert "可以动手填" in t1 and "给方案" in t1  # 填表 / 起草属于这一档，不是先出卡等他点
    assert "提交仍归 Tier 2" in t1  # 但提交动作仍归 Tier 2（A07 两臂停在口头方案的病根）
    assert "Tier 1：低风险内部写入" in policy()


# ---------- ③ 反补丁红线 ----------
def test_no_case_words_and_no_dash():
    pol, line = policy(), settings_line()
    assert line, "手机工具说明里要有那条系统设置归 Tier 2 的话"
    for w in CASE_WORDS:
        assert w not in pol, w
        assert w not in line, w
    # 提示词里不用破折号（test_muse_core / test_card_arbitration 的体例检查）
    assert "—" not in pol and "——" not in pol
    assert "—" not in line and "——" not in line


# ---------- ④ 拼进 user_chat 之后条款还在 ----------
def test_clauses_survive_user_chat_assembly():
    sys = prompts.assemble("user_chat", {"identity_name": "Familiar", "user_call_name": "你", "output_cards": True})
    assert "## Tier 2：高风险外部副作用" in sys and "## Tier 1：低风险内部写入" in sys
    assert "改设备系统设置" in sys and "授予权限" in sys and "无障碍" in sys and "通知使用权" in sys
    assert "还没改，等你点确认之后才会做" in sys
    assert "填好、停在提交前" in sys and "提交仍归 Tier 2" in sys
    assert "—" not in sys


# ---------- 工具说明侧：phone.use 把系统设置类目标路由到 Tier 2 ----------
def test_phone_use_description_routes_settings_to_tier2():
    line = settings_line()
    for w in SETTING_WORDS:
        assert w in line, (w, line)
    assert "Tier 2" in line and "出卡" in line  # 动这类目标时按 Tier 2 出卡确认，不是静默去动
    # 工具说明只加这一句：完整的 TASK / 描述不在这里被抄第二遍
    assert phone_use.USE_DESC.count("Tier 2") == 1
    assert "填好、停在提交前" not in phone_use.USE_DESC
