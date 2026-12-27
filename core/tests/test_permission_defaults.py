# B10（Q5 / Q7）：Core 侧权限新装默认「询问」。exec_ask_all 例外（块 5 / 锁定决策 2A，B5b 收口）：缺这一段 / 缺这个键也读成 true，
# 升级用户不再保留「只问危险命令」的旧行为，只有显式写 false 才回到旧行为；其余项（读图 / 录音转文字 / 分享链接 / skill_install …）仍是不被静默改。
# 新装 = load_config 新写的 config.toml（[permissions] / [sources] media_text_default）；旧配置 = 摘掉这几段的升级前文件，读成旧行为（exec_ask_all 除外）。
# 覆盖：exec.run 每条先问（exec_any）、「这一类以后不用问」限期且旧授权不动、云端读图没选过先不发、录音转文字默认关、
# 产物分享链接先问且 7 天过期（旧链接不过期）、模型自助 skill_install 先问。
# 跑：uv run pytest tests/test_permission_defaults.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL

import asyncio
import tomllib

import pytest

from pam.conf.config import DEFAULT_TOML, load_config
from pam.entry.rpc import Rpc
from pam.guard import shell_warn
from pam.ingest import images, media_text
from pam.jobs.approval_card import DANGER_TOOL
from pam.store.db import now
from pam.tasking.sentinel import DANGER_SCOPE
from test_danger_confirm import card, run, view

# 分享链接是发给别人的：access.open_base 默认不给局域网 / tailnet 地址（http://192.168.x.x 只有同一张 Wi-Fi 里打得开），
# 所以要有一个对外入口（https 公网）；局域网地址照旧配着，用来证明它不会被拼进分享链接。
# 没有对外入口时按契约回 no_public_base、不给 /#/artifacts?a=… 和 /v1/shared/<tok> 这种裸路径。
@pytest.fixture(autouse=True)
def _lan_base(app):
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    app.cfg.internet_url = "https://familiar.example.org"  # 分享链接要一个对外入口：局域网地址不再当作分享地址（open_base 默认跳过 lan）

pytestmark = pytest.mark.asyncio


def fresh_cfg(tmp_path):
    return load_config(tmp_path / "pam-new")


def legacy_cfg(tmp_path):
    """升级用户的 config.toml：摘掉 [sources] ~ [modules] 之间新增的两段，就是升级前写下的文件。"""
    d = tmp_path / "pam-old"
    d.mkdir()
    a, b = DEFAULT_TOML.index("[sources]"), DEFAULT_TOML.index("[modules]")
    old = DEFAULT_TOML[:a] + DEFAULT_TOML[b:]
    assert "[permissions]" not in old
    (d / "config.toml").write_text(old, encoding="utf-8")
    return load_config(d, write_default=False)


# ---------- 新装 / 升级的配置取值 ----------
async def test_fresh_install_asks_by_default(tmp_path):
    cfg = fresh_cfg(tmp_path)
    assert (cfg.exec_ask_all, cfg.images_cloud_default, cfg.media_text_default) == (True, "ask", False)
    assert (cfg.share_link_ask, cfg.share_link_ttl_days, cfg.skill_install_ask) == (True, 7, True)
    assert cfg.calendar_write_ask is True and cfg.voice_model_ask is True
    doc = tomllib.loads((tmp_path / "pam-new" / "config.toml").read_text(encoding="utf-8"))
    assert doc["permissions"] == {"exec_ask_all": True, "execution_mode": "workspace", "images_cloud_default": "ask",
                                  "share_link_ask": True, "share_link_ttl_days": 7,
                                  "skill_install_ask": True, "calendar_write_ask": True, "voice_model_ask": True}
    assert cfg.execution_mode == "workspace"  # W02 / P16：Agent 执行模式的默认档是「工作区内修改」


async def test_upgrade_config_keeps_old_behaviour(tmp_path):
    """迁移用例：旧 config.toml 没有这几项，读图 / 录音转文字 / 链接按旧行为（放行、开、不过期），升级用户不被静默改。
    exec_ask_all 是唯一的例外（块 5 / 锁定决策 2A，B5b）：缺这一段 / 缺这个键也读成 true —— 每条命令都要问，只有显式 false 才回到旧行为。"""
    cfg = legacy_cfg(tmp_path)
    assert (cfg.exec_ask_all, cfg.images_cloud_default, cfg.media_text_default) == (True, "allow", True)
    assert (cfg.share_link_ask, cfg.share_link_ttl_days, cfg.skill_install_ask) == (False, 0, False)
    assert cfg.calendar_write_ask is False and cfg.voice_model_ask is False


