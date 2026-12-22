# 校验一期多模态25项的冻结身份、技能体例和公开证据边界。
# 运行：uv run pytest tests/test_inspiration_multimodal_packages.py。
# 依赖：既有 pam.skills/yamlish 与本批技能包，不需要模型或媒体渲染。
import json
import re
from pathlib import Path

import pytest

from pam.base import yamlish
from pam.feeds.inspiration_catalog import Catalog
from pam.tools.skills.skills import Skills
# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)


ROOT = Path(__file__).resolve().parents[1] / "catalog" / "inspiration"
# 本机 home 路径（macOS /Users/<名字>/、Linux /home/<名字>/），公开包里不能留
HOME_PATH = re.compile(rb"/(?:Users|home)/[A-Za-z0-9._-]+/")
NAMES = {
    "a-588": "GIF表情工坊",
    "v-edit-image": "图片精修工作室",
    "b-019": "流程架构制图师",
    "b-036": "产品宣传片工作室",
    "scope-xiaolin-video": "小Lin式财经视频工作室",
    "b-031": "口播精剪师",
    "b-030": "素材剪辑台",
    "v-generate-video": "AI视频镜头工坊",
    "extra-remotion": "数据动画工作室",
    "m-voice-subtitles": "视频配音字幕台",
    "b-357": "长视频切片器",
    "b-360": "CAD工程制图师",
    "b-038": "低模场景工坊",
    "scene-video-engineer-rerun": "仿真纠错工作台",
    "b-037": "3D打印建模师",
    "scene-video-engineer-waveform": "波形差异分析仪",
    "scene-video-sales-print": "3D打印任务管家",
    "scene-video-engineer-compare": "芯片架构比较器",
    "scene-video-engineer-handoff": "设计验证协作台",
    "scene-video-engineer-microarchitecture": "微架构可视化工作室",
    "scene-video-engineer-systemc": "SystemC仿真工作台",
    "b-034": "演出摄影预演室",
    "scene-video-engineer-requirements": "芯片需求管理台",
    "scene-video-engineer-downstream": "工程变更追踪器",
    "scene-video-engineer-deadlock": "PCIe死锁分析仪",
}


def package_file(package, relative):
    assert isinstance(relative, str) and relative
    assert not Path(relative).is_absolute()
    assert ".." not in relative.split("/") and "\\" not in relative
    path = (package / relative).resolve(strict=True)
    assert path.is_relative_to(package.resolve())
    assert path.is_file()
    return path


def home_path_leaks(package):
    """包里仍含本机 home 路径的文本文件（二进制文件跳过）。"""
    leaks = []
    for path in sorted(package.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        data = path.read_bytes()
        if b"\0" not in data[:8000] and HOME_PATH.search(data):
            leaks.append(str(path.relative_to(package)))
    return leaks


@pytest.mark.parametrize("catalog_id", NAMES)
def test_frozen_multimodal_package(catalog_id):
    package = ROOT / catalog_id
    document = json.loads((package / "catalog.json").read_text())
    descriptor = yamlish.loads((package / "skill.yaml").read_text())
    markdown = (package / "SKILL.md").read_text()
    assert document["schema_version"] == 1
    entry = document["entry"]
    assert entry["id"] == catalog_id
    assert entry["name"] == NAMES[catalog_id]
    assert entry["market_category"] == "多模态"
    assert entry["skill_ref"] == descriptor["name"]
    assert descriptor["title"] == NAMES[catalog_id]
    assert Skills.validate(descriptor, markdown) == []
    assert entry["source"]
    for source in entry["source"]:
        assert source["url"] and source["license"]
    requirements = {item["id"] for item in document["prerequisites"]}
    fixture = document.get("fixture") or {}
    for item in fixture.get("files", []):
        package_file(package, item["path"])
        assert item["prerequisite_id"] in requirements
        assert item["source"] and item["license"]
        if item["public"]:
            assert item["license"].strip().casefold() not in {"unknown", "未知", "待确认"}
    # 状态取自包本身，下面按状态核对证据，不写死某个包现在是哪个状态
    state = entry["publish_state"]
    # 契约校验含「示意录屏只能挂在 showcase 上」，包升级后忘了换实录就会在这里报
    assert Catalog.validate(package) == []
    media = document.get("media")
    evidence = document["evidence"]
    if media:
        for field in ("gif", "poster", "source_video"):
            package_file(package, media[field])
        if media["recording_kind"] == "illustrative":
            # 示意录屏不能冒充某次真实运行
            assert media["run_id"] is None and evidence["run_id"] is None
            assert evidence["verified"] is False
        else:
            assert media["recording_kind"] == "actual_run"
            assert media["run_id"] == evidence["run_id"]
    if state in {"blocked", "draft"}:
        assert not evidence.get("verified")
    if state in {"demo_verified", "published"} or evidence.get("verified"):
        # 声称实跑过就要有 run_id 和对得上的成功回执
        assert evidence["verified"] is True and str(evidence["run_id"]).startswith("insrun_")
        receipt = json.loads(package_file(package, evidence["run_record"]).read_text())
        assert receipt["run_id"] == evidence["run_id"] and receipt["status"] == "succeeded"
    if state == "published":
        assert evidence["license_verified"]
        assert media and media["public"]
        assert fixture.get("files")
        assert all(item["public"] for item in fixture["files"])
        # 发布即公开分发，随包文件要先去掉本机路径
        assert home_path_leaks(package) == []
