"""全仓静态守卫：每个构造 hello 帧的地方都必须声明自己是哪种连接（proto/CONTRACT.md「临时消息流 v2」能力协商）。
Core 对未声明的聊天连接回 client_too_old 并以 4426 关闭（store/stream_v2.py StreamRegistry.connect）。v2 上线时漏改了一批
扫码加入 / claim 首登 / noVNC 查看页 / ops 与 e2e 脚本；下次协议升级时这个守卫先报出所有还没跟上的握手点。
认可的声明（出现在 hello 构造的附近即可）：stream_modes 含 "v2"、connection_role 为 "control"、mode 为 "bulk"、core_auth。
另外只对 web/src/annual-report-viewer.ts 中严格三字段 {type, mode, token} 的 mode:"annual_view"
年报只读 hello 单独放行（服务端 _annual_view 明确要求 set(hello) 恰好为这三个字段）。
运行：cd core && uv run pytest -q tests/test_hello_handshake_guard.py
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

SCAN_ROOTS = (
    "web/src",
    "android/app/src/main",
    "macos/Sources",
    "macos/scripts",
    "ios",
    "core/src/pam",
    "cli",
    "ops",
    "e2e",
)
SCANNED_SUFFIXES = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".html", ".kt", ".swift"}
SKIPPED_DIR_NAMES = {"node_modules", "out", "build", "dist", ".build", "target", "__pycache__", ".venv", ".gradle", "DerivedData"}

# 一处 hello 构造：Python / JS 对象字面量、Swift 字典、Kotlin buildJsonObject / mapOf
HELLO_CONSTRUCTION = re.compile(
    r"""["']?type["']?\s*:\s*["']hello["']"""
    r"""|put\(\s*"type"\s*,\s*"hello"\s*\)"""
    r"""|"type"\s+to\s+"hello\""""
)
KEY_VALUE_SEPARATOR = r"""["']?\]?\s*(?:[:=,]|\bto\b)\s*"""
DECLARATION_PATTERNS = {
    "stream_modes_v2": re.compile(r"stream_modes[\s\S]{0,80}?[\"']v2[\"']|stream_modes[\s\S]{0,40}?STREAM_MODE"),
    "connection_role_control": re.compile(r"connection_role" + KEY_VALUE_SEPARATOR + r"[\"']control[\"']"),
    "mode_bulk": re.compile(r"""["']mode["']?""" + KEY_VALUE_SEPARATOR + r"[\"']bulk[\"']|\bmode\s*:\s*[\"']bulk[\"']"),
    "core_auth": re.compile(r"core_auth"),
}
# 「附近」：hello 那一行往前 LINES_BEFORE 行、往后 LINES_AFTER 行（多行字面量、先建字典再补字段的写法都在这个窗口里）
LINES_BEFORE = 3
LINES_AFTER = 10

# 显式白名单：这些位置构造 hello 但不是连真 Core 的客户端，或故意发不合规 hello。键是仓库相对路径，值是理由。
# 目前为空：假服务端（如 macos/scripts/mock_core.py）只回 hello_ok、不构造 hello，本来就不会被扫到，不必列入。
EXEMPT_FILES: dict[str, str] = {}
EXEMPT_LINES: dict[tuple[str, str], str] = {}
# 专用年报只读 hello 的唯一合法位置：不豁免整个 Web 目录，只识别该文件中严格 shape 的字面量。
ANNUAL_VIEW_HELLO_FILE = "web/src/annual-report-viewer.ts"
ANNUAL_VIEW_HELLO_KEYS = frozenset({"type", "mode", "token"})
ANNUAL_VIEW_HELLO_CALL = re.compile(r"socket\.send\(\s*JSON\.stringify\(\s*\{([^{}]*)\}\s*\)\s*\)")
ANNUAL_VIEW_HELLO_PROPERTY = re.compile(r"""(["']?)([A-Za-z_][A-Za-z0-9_]*)\1\s*:\s*(.+)""")