# ---------- exec.run 每条先问（W02 / P16 之后：只有沙箱被显式关掉时才回到「每条都问」） ----------
async def test_exec_ask_all_cards_harmless_command_and_grant_is_listed(app, monkeypatch):
    monkeypatch.setenv("PAM_EXEC_BWRAP", "0")  # 沙箱关掉：回到「每条命令都先问」，下面的授权链路照旧
    app.cfg.exec_ask_all = True
    assert "exec_any" not in shell_warn.KEYS and shell_warn.EXEC_ANY in shell_warn.ALL_KEYS  # 10 类检测清单不变，兜底类另列
    t = asyncio.create_task(run(app, command="echo hi"))
    v = await card(app)
    assert [x["key"] for x in v["card"]["classes"]] == ["exec_any"] and v["card"]["classes"][0]["label"] == "运行命令"
    assert not t.done()  # 批之前没跑
    app.sentinel.decide(v["approval_id"], "allow_always", scope_kind=DANGER_SCOPE, by={"via": "card"})
    assert "hi" in (await t).get("output", "")
    assert view(app, v["approval_id"])["granted"]["value"] == "exec_any"
    gl = (await Rpc(app, asyncio.create_task).call("grants.list", {}, None))["grants"]
    assert [g["danger"]["key"] for g in gl if g["danger"]] == ["exec_any"]
    n = len(app.db.all("SELECT 1 FROM approvals WHERE tool=? AND audit=0", (DANGER_TOOL,)))
    assert "error" not in await run(app, command="echo again")  # 记过「以后不用问」：不再出卡
    assert len(app.db.all("SELECT 1 FROM approvals WHERE tool=? AND consumed_at IS NOT NULL", (DANGER_TOOL,))) == n + 1


async def test_exec_default_off_for_upgrade_config(app):
    """exec_ask_all=false（旧配置）：普通命令照旧直接跑，不出卡。"""
    app.cfg.exec_ask_all = False
    r = await run(app, command="echo plain")
    assert "plain" in r.get("output", "") and not app.db.all("SELECT 1 FROM approvals WHERE tool=?", (DANGER_TOOL,))


# ---------- 「这一类以后不用问」限期（W02 / C3：只在当前对话、8 小时、20 次） ----------
async def test_danger_grant_is_session_scoped_with_ttl_and_uses(app):
    t = asyncio.create_task(run(app, command="rm -rf /tmp/pam-b10-ttl-x"))
    v = await card(app)
    app.sentinel.decide(v["approval_id"], "allow_always", scope_kind=DANGER_SCOPE, by={"via": "card"})
    await t
    row = app.db.one("SELECT * FROM grants WHERE tool=? AND scope_value='rm_rf'", (DANGER_TOOL,))
    # 以前点一次「以后不用问」= 全局、永久、跨设备；现在只在这个对话里有效，有寿命、有次数
    assert row["lifetime"] == "session" and row["session_id"] == "main"
    assert row["expires_at"] and row["expires_at"] > now() + 7 * 3600
    assert (row["max_uses"], row["uses"]) == (20, 0)
    assert "rm_rf" in app.sentinel.danger_granted("main")
    with app.db.write() as c:
        c.execute("UPDATE grants SET expires_at=? WHERE grant_id=?", (now() - 1, row["grant_id"]))  # 到期
    assert "rm_rf" not in app.sentinel.danger_granted("main")
    gl = (await Rpc(app, asyncio.create_task).call("grants.list", {}, None))["grants"]
    assert not [g for g in gl if g["danger"]]  # 过期的不再列
    # 次数用完同样作废：下一次照常出卡
    with app.db.write() as c:
        c.execute("UPDATE grants SET expires_at=?, uses=max_uses WHERE grant_id=?", (now() + 3600, row["grant_id"]))
    assert "rm_rf" not in app.sentinel.danger_granted("main")
    # 旧授权（升级前记的，没有到期时间）原样有效
    with app.db.write() as c:
        c.execute("UPDATE grants SET expires_at=NULL, uses=0, max_uses=NULL WHERE grant_id=?", (row["grant_id"],))
    assert "rm_rf" in app.sentinel.danger_granted("main")


