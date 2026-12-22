# models.engine_progress 的结构化进度（任务 A）：PROGRESS 行里的数值全部透出成字段，老端读的 text 原样还在。
# 覆盖：JSON 和 k=v 两种形状、多字段、缺字段（是 None 不是 0）、percent 越界夹紧、percent 由 done/total 算出、解析失败只留 text。
from __future__ import annotations

import json
import os

from pam.model import engines


def write_log(app, text: str, running: bool = True):
    """往安装日志里写一段（和 install_start 一样用 RUN_MARK 分段，只看最后一次安装）。
    running=True 顺手写一个活着的 pid 文件（就是测试进程自己），这样 state=running、text 用 PROGRESS 那句。"""
    log, pid = engines._install_files(app)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(engines.RUN_MARK + "2026-12-16 10:00:00 test\n" + text, encoding="utf-8")
    if running:
        pid.write_text(str(os.getpid()), encoding="utf-8")
    else:
        pid.unlink(missing_ok=True)


def progress_line(payload) -> str:
    return "PROGRESS:" + (payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False))


def test_progress_json_line_exposes_every_number(app):
    """脚本用的就是 JSON 形状（install_engine.sh 的 progress()）：数值逐个透出，text 保持原样。"""
    write_log(app, "STEP:start:model\n" + progress_line(
        {"step": "model", "done_gb": 12.5, "total_gb": 50, "mbps": 17.2, "eta_min": 36, "percent": 25,
         "text": "已下 12.5 / 50 GB，当前 17.2 MB/s，还要约 36 分钟"}) + "\n")
    p = engines.install_progress(app)
    assert (p["percent"], p["done_gb"], p["total_gb"], p["mbps"], p["eta_min"]) == (25.0, 12.5, 50.0, 17.2, 36.0)
    assert p["stage"] == "model"
    assert p["text"] == "已下 12.5 / 50 GB，当前 17.2 MB/s，还要约 36 分钟"  # 老端还读它，一个字都不能变
    assert p["step"] == "model" and p["step_label"] == "下载引擎和模型"
    # 脚本没给序号：按它 step() 的固定顺序推刻度（model 是第 4 步，共 6 步）
    assert (p["step_index"], p["step_total"]) == (4, 6)


def test_progress_kv_line_is_read_too(app):
    """PROGRESS 后面跟 k=v 也认（脚本换写法不用改 Core），step 里给的就是阶段名。"""
    write_log(app, "STEP:start:wait\n" + progress_line(
        'step=wait done_gb=49.5 total_gb=50 mbps=0 eta_min=1 text="正在加载模型"') + "\n")
    p = engines.install_progress(app)
    assert (p["stage"], p["done_gb"], p["total_gb"], p["mbps"], p["eta_min"]) == ("wait", 49.5, 50.0, 0.0, 1.0)
    assert p["text"] == "正在加载模型"
    assert p["percent"] == 99.0  # 脚本没给 percent：从 done_gb / total_gb 算出来
    assert (p["step_index"], p["step_total"]) == (6, 6)


def test_progress_kv_accepts_commas_and_stage_name(app):
    """k=v 的另一种挤法（逗号分隔）和 stage=（阶段名而不是步名）都认。"""
    write_log(app, "STEP:start:model\n" + progress_line("stage=download,percent=40,done_gb=20,total_gb=50,step_index=3,step_total=6") + "\n")
    p = engines.install_progress(app)
    assert (p["stage"], p["percent"], p["done_gb"], p["step_index"], p["step_total"]) == ("download", 40.0, 20.0, 3, 6)


def test_progress_missing_fields_are_none_not_zero(app):
    """缺字段就是 None：没下一点数据时不能拿 0 当成「已经知道是 0」（端上要区分「未知」和「0 MB/s」）。"""
    write_log(app, "STEP:start:model\n" + progress_line({"step": "model", "text": "准备中"}) + "\n")
    p = engines.install_progress(app)
    assert p["state"] == "running"
    assert (p["percent"], p["done_gb"], p["total_gb"], p["mbps"], p["eta_min"]) == (None, None, None, None, None)
    assert p["text"] == "准备中" and p["stage"] == "model"


def test_progress_extra_keys_and_bad_numbers_are_ignored(app):
    """多字段忽略、写坏的数当没有（字符串数字、带 % 的认，乱七八糟的字符串不认），一个字段坏不拖累其它字段。"""
    write_log(app, "STEP:start:model\n" + progress_line(
        {"step": "model", "done_gb": "3.5", "total_gb": "?", "mbps": None, "eta_min": "12", "percent": "50%",
         "step_index": "0", "wat": [1, 2], "note": "x"}) + "\n")
    p = engines.install_progress(app)
    assert (p["done_gb"], p["total_gb"], p["mbps"], p["eta_min"], p["percent"]) == (3.5, None, None, 12.0, 50.0)
    assert p["step_index"] == 4  # "0" 不算有效序号（从 1 数），按 step 推成 4