def is_strict_annual_view_hello(relative: str, line: str) -> bool:
    """只认目标文件里 socket.send(JSON.stringify({type, mode, token})) 的严格三字段年报 hello。"""
    if relative != ANNUAL_VIEW_HELLO_FILE:
        return False
    match = ANNUAL_VIEW_HELLO_CALL.search(line)
    if not match:
        return False
    properties: dict[str, str] = {}
    for raw in match.group(1).split(","):
        part = raw.strip()
        if not part:
            return False
        prop = ANNUAL_VIEW_HELLO_PROPERTY.fullmatch(part)
        if not prop:
            return False
        key = prop.group(2)
        if key in properties:
            return False
        properties[key] = prop.group(3).strip()
    if set(properties) != ANNUAL_VIEW_HELLO_KEYS:
        return False
    return (
        properties["type"] in ("'hello'", '"hello"')
        and properties["mode"] in ("'annual_view'", '"annual_view"')
        and bool(properties["token"])
    )


def iter_source_files():
    for root_name in SCAN_ROOTS:
        root = REPO_ROOT / root_name
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if path.suffix not in SCANNED_SUFFIXES or not path.is_file():
                continue
            if SKIPPED_DIR_NAMES.intersection(path.relative_to(REPO_ROOT).parts):
                continue
            yield path


def find_undeclared_hellos() -> tuple[list[str], int]:
    """返回 (未声明的位置 "路径:行号: 原文", 扫到的 hello 构造总数)。"""
    undeclared, total = [], 0
    for path in iter_source_files():
        relative = path.relative_to(REPO_ROOT).as_posix()
        if relative in EXEMPT_FILES:
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (UnicodeDecodeError, OSError):
            continue
        for index, line in enumerate(lines):
            if not HELLO_CONSTRUCTION.search(line):
                continue
            total += 1
            if is_strict_annual_view_hello(relative, line):
                continue
            if any(relative == exempt_path and snippet in line for (exempt_path, snippet) in EXEMPT_LINES):
                continue
            window = "\n".join(lines[max(0, index - LINES_BEFORE): index + LINES_AFTER + 1])
            if not any(pattern.search(window) for pattern in DECLARATION_PATTERNS.values()):
                undeclared.append(f"{relative}:{index + 1}: {line.strip()[:160]}")
    return sorted(undeclared), total


def test_guard_patterns_recognise_every_declaration_style():
    """匹配规则自检：取自仓库真实写法（web client.ts、Kotlin buildJsonObject、Swift 字典、Python 脚本）。"""
    declared_samples = [
        """ws.send(JSON.stringify({ type: 'hello', access_token: t, stream_modes: ['v2'], connection_role: 'reader' }))""",
        """put("type", "hello"); put("claim", claim); put("connection_role", "control")""",
        """["type": "hello", "pairing_token": token, "last_seq": 0, "connection_role": "control"]""",
        """{"type": "hello", "mode": "bulk", "ticket": ticket, "node_id": node}""",
        """hello = {"type": "hello", "core_auth": {**body, "signature": sig}}""",
        """var h: [String: Any] = ["type": "hello", "access_token": tok]\nh["stream_modes"] = ["v2"]""",
    ]
    for sample in declared_samples:
        assert HELLO_CONSTRUCTION.search(sample), sample
        assert any(pattern.search(sample) for pattern in DECLARATION_PATTERNS.values()), sample
    undeclared_samples = [
        """ws.send(JSON.stringify({ type: 'hello', access_token: token, last_seq: -1 }))""",
        """{"type": "hello", "access_token": tok, "connection_role": "reader", "last_seq": 0}""",
        """{"type": "hello", "access_token": tok, "stream_modes": [], "last_seq": 0}""",
    ]
    for sample in undeclared_samples:
        assert HELLO_CONSTRUCTION.search(sample), sample
        assert not any(pattern.search(sample) for pattern in DECLARATION_PATTERNS.values()), sample
    assert not HELLO_CONSTRUCTION.search("""if hello.get("type") != "hello":""")
    assert not HELLO_CONSTRUCTION.search("""if (f.type === 'hello_ok') resolve(f)""")