# ---------- 云端读图 / 录音转文字 ----------
async def test_cloud_image_default_follows_config_and_user_choice_wins(app):
    app.cfg.images_cloud_default = "ask"
    assert images.cloud_choice(app) == "ask"
    images.set_cloud_choice(app, "allow")  # 用户选过的原样算
    assert images.cloud_choice(app) == "allow"
    app.db.kv_set(images.KV_CLOUD, None)
    app.cfg.images_cloud_default = "allow"  # 升级用户：旧配置
    assert images.cloud_choice(app) == "allow"
    app.db.kv_set(images.KV_CLOUD, "ask")  # 旧版本存过的 ask 当时按放行，原样保留
    app.cfg.images_cloud_default = "ask"
    assert images.cloud_choice(app) == "allow"


async def test_media_text_default_follows_config(app):
    app.cfg.media_text_default = False
    assert media_text.on(app) is False
    media_text.set_on(app, True)
    assert media_text.on(app) is True  # 用户打开后算数
    app.db.kv_set(media_text.KV_ON, None)
    app.cfg.media_text_default = True
    assert media_text.on(app) is True  # 旧配置


# ---------- 分享链接 ----------
async def test_share_link_expires_after_ttl_and_old_links_never(app):
    app.cfg.share_link_ttl_days = 7
    a = app.artifacts
    aid = a.create("周报", "# 周报", "markdown")["artifact_id"]
    out = a.share(aid, link=True)
    tok = out["share_path"].rsplit("/", 1)[-1]
    assert a.shared(tok)["artifact_id"] == aid
    from pam.works.artifacts import SHARE_EXPIRES

    assert abs(float(app.db.kv_get(SHARE_EXPIRES + aid)) - now() - 7 * 86400) < 60
    app.db.kv_set(SHARE_EXPIRES + aid, str(now() - 1))
    assert a.shared(tok) is None and not app.db.kv_get("artifacts.share:" + aid)  # 到期：作废并撤销
    app.cfg.share_link_ttl_days = 0  # 旧配置：不写到期，不过期
    tok2 = a.share(aid, link=True)["share_path"].rsplit("/", 1)[-1]
    assert not app.db.kv_get(SHARE_EXPIRES + aid) and a.shared(tok2)["artifact_id"] == aid


async def test_expired_share_reports_unshared_everywhere(app):
    """到期后没人打开过链接：share / is_shared / shares 也都说没分享；share(link=True) 换一个新 token（S30-F1）。"""
    from pam.works.artifacts import SHARE_EXPIRES

    app.cfg.share_link_ttl_days = 1
    a = app.artifacts
    aid = a.create("周报", "# 周报", "markdown")["artifact_id"]
    old = a.share(aid, link=True)["share_path"].rsplit("/", 1)[-1]
    assert a.is_shared(aid) and [s["artifact_id"] for s in a.shares()] == [aid]
    app.db.kv_set(SHARE_EXPIRES + aid, str(now() - 1))  # 时钟拨过 1 天
    assert a.share(aid)["shared"] is False
    assert a.is_shared(aid) is False
    assert a.shares() == []
    new = a.share(aid, link=True)["share_path"].rsplit("/", 1)[-1]
    assert new != old and a.shared(new)["artifact_id"] == aid and a.shared(old) is None


async def test_share_tool_asks_first_time_only_when_configured(app):
    tool = app.tools.get("artifact.share")
    app.cfg.share_link_ask = False
    assert tool.approval_fn(app, {"artifact_id": "a1"}) == "never"
    app.cfg.share_link_ask = True
    assert tool.approval_fn(app, {"artifact_id": "a1"}) == "ask"
    app.db.kv_set("artifacts.share:a1", "tok")  # 已经分享过：重复调只回已有链接，不问
    assert tool.approval_fn(app, {"artifact_id": "a1"}) == "never"


# ---------- 模型自助 skill_install ----------
async def test_skill_install_asks_when_configured(app):
    tool = app.tools.get("skill_install")
    app.cfg.skill_install_ask = False
    assert tool.approval_fn(app, {"catalog_id": "x-1"}) == "never"
    app.cfg.skill_install_ask = True
    assert tool.approval_fn(app, {"catalog_id": "x-1"}) == "ask"


