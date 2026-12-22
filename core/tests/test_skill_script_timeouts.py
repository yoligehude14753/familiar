# 技能脚本里联网 / 连设备 / 调 TTS 的 subprocess.run 必须带 timeout：npm ci、adb、node 渲染、say / espeak 卡住时脚本会挂死，
# 只能靠外层 tool_timeout_s 杀。其余（本地 ffmpeg/ffprobe/iverilog 等，时长取决于素材）不加死超时，清单见修复报告。
import ast
from pathlib import Path
import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[1] / "catalog" / "inspiration"
MUST = ["extra-remotion/scripts/render_project.py", "scope-auto-accounting/scripts/capture_notifications.py",
        "scope-auto-accounting/scripts/post_test_notifications.py", "b-317/scripts/run.py", "b-258/scripts/story_ops.py",
        "scope-xiaolin-video/scripts/narrate_say.py"]


def untimed(path: Path) -> list[int]:
    out = []
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(n, ast.Call) and ast.unparse(n.func) in ("subprocess.run", "subprocess.check_output", "subprocess.call") and not any(k.arg == "timeout" for k in n.keywords):
            out.append(n.lineno)
    return out


def test_networked_and_device_scripts_have_timeouts():
    assert {f: untimed(ROOT / f) for f in MUST} == {f: [] for f in MUST}