def test_strict_annual_view_hello_is_recognised_only_for_target_file_and_shape():
    """年报只读 hello 只按目标文件 + 严格 {type, mode, token} 三字段放行，反例不能被误放行。"""
    strict = """socket.send(JSON.stringify({ type: 'hello', mode: 'annual_view', token: link.token }))"""
    assert HELLO_CONSTRUCTION.search(strict)
    assert is_strict_annual_view_hello("web/src/annual-report-viewer.ts", strict)
    # 同样字面量不在目标文件（或扩展到整 Web 目录）不放行
    assert not is_strict_annual_view_hello("web/src/client.ts", strict)
    assert not is_strict_annual_view_hello("web/src/annual-report-viewer.tsx", strict)

    invalid_in_target = [
        # 普通聊天 hello 仍不得借邻近年报代码被放行
        """socket.send(JSON.stringify({ type: 'hello', access_token: token, last_seq: -1 }))""",
        # 字段错误 / 缺失 token / 额外权限或任意字段都不算严格年报 hello
        """socket.send(JSON.stringify({ type: 'hello', mode: 'chat', token: link.token }))""",
        """socket.send(JSON.stringify({ type: 'hello', mode: 'annual_view' }))""",
        """socket.send(JSON.stringify({ type: 'hello', mode: 'annual_view', token: link.token, connection_role: 'control' }))""",
        """socket.send(JSON.stringify({ type: 'hello', mode: 'annual_view', token: link.token, access_token: 'x' }))""",
        """socket.send(JSON.stringify({ type: 'hello', mode: 'annual_view', token: link.token, last_seq: 0 }))""",
        """socket.send(JSON.stringify({ type: 'hello', mode: 'annual_view', token: link.token, token: link.token }))""",
    ]
    for sample in invalid_in_target:
        assert HELLO_CONSTRUCTION.search(sample), sample
        assert not is_strict_annual_view_hello("web/src/annual-report-viewer.ts", sample), sample
    # type 不是 hello 的错误帧同样不能算年报 hello（也不会被 hello 构造扫描命中）
    wrong_type = """socket.send(JSON.stringify({ type: 'req', mode: 'annual_view', token: link.token }))"""
    assert not HELLO_CONSTRUCTION.search(wrong_type)
    assert not is_strict_annual_view_hello("web/src/annual-report-viewer.ts", wrong_type)


def test_annual_view_exception_is_not_a_web_directory_exemption():
    """确认没有把整个 Web 目录或目标文件写进通用白名单。"""
    assert not any(path.startswith("web/") or path == "web" for path in EXEMPT_FILES)
    assert not any(exempt_path.startswith("web/") for exempt_path, _ in EXEMPT_LINES)
    target = REPO_ROOT / ANNUAL_VIEW_HELLO_FILE
    lines = target.read_text(encoding="utf-8").splitlines()
    matched = [line for line in lines if HELLO_CONSTRUCTION.search(line)]
    assert matched, "目标文件中未找到 hello 构造，严格识别测试需要同步更新"
    assert any(is_strict_annual_view_hello(ANNUAL_VIEW_HELLO_FILE, line) for line in matched)


def test_exempt_files_still_exist():
    """白名单只能写现存、且确实构造 hello 的文件：删了、改名了或不再构造 hello 都要同步删掉条目，免得白名单悄悄失效。"""
    missing = [path for path in EXEMPT_FILES if not (REPO_ROOT / path).is_file()]
    assert not missing, missing
    dead = [path for path in EXEMPT_FILES if not HELLO_CONSTRUCTION.search((REPO_ROOT / path).read_text(encoding="utf-8"))]
    assert not dead, dead
    mock_core = REPO_ROOT / "macos/scripts/mock_core.py"
    if mock_core.is_file():  # 注释里说它不必列入白名单的前提：它只回 hello_ok、不构造 hello
        assert not HELLO_CONSTRUCTION.search(mock_core.read_text(encoding="utf-8"))


def test_every_hello_declares_its_connection_role():
    undeclared, total = find_undeclared_hellos()
    assert total > 20, f"只扫到 {total} 处 hello 构造：扫描目录或匹配规则可能失效了"
    assert not undeclared, (
        "以下 hello 帧没有声明连接身份，Core 会以 client_too_old / 4426 拒绝；"
        "聊天读者加 stream_modes:[\"v2\"]，只调 RPC 的加 connection_role:\"control\"，确属例外的写进 EXEMPT_FILES 并注明理由：\n"
        + "\n".join(undeclared)
    )