# ---------- 对话窗口：新装 0（每次问）、升级沿用 policy 的 1800 ----------


# ---------- 无人值守（主动工作单）的命令：新装默认没有他给过的长期授权就不跑（B10 C12） ----------
async def test_proactive_work_exec_is_held_without_standing_grant(app, monkeypatch):
    import json

    from pam.base.tool_api import ToolContext
    from conftest import unwrap_external
    from pam.initiative.proactive_work import ACT_ALLOW, CHECK_ALLOW, RESEARCH_ALLOW
    from pam.store.db import new_id

    assert not {"exec.run", "file.write", "phone.photos"} & set(RESEARCH_ALLOW)  # 研究 / 核实阶段不带动手的工具；phone.use 只在核实阶段用来看
    assert not {"exec.run", "file.write", "phone.photos"} & set(CHECK_ALLOW)
    assert {"exec.run", "file.write"} <= set(ACT_ALLOW)  # 动手那一轮才有，且只在相册素材这类 act_origins 里走
    monkeypatch.setenv("PAM_EXEC_BWRAP", "0")  # 「每条命令都先问」这一档现在只在沙箱被关掉时生效（W02 / P16）
    app.cfg.exec_ask_all = True
    ctx = ToolContext("task-s", origin="proactive_work", turn_id=new_id("turn"), allow=ALLOW_ALL)
    out = await app.tool_executor.exec_tool(new_id("call"), "exec.run", {"command": "echo unattended"}, ctx, "msg-host")
    r = json.loads(unwrap_external(out["content"]))
    assert "unattended" not in str(r.get("output", "")) and r.get("decision") == "held_unattended"
    assert not app.db.all("SELECT 1 FROM approvals WHERE tool=? AND status='pending' AND audit=0", (DANGER_TOOL,))  # 没人在场：不出卡


# ---------- setup.module：聊天里开关模块的确认口径（B10 C17：核实，不改行为） ----------
async def test_chat_module_switch_confirm_rules(app):
    from pam.conf import module_switch as ms

    specs = app.modules.specs
    off_default = [m for m, s in specs.items() if not s.default and not s.core][0]
    on_default = [m for m, s in specs.items() if s.default and not s.core and m not in ms.CONFIRM_OFF][0]
    assert ms.needs_confirm(app, off_default, True)  # 打开默认关的（实验项）：每次出确认卡
    assert ms.needs_confirm(app, "ingest", False) and ms.needs_confirm(app, "proactive", False)  # 关数据来源 / 主动消息：确认
    assert not ms.needs_confirm(app, on_default, False) and not ms.needs_confirm(app, on_default, True)  # 其余直接改，改完卡上有「撤销」


# ---------- 工具审批全表盘点（B10 C22）+ CalDAV 日历写入先问 ----------
async def test_calendar_write_asks_only_for_caldav_writes_when_configured(app):
    tool = next(t for t in app.tools.all() if t.name == "calendar.use")
    app.cfg.calendar_write_ask = False
    assert tool.approval_fn(app, {"action": "delete", "source": "caldav"}) == "never"  # 旧配置不变
    app.cfg.calendar_write_ask = True
    for w in ("create", "update", "delete", "reminders_set", "reminders_remove"):
        assert tool.approval_fn(app, {"action": w, "source": "caldav"}) == "ask"
    assert tool.approval_fn(app, {"action": "search", "source": "caldav"}) == "never"  # 读不问
    assert tool.approval_fn(app, {"action": "delete", "source": "android"}) == "never"  # 手机日历由手机三档管