def test_progress_percent_is_clamped(app):
    """脚本按估算算出来的 percent 可能越界：0–100 之外夹紧再给端上（进度条不会画到框外）。"""
    write_log(app, "STEP:start:model\n" + progress_line({"step": "model", "percent": -5}) + "\n")
    assert engines.install_progress(app)["percent"] == 0.0
    write_log(app, "STEP:start:model\n" + progress_line({"step": "model", "percent": 180}) + "\n")
    assert engines.install_progress(app)["percent"] == 100.0
    write_log(app, "STEP:start:model\n" + progress_line({"step": "model", "percent": 12.345}) + "\n")
    assert engines.install_progress(app)["percent"] == 12.3


def test_progress_percent_needs_a_real_total(app):
    """total_gb 是 0 或没有就不算（除零 / 无意义），percent 留 None。"""
    write_log(app, "STEP:start:model\n" + progress_line({"step": "model", "done_gb": 3, "total_gb": 0}) + "\n")
    assert engines.install_progress(app)["percent"] is None


def test_progress_unparsable_line_only_leaves_text(app):
    """解析失败只返回 text（绝不抛）：PROGRESS 行是脚本吐的，Core 读不懂就当没读到，安装本身照常在跑。"""
    write_log(app, "STEP:start:model\nPROGRESS:{not json at all\nPROGRESS:<<<>>>\n" + progress_line("") + "\n")
    p = engines.install_progress(app)
    assert p["state"] == "running" and p["step"] == "model"  # 安装照常在跑，只是这几行没读到数
    assert (p["percent"], p["done_gb"], p["total_gb"], p["mbps"], p["eta_min"], p["stage"]) == (None, None, None, None, None, "model")
    assert p["text"] == "下载引擎和模型…"  # 只剩老端那句（step_label + 省略号），一个字没变


def test_progress_stage_falls_back_to_text(app):
    """没有 STEP 行、PROGRESS 也没给阶段时，按日志文本推一个阶段（推不出就是 None）。"""
    write_log(app, progress_line({"done_gb": 3, "total_gb": 69, "text": "已下 3.0 / 69 GB"}) + "\n")
    assert engines.install_progress(app)["stage"] == "model"
    write_log(app, progress_line({"done_gb": 3, "total_gb": 69, "text": "准备好久了好慢"}) + "\n")
    assert engines.install_progress(app)["stage"] is None


def test_progress_terminal_step_maps_to_download_stage(app):
    """脚本的 terminal 步（安装 Strata 本体）在端上是 download 阶段：枚举写死，不跟着脚本的步名走。"""
    write_log(app, "STEP:start:terminal\n" + progress_line({"step": "terminal", "percent": 12}) + "\n")
    p = engines.install_progress(app)
    assert p["stage"] == "download" and p["step"] == "terminal" and p["step_label"] == "安装 Strata"


def test_progress_done_is_hundred_and_stage_done(app):
    """装完：stage=done、percent=100（总大小和已下大小这时已经不相等，别再拿它们算），text 还是那句老话。"""
    write_log(app, "STEP:start:model\n" + progress_line({"step": "model", "done_gb": 68, "total_gb": 69}) + "\n"
                   "STEP:done:model\nSTEP:start:wait\nSTEP:done:wait\n", running=False)
    p = engines.install_progress(app)
    assert p["state"] == "done" and p["stage"] == "done" and p["percent"] == 100.0
    assert p["text"] == "推理引擎装好了，正在接上"


def test_progress_idle_has_the_new_fields_as_none(app):
    """还没装过：老字段原样，新字段全 None（端上按类型读，不用先判有没有这个键）。"""
    p = engines.install_progress(app)
    assert (p["state"], p["step"], p["text"]) == ("idle", "", "")
    for k in ("percent", "done_gb", "total_gb", "mbps", "eta_min", "step_index", "step_total", "stage"):
        assert p[k] is None


def test_progress_keeps_earlier_numbers_when_a_later_line_omits_them(app):
    """脚本某一行少给几个数（wait 阶段没有 mbps）时，不把前面已经算出来的抹成 None。"""
    write_log(app, "STEP:start:model\n" + progress_line({"step": "model", "done_gb": 40, "total_gb": 50, "mbps": 9.5}) + "\n"
                   + progress_line({"step": "model", "percent": 80, "text": "快好了"}) + "\n")
    p = engines.install_progress(app)
    assert (p["done_gb"], p["total_gb"], p["mbps"], p["percent"]) == (40.0, 50.0, 9.5, 80.0)
    assert p["text"] == "快好了"