# approval="never" 且没有 approval_fn 的工具里，对外 / 动设备 / 写外部账号的那几个，各自在哪一层被拦（盘点日期 2026-11-22；196 个 never 动作里其余是工作区内读写、
# 卡片展示、任务 / 目标 / 记忆 / 会话管理这类不碰外部的）。新增这类工具时必须在这里登记它靠什么把关，否则本测试红。
GATED_ELSEWHERE = {
    "exec.run": "tasking/danger.gate（新装 exec_ask_all 每条问，危险清单恒问）",
    "file.write": "工作区内写；Mac 节点路径走 PermissionScope",
    "file.edit": "同 file.write",
    "computer": "Mac 节点能力档（始终询问 / 允许 / 拒绝）",
    "clipboard": "Mac 节点能力档（写剪贴板属极不敏感例外）",
    "contacts.use": "手机三档 contacts 组（NodePolicy）",
    "phone.use": "phone_pay 付款卡 + 手机三档；无人值守 sentinel HELD",
    "phone.photos": "手机三档 photos 组",
    "phone.location": "手机三档 location 组",
    "phone.call_log": "手机三档 call_log 组",
    "phone.health": "手机三档 health 组",
    "phone.alarm": "极不敏感（闹钟），Q5 例外允许",
    "phone.ui": "手机三档 screen 组",
    "phone.audio": "手机三档（读音频权限）；Core 侧 ingest 源读取 + 录音转文字开关（phone.media_audio.precheck），关闭时不发到手机",
    "browser.browse": "浏览器任务内的付款 / 发送点按另有卡；读外来内容后 outside_ask",
    "cron.add": "outside_ask（读过外来内容后问）；定时任务到点执行出卡走 sentinel",
    "cron.update": "同 cron.add",
    "hooks.add": "outside_ask + hooks 模块默认关",
    "hooks.update": "同 hooks.add",
    "hooks.enable": "同 hooks.add",
    "device.unpair": "outside_ask",
    "setup.tune": "只改模型来源 / 上下文 / 等首字这几项，可撤；config 备份由 tune 自带",
    "setup.module": "module_switch：开实验项 / 关 ingest、proactive 出确认卡，其余有撤销",
    "permissions.grant": "必须来自用户本人这一轮的话（tools.source_error）",
    "permissions.revoke": "同 permissions.grant",
    "feedback.send": "发给 Familiar 团队，用户在聊天里明确要求才调；内容回显给用户",
    "comm.send": "会话间转话，不出本机；对外发送走 message / mail",
    "groups.post": "群组内发言，用户建的群，不是对外渠道",
    "idea.share": "分享灵感卡片（站内），不产生公网链接",
    "forget.confirm": "forget.plan 预览 + 用户本人确认后才删",
    "trash.put": "进回收站 30 天可恢复",
    "artifact.delete": "进回收站，且要用户本人 confirmed",
    "artifact.unshare": "收回，方向安全",
    "workflow.run": "工作流内的每个有后果步骤各自走自己的审批",
    "annual_report.generate": "仅用户本轮明确要求才触发，只读本机记录并在工作区产出年报 HTML 产物，不改用户文件、不出网",
    "annual_report.reangle": "同 annual_report.generate：仅用户要求时换个视角重出年报，复用已落盘 census，只改工作区年报产物",
    "annual_report.restyle": "同 annual_report.reangle（旧参数入口折成视角）：只重出年报产物，不改用户文件、不出网",
}


async def test_never_tools_with_consequence_are_all_accounted_for(app):
    from pam.base.tool_api import bind

    names = set()
    for t in app.tools.all():
        for an in (t.actions or {None: None}):
            b = bind(t, an) if an else t
            if b.approval == "never" and not b.approval_fn and b.location in ("node",) or (b.side_effect and b.approval == "never"):
                names.add(b.name)
    missing = sorted(n for n in names if n not in GATED_ELSEWHERE)
    assert not missing, f"这些 never 工具有设备 / 副作用却没登记靠什么把关：{missing}"


async def test_calendar_write_card_is_created_and_deny_blocks(app):
    from pam.base.tool_api import ToolContext
    from pam.store.db import new_id
    from test_sentinel import wait_pending

    tool = next(t for t in app.tools.all() if t.name == "calendar.use")
    app.cfg.calendar_write_ask = True
    ctx = ToolContext("main", origin="chat", turn_id=new_id("turn"), allow=ALLOW_ALL)
    from dataclasses import replace

    a = {"action": "delete", "source": "caldav", "uid": "x@familiar"}
    t = asyncio.create_task(app.sentinel.gate(replace(tool, approval=tool.approval_fn(app, a)), a, ctx))  # agent 里同样先由 approval_fn 现算
    rows = await wait_pending(app)
    assert rows[0]["tool"] == "calendar.use" and not t.done()  # 批之前不放行
    app.sentinel.decide(rows[0]["approval_id"], "deny")
    assert not (await t).allowed
