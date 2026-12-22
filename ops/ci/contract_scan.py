#!/usr/bin/env python3
"""干什么：端上调用点与 Core 契约表（proto/methods.json、events.json）的结构化对账；只读。
端上调用点对账只有这一套（原先另有一份写死函数名的逐行正则 contract_clients.py，看不见包装函数，已删）。用 ast-grep 的语法树匹配，逐端语言各一套规则，不靠行文本猜：
  M1 调了表里没有的方法      调用点 = 语法树里「第一个实参是字符串字面量」的调用；被当成「接口调用函数」的名字不是写死的，
                              而是从表里学出来的：只要某个函数名带着表里确有的方法名被调用过，它此后的每个点分名字面量实参都要在表里。
  M2 调了 audience != client  端只许调 audience == client 的方法（带行号并按端归类）。
  M3 传了表里没有的参数键      第二个实参是对象 / 字典字面量时（TS 对象、Kotlin jsonOf("k" to v)、Swift ["k": v]），其顶层键 ⊆ methods.json 的 params；
                              params 静态看不全的方法（baseline.params_unseen）跳过。
  M4 期望了表里没有的返回键    web 端 request<{ a: X }>("m") 的泛型对象类型顶层键 ⊆ methods.json 的 returns（returns 看不全的方法跳过）。
  E1 认了表里没有的事件名      事件名组 = 数组 / 调用实参 / switch·when 分支里，只要组里有至少一个 events.json 确有的事件名，
                              组里其余点分名字面量也必须是表里的事件或方法；加上 `.event == "x"` 这种比较。
  R1 读了已退役的返回字段    baseline.retired_returns：{方法: [字段]}（Core 删了某返回键时登记）。不再靠「调用点后 30 行里出现过这个字段名」猜：按绑定认——
                              调用结果绑给哪个变量（TS `const v = await call` / `.then((v) => …)` / useQuery 的结果；Kotlin `val v = call` / `runCatching { call }.onSuccess { v -> … }`；
                              Swift `let v = try await call`），只数「对这个变量的读取」（`v.f` / `v?.f` / `v.data?.f` / `v["f"]` / Kotlin `v.str("f")` `v.objs("f")` 等 / Swift `v["f"]`）；
                              调用表达式上直接接的读取（`(await call).f`）同算；TS 里 request<T> / useQuery<T> 的 T 是接口时，接口里还声明着已删字段也算；
                              request<{ f: X }> 的内联类型同。变量的作用域 = 绑定之后到同名变量下一次绑定（或文件尾）；经函数参数、字段、集合传出去的结果追不到（见 ops/ci/README.md）。
  V1 状态词不一致            ops/ci/contract_vocab.json 登记的「Core 常量 ↔ web 联合类型」对：两边的词表必须相等（端上多出的词写在 extra_client 里并说明）。
                              Core 侧读 Python 源码里的字符串元组常量（ast），web 侧读 TS 联合类型里的字符串字面量节点（ast-grep）。
  F1 卡片 / 返回的字段不一致   ops/ci/contract_fields.json 登记的「Core 产出字段 ↔ CONTRACT.md 对应段落 ↔ web 接口类型」：Core 函数里写出的字符串键（字典字面量键、x["k"]= 赋值）都要出现在文档段落里；
                              web 接口声明的顶层属性都得是 Core 真会给的键（端上自己假设的字段会被点名）。词表对（上面 V1）也可以带 "values": true 读 Core 字典的值（如 TASK_STATE 的统一状态词）。
  C1 错误码没写进契约        Core 里 RpcError("code") 的字面量错误码都得在 CONTRACT.md 里以 `code` 出现（客户端按 code 判断，没写的码端上只能猜）。
怎么跑：python3 ops/ci/contract_scan.py                 对账并和棘轮基线比（有新增违规退出 1）
        python3 ops/ci/contract_scan.py --list           列出全部违规（含基线内已知的）
        python3 ops/ci/contract_scan.py --merge REF[,REF…]  假装把这些分支合进来再对账：只取它们相对各自 merge-base 的契约改动（删方法 / 删返回键 / 删事件 /
                                新参数…）套到当前表上；被删的返回键自动当作 retired_returns。用来在合并前查「Core 这一支会不会弄坏端」
        python3 ops/ci/contract_scan.py --write-baseline 把当前违规写成基线（只许减：新增的不会自动进）
要用 ast-grep（core 的 dev 依赖 ast-grep-cli，uv run 的环境里就有）；找不到退出 2，不当作通过。
基线：ops/ci/contract_scan_baseline.json {"known": {违规键: 说明}, "retired_returns": {...}}。违规键 = 类别|端|文件|名字（不含行号，改行号不动基线）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "ops" / "ci" / "contract_scan_baseline.json"
NAME = re.compile(r"^[a-z_][a-z0-9_]*(?:\.[a-z0-9_]+)+$")

# 端 → [(目录, ast-grep 语言, glob)]
CLIENTS: dict[str, list[tuple[str, str, str]]] = {
    "web": [("web/src", "ts", "**/*.ts"), ("web/src", "tsx", "**/*.tsx")],
    "windows": [("windows/src", "ts", "**/*.ts")],
    "android": [("android/app/src/main", "kotlin", "**/*.kt")],
    "macos": [("macos/Sources", "swift", "**/*.swift")],
    "ios": [("ios", "swift", "**/*.swift")],
}
SKIP = ("/test/", "/Tests/", "/build/", "node_modules", "/.build/", ".test.", "/scripts/")


# ───────────────────────── ast-grep 规则（逐语言）─────────────────────────
def _y(rid: str, lang: str, body: str) -> str:
    return f"id: {rid}\nlanguage: {lang}\nrule:\n" + "\n".join("  " + ln for ln in body.strip("\n").splitlines()) + "\n"


def _pat(rid: str, lang: str, pattern: str, constraints: str = "") -> str:
    text = f"id: {rid}\nlanguage: {lang}\nrule:\n  pattern: {json.dumps(pattern)}\n"
    if constraints:
        text += "constraints:\n" + "\n".join("  " + ln for ln in constraints.strip("\n").splitlines()) + "\n"
    return text


def rules_for(lang: str) -> list[str]:
    """每条规则一份 YAML 文档（用 --- 连成一个文件）。命中的元变量：F 函数、N 第一实参、P 第二实参、G 组（调用 / 数组 / 分支的范围）、K 键、S 比较右值。"""
    r: list[str] = []
    if lang in ("ts", "tsx"):
        for tag, head in (("call", "$F($N, $$$A)"), ("callg", "$F<$$$T>($N, $$$A)"), ("call1", "$F($N)"), ("call1g", "$F<$$$T>($N)")):
            r.append(_pat(tag, lang, head, "N:\n  kind: string"))
        for tag, head in (("call2", "$F($N, $P, $$$A)"), ("call2g", "$F<$$$T>($N, $P, $$$A)"), ("call2b", "$F($N, $P)"), ("call2bg", "$F<$$$T>($N, $P)")):
            r.append(_pat(tag, lang, head, "N:\n  kind: string\nP:\n  kind: object"))
        # 对象字面量作调用实参时的顶层键
        for kind in ("pair", "shorthand_property_identifier"):
            key = "has:\n  field: key\n  pattern: $K\n" if kind == "pair" else "pattern: $K\n"
            r.append(_y(f"key_{kind}", lang, f"kind: {kind}\n{key}inside:\n  kind: object\n  pattern: $P\n  inside:\n    kind: arguments"))
        # request<{ a: X }>(...) 的泛型对象类型顶层键
        r.append(_y("rettype", lang, "kind: property_signature\nhas:\n  field: name\n  pattern: $K\ninside:\n  kind: object_type\n  inside:\n    kind: type_arguments\n    inside:\n      kind: call_expression\n      pattern: $G"))
        # 事件组：调用实参 / 数组 / switch 分支里的字符串
        r.append(_y("grp_arg", lang, "kind: string\npattern: $S\ninside:\n  kind: arguments\n  inside:\n    kind: call_expression\n    pattern: $G"))
        r.append(_y("grp_array", lang, "kind: string\npattern: $S\ninside:\n  kind: array\n  pattern: $G"))
        r.append(_y("grp_case", lang, "kind: string\npattern: $S\ninside:\n  kind: switch_case\n  inside:\n    kind: switch_body\n    inside:\n      kind: switch_statement\n      pattern: $G"))
        for i, op in enumerate(("===", "!==", "==", "!=")):
            r.append(_pat(f"cmp{i}", lang, f"$X.event {op} $S", "S:\n  kind: string"))
            r.append(_pat(f"cmpr{i}", lang, f"$S {op} $X.event", "S:\n  kind: string"))
        # R1：调用结果绑给哪个变量、对这个变量读了哪个字段
        r.append(_pat("bind_c", lang, "const $V = $E", "V:\n  kind: identifier"))
        r.append(_pat("bind_l", lang, "let $V = $E", "V:\n  kind: identifier"))
        for i, head in enumerate(("$C.then(($V) => $B)", "$C.then(async ($V) => $B)", "$C.then($V => $B)")):
            r.append(_pat(f"then{i}", lang, head, "V:\n  kind: identifier" if i == 2 else ""))  # 带括号的形参在语法树里是 required_parameter，不是 identifier：不加类型约束，下面按文本是不是标识符筛
        r.append(_pat("rd_prop", lang, "$O.$K"))
        r.append(_pat("rd_opt", lang, "$O?.$K"))
        r.append(_pat("rd_sub", lang, "$O[$K]", "K:\n  kind: string"))
        r.append(_y("iface_prop", lang, "kind: property_signature\nhas:\n  field: name\n  pattern: $K\ninside:\n  stopBy: end\n  kind: interface_declaration\n  has:\n    field: name\n    pattern: $I"))
    elif lang == "kotlin":
        r.append(_pat("call", lang, "$F($N, $$$A)"))
        r.append(_pat("call1", lang, "$F($N)"))
        r.append(_pat("call2", lang, "$F($N, $P, $$$A)"))
        r.append(_pat("call2b", lang, "$F($N, $P)"))
        r.append(_y("key_to", lang, "kind: infix_expression\npattern: $K to $V\ninside:\n  kind: value_argument\n  inside:\n    kind: value_arguments\n    inside:\n      kind: call_suffix\n      inside:\n        kind: call_expression\n        pattern: $P"))
        r.append(_y("key_put", lang, "pattern: $O.put($K, $$$A)\ninside:\n  pattern: $P\n  stopBy: end\n  kind: call_expression\n  has:\n    kind: call_suffix\n    has:\n      kind: annotated_lambda"))
        r.append(_y("grp_arg", lang, "kind: string_literal\npattern: $S\ninside:\n  kind: value_argument\n  inside:\n    kind: value_arguments\n    inside:\n      kind: call_suffix\n      inside:\n        kind: call_expression\n        pattern: $G"))
        r.append(_y("grp_case", lang, "kind: string_literal\npattern: $S\ninside:\n  kind: when_condition\n  inside:\n    kind: when_entry\n    inside:\n      kind: when_expression\n      pattern: $G"))
        r.append(_pat("cmp0", lang, "$X.event == $S"))
        r.append(_pat("cmp1", lang, "$X.event != $S"))
        r.append(_pat("bind_v", lang, "val $V = $E"))
        r.append(_pat("bind_w", lang, "var $V = $E"))
        r.append(_pat("lam0", lang, "runCatching { $$$A }.onSuccess { $V -> $$$B }"))
        r.append(_pat("lam1", lang, "runCatching { $$$A }.onSuccess { $$$B }"))
        r.append(_pat("rd_call", lang, "$O.$M($K, $$$A)"))
        r.append(_pat("rd_call1", lang, "$O.$M($K)"))
        r.append(_pat("rd_sub", lang, "$O[$K]"))
    elif lang == "swift":
        r.append(_pat("call", lang, "$F($N, $$$A)"))
        r.append(_pat("call1", lang, "$F($N)"))
        r.append(_pat("call2", lang, "$F($N, $P, $$$A)"))
        r.append(_pat("call2b", lang, "$F($N, $P)"))
        r.append(_y("key_dict", lang, "kind: line_string_literal\npattern: $K\nprecedes:\n  regex: \"^:$\"\n  stopBy: neighbor\ninside:\n  kind: dictionary_literal\n  pattern: $P"))
        r.append(_y("grp_arg", lang, "kind: line_string_literal\npattern: $S\ninside:\n  kind: value_argument\n  inside:\n    kind: value_arguments\n    inside:\n      kind: call_suffix\n      inside:\n        kind: call_expression\n        pattern: $G"))
        r.append(_y("grp_array", lang, "kind: line_string_literal\npattern: $S\ninside:\n  kind: array_literal\n  pattern: $G"))
        r.append(_y("grp_case", lang, "kind: line_string_literal\npattern: $S\ninside:\n  kind: pattern\n  inside:\n    kind: switch_pattern\n    inside:\n      kind: switch_entry\n      inside:\n        kind: switch_statement\n        pattern: $G"))
        r.append(_pat("cmp0", lang, "$X.event == $S"))
        r.append(_pat("cmp1", lang, "$X.event != $S"))
        r.append(_pat("bind_l", lang, "let $V = $E"))
        r.append(_pat("bind_v", lang, "var $V = $E"))
        r.append(_pat("rd_sub", lang, "$O[$K]"))
    return r


def find_ast_grep() -> str:
    exe = shutil.which("ast-grep") or shutil.which("ast-grep", path=str(Path(sys.executable).parent))
    if not exe:
        sys.stderr.write("缺少 ast-grep：在 core/ 下 uv sync 后用 uv run python ../ops/ci/contract_scan.py 跑\n")
        sys.exit(2)
    return exe


def run_rules(exe: str, root: Path, sub: str, lang: str, glob: str) -> list[dict]:
    docs = rules_for(lang)
    with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False, encoding="utf-8") as f:
        f.write("---\n".join(docs))
        path = f.name
    try:
        base = root / sub
        if not base.exists():
            return []
        out: list[dict] = []
        p = subprocess.run([exe, "scan", "-r", path, "--globs", glob, "--json=stream", str(base)], capture_output=True, text=True, cwd=root, encoding="utf-8", errors="replace")
        if p.returncode not in (0, 1) and not p.stdout:
            raise RuntimeError(f"ast-grep 失败：{p.stderr[:400]}")
        for line in p.stdout.splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
        return out
    finally:
        os.unlink(path)


# ───────────────────────── 命中 → 事实 ─────────────────────────
def _txt(h: dict, name: str) -> str | None:
    m = h.get("metaVariables", {}).get("single", {}).get(name)
    return m["text"] if m else None


def _rng(h: dict, name: str | None = None):
    r = h["range"] if name is None else h["metaVariables"]["single"][name]["range"]
    return (r["byteOffset"]["start"], r["byteOffset"]["end"])


def _lit(text: str | None) -> str | None:
    """字符串字面量节点文本 → 内容；带插值 / 不是字面量 → None。"""
    if not text or len(text) < 2:
        return None
    if text[0] in "'\"`" and text[-1] == text[0] and "$" not in text and "\\(" not in text and "${" not in text:
        return text[1:-1]
    return None


def _tail(callee: str) -> str:
    return re.split(r"[.!?]+", callee.strip())[-1]


def _rel(root: Path, f: str) -> str:
    p = Path(f)
    return str(p.relative_to(root)) if p.is_absolute() else f


class Facts:
    def __init__(self):
        self.calls: list[dict] = []  # {client,file,line,callee,name,p2,range,generic}
        self.keys: dict[tuple, set[str]] = defaultdict(set)  # (file, P范围) → 顶层键
        self.rets: dict[tuple, set[str]] = defaultdict(set)  # (file, 调用范围) → 返回类型键
        self.groups: dict[tuple, list[tuple[str, int]]] = defaultdict(list)  # (file, 组范围) → [(字面量, 行)]
        self.cmps: list[tuple[str, str, int]] = []  # (client:file, 字面量, 行)
        self.binds: dict[str, list[dict]] = defaultdict(list)  # file → 绑定：{v 变量名, expr 右值范围 | call 调用所在范围, scope 作用域范围（None = 到下一次同名绑定 / 文件尾）}
        self.rds: dict[str, list[dict]] = defaultdict(list)  # file → 读取：{o 被读对象的范围, root 被读对象最左的标识符, field, line, at}
        self.ifaces: dict[str, set[str]] = defaultdict(set)  # TS 接口名 → 声明的属性名（web 全部文件合一，名字相同的并集）
        self.root: Path | None = None
        self.client_of: dict[str, str] = {}


def collect(root: Path, exe: str, clients: list[str] | None = None) -> Facts:
    F = Facts()
    F.root = root
    for client, specs in CLIENTS.items():
        if clients and client not in clients:
            continue
        for sub, lang, glob in specs:
            for h in run_rules(exe, root, sub, lang, glob):
                f = _rel(root, h["file"])
                if any(s in "/" + f for s in SKIP):
                    continue
                F.client_of[f] = client
                rid = h["ruleId"]
                line = h["range"]["start"]["line"] + 1
                if rid.startswith("call"):
                    name = _lit(_txt(h, "N"))
                    if name is None:
                        continue
                    targ = "".join(t["text"] for t in h.get("metaVariables", {}).get("multi", {}).get("T", [])) if rid.endswith("g") else ""
                    p2 = _rng(h, "P") if rid.startswith("call2") else None
                    F.calls.append({"file": f, "line": line, "callee": _tail(_txt(h, "F") or ""), "name": name, "p2": p2, "call": _rng(h), "client": client, "targ": targ})
                elif rid.startswith("key_"):
                    k = _lit(_txt(h, "K")) if rid in ("key_to", "key_put", "key_dict") else (_txt(h, "K") or "").strip("'\"")
                    if rid == "key_put":
                        k = _lit(_txt(h, "K"))
                    if k:
                        F.keys[(f, _rng(h, "P"))].add(k)
                elif rid == "rettype":
                    F.rets[(f, _rng(h, "G"))].add((_txt(h, "K") or "").strip("'\""))
                elif rid.startswith("grp_"):
                    s = _lit(_txt(h, "S"))
                    if s and NAME.match(s):
                        F.groups[(f, _rng(h, "G"))].append((s, line))
                elif rid.startswith("cmp"):
                    s = _lit(_txt(h, "S"))
                    if s and NAME.match(s):
                        F.cmps.append((f, s, line))
                elif rid.startswith("bind_"):
                    v = _txt(h, "V")
                    if v:
                        F.binds[f].append({"v": v, "expr": _rng(h, "E"), "call": None, "scope": None})
                elif rid.startswith("then"):
                    v = _txt(h, "V")
                    if v and v.isidentifier():
                        F.binds[f].append({"v": v, "expr": _rng(h, "C"), "call": None, "scope": _rng(h, "B")})
                elif rid in ("lam0", "lam1"):
                    m = h["range"]["byteOffset"]
                    text = h.get("text", "")
                    cut = text.find("}.onSuccess")
                    if cut > 0:  # 调用在 runCatching { … } 里，结果交给 onSuccess 的参数
                        F.binds[f].append({"v": _txt(h, "V") or "it", "expr": (m["start"], m["start"] + len(text[:cut].encode("utf-8"))), "call": None, "scope": (m["start"], m["end"])})
                elif rid.startswith("rd_"):
                    k = _txt(h, "K") or ""
                    k = _lit(k) if rid in ("rd_call", "rd_call1", "rd_sub") and not k.isidentifier() else k.strip("'\"")
                    o = _txt(h, "O") or ""
                    head = re.match(r"[A-Za-z_]\w*", o.lstrip("(").strip())
                    if k:
                        F.rds[f].append({"o": _rng(h, "O"), "root": head.group(0) if head else "", "field": k, "line": line, "at": h["range"]["byteOffset"]["start"]})
                elif rid == "iface_prop":
                    F.ifaces[_txt(h, "I") or ""].add((_txt(h, "K") or "").strip("'\""))
    # Kotlin 的 jsonOf(...) / put 的键用 P 的范围对不上调用的第二实参时，P 就是那个调用节点本身，范围相同
    return F


# ───────────────────────── 对账 ─────────────────────────
def load_proto(ref: str | None) -> tuple[dict, set[str], dict]:
    def read(name: str) -> dict:
        if ref:
            return json.loads(subprocess.check_output(["git", "show", f"{ref}:proto/{name}"], cwd=ROOT, text=True, encoding="utf-8", errors="replace"))
        return json.loads((ROOT / "proto" / name).read_text(encoding="utf-8"))

    methods = {m["name"]: m for m in read("methods.json")["methods"]}
    events = {e["name"] for e in read("events.json")["events"]}
    if ref:
        try:
            base = json.loads(subprocess.check_output(["git", "show", f"{ref}:proto/contract_baseline.json"], cwd=ROOT, text=True, encoding="utf-8", errors="replace"))
        except subprocess.CalledProcessError:
            base = {}
    else:
        base = json.loads((ROOT / "proto" / "contract_baseline.json").read_text(encoding="utf-8")) if (ROOT / "proto" / "contract_baseline.json").exists() else {}
    return methods, events, base


def _git_json(ref: str, name: str) -> dict:
    try:
        return json.loads(subprocess.check_output(["git", "show", f"{ref}:proto/{name}"], cwd=ROOT, text=True, stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace"))
    except subprocess.CalledProcessError:
        return {}


def simulate_merge(methods: dict, events: set[str], refs: list[str]) -> tuple[dict, set[str], dict]:
    """把各分支「相对 merge-base 的契约改动」套到当前表上：(新方法表, 新事件集, {方法: [被删返回键]})。"""
    methods = {k: dict(v) for k, v in methods.items()}
    events = set(events)
    retired: dict[str, set[str]] = defaultdict(set)
    for ref in refs:
        mb = subprocess.check_output(["git", "merge-base", "HEAD", ref], cwd=ROOT, text=True, encoding="utf-8", errors="replace").strip()
        old = {m["name"]: m for m in _git_json(mb, "methods.json").get("methods", [])}
        new = {m["name"]: m for m in _git_json(ref, "methods.json").get("methods", [])}
        for n in old:
            if n not in new:
                methods.pop(n, None)
        for n, m in new.items():
            if n not in old:
                methods.setdefault(n, dict(m))
                continue
            if n not in methods:
                continue
            for key in ("params", "returns"):
                o, w = old[n].get(key), m.get(key)
                if o is None or w is None or methods[n].get(key) is None:
                    continue
                gone, came = set(o) - set(w), set(w) - set(o)
                methods[n][key] = sorted((set(methods[n][key]) - gone) | came)
                if key == "returns" and gone:
                    retired[n] |= gone
        oe = {e["name"] for e in _git_json(mb, "events.json").get("events", [])}
        ne = {e["name"] for e in _git_json(ref, "events.json").get("events", [])}
        events = (events - (oe - ne)) | (ne - oe)
    return methods, events, {k: sorted(v) for k, v in retired.items()}


VOCAB = ROOT / "ops" / "ci" / "contract_vocab.json"


def core_const(root: Path, spec: str) -> set[str]:
    """'core/src/pam/x.py:NAME' → 该模块级常量（字符串元组 / 列表 / 集合 / 字典键）里的字符串。"""
    import ast

    path, name = spec.split(":")
    tree = ast.parse((root / path).read_text(encoding="utf-8"))
    for n in tree.body:
        tgt = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, ast.AnnAssign) else []
        if any(isinstance(t, ast.Name) and t.id == name for t in tgt):
            v = n.value
            elts = v.keys if isinstance(v, ast.Dict) else getattr(v, "elts", [])
            out = {e.value for e in elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
            if out:
                return out
    raise KeyError(f"{spec}：找不到字符串常量")


def ts_union(exe: str, root: Path, spec: dict) -> set[str]:
    """web 侧：type 别名 {"alias": X} 或 接口里的属性 {"in": 接口名, "prop": 属性名} 的联合类型字符串字面量。"""
    if "alias" in spec:
        scope = f"kind: type_alias_declaration\nhas:\n  field: name\n  regex: '^{spec['alias']}$'\n"
    else:
        scope = (f"kind: property_signature\nhas:\n  field: name\n  regex: '^{spec['prop']}$'\n"
                 f"inside:\n  stopBy: end\n  any:\n    - kind: interface_declaration\n    - kind: type_alias_declaration\n  has:\n    field: name\n    regex: '^{spec['in']}$'\n")
    rule = "id: v\nlanguage: ts\nrule:\n  kind: string\n  inside:\n    stopBy: end\n" + "".join("    " + ln + "\n" for ln in scope.splitlines())
    with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False, encoding="utf-8") as f:
        f.write(rule)
        path = f.name
    try:
        p = subprocess.run([exe, "scan", "-r", path, "--json=stream", str(root / spec["file"])], capture_output=True, text=True, cwd=root, encoding="utf-8", errors="replace")
        vals = {_lit(json.loads(ln)["text"]) for ln in p.stdout.splitlines() if ln.strip()}
    finally:
        os.unlink(path)
    vals.discard(None)
    if not vals:
        raise KeyError(f"{spec}：找不到字符串联合类型")
    return vals


def core_dict_values(root: Path, spec: str) -> set[str]:
    """'path:NAME' → 模块级字典的字符串值（词表对的 "values": true：TASK_STATE 这类「内部阶段 → 统一状态词」的映射读值）。"""
    import ast

    path, name = spec.split(":")
    for n in ast.parse((root / path).read_text(encoding="utf-8")).body:
        tgt = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, ast.AnnAssign) else []
        if any(isinstance(t, ast.Name) and t.id == name for t in tgt) and isinstance(n.value, ast.Dict):
            return {v.value for v in n.value.values if isinstance(v, ast.Constant) and isinstance(v.value, str)}
    raise KeyError(f"{spec}：找不到字典常量")


def core_keys(root: Path, spec: str) -> set[str]:
    """'path:函数名[,函数名]'（Class.method 写 method 即可，按名字找全部同名函数）→ 函数体里写出的字符串键：字典字面量的键、x["k"] = … 赋值、dict(k=…) 的关键字。"""
    import ast

    path, names = spec.split(":")
    want = set(names.split(","))
    tree = ast.parse((root / path).read_text(encoding="utf-8"))
    out: set[str] = set()
    found: set[str] = set()
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name in want:
            found.add(fn.name)
            for n in ast.walk(fn):
                if isinstance(n, ast.Dict):
                    out |= {k.value for k in n.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
                elif isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store) and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str):
                    out.add(n.slice.value)
                elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "dict":
                    out |= {k.arg for k in n.keywords if k.arg}
    if want - found:
        raise KeyError(f"{spec}：找不到函数 {sorted(want - found)}")
    return out


def ts_props(root: Path, file: str, iface: str) -> set[str]:
    """web 接口 / 类型字面量 `interface X { … }` 的顶层属性名（只看一层花括号深度）。"""
    txt = (root / file).read_text(encoding="utf-8")
    m = re.search(r"(?:interface\s+%s\b[^{=]*|type\s+%s\s*=\s*)\{" % (re.escape(iface), re.escape(iface)), txt)
    if not m:
        raise KeyError(f"{file}：找不到 {iface}")
    depth, i, start = 1, m.end(), m.end()
    body = []
    while i < len(txt) and depth:
        c = txt[i]
        depth += (c in "{[(") - (c in "}])")
        if depth == 1 and c not in "{[(":
            body.append(c)
        elif depth == 1:
            body.append(c)
        i += 1
    flat = "".join(body)
    # 去掉注释再按「名字?:」取
    flat = re.sub(r"/\*.*?\*/|//[^\n]*", "", flat, flags=re.S)
    return set(re.findall(r"(?:^|[;,\n{\s])(?:readonly\s+)?([A-Za-z_][A-Za-z0-9_]*)\??\s*:", flat))


def doc_text(root: Path, ranges: list) -> str:
    """CONTRACT.md 里登记的几段（[开头正则, 结尾正则]）拼起来；ranges 为 "all" 取全文。"""
    txt = (root / "proto" / "CONTRACT.md").read_text(encoding="utf-8")
    if ranges == "all":
        return txt
    out = []
    for a, b in ranges:
        m = re.search(a, txt)
        if not m:
            raise KeyError(f"CONTRACT.md 找不到段落开头 {a!r}")
        e = re.search(b, txt[m.end():]) if b else None
        out.append(txt[m.start(): m.end() + e.start()] if e else txt[m.start():])
    return "\n".join(out)


FIELDS = ROOT / "ops" / "ci" / "contract_fields.json"


def check_fields(root: Path) -> list[dict]:
    out: list[dict] = []
    fp = root / "ops" / "ci" / "contract_fields.json"
    if not fp.exists():
        return out
    spec = json.loads(fp.read_text(encoding="utf-8"))

    def bad(cat, file, name, msg):
        out.append({"cat": cat, "client": "core" if cat != "F2" else "web", "file": file, "line": 0, "name": name, "msg": msg, "key": f"{cat}|{file}|{name}"})

    for e in spec.get("fields", []):
        try:
            keys = set().union(*[core_keys(root, c) for c in e["core"]]) - set(e.get("core_skip", []))
            doc = doc_text(root, e["doc"])
        except (KeyError, FileNotFoundError, SyntaxError) as ex:
            bad("F1", e["core"][0].split(":")[0], e["name"], f"字段对读不出来：{ex}")
            continue
        miss = sorted(k for k in keys if not re.search(r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(k), doc))
        if miss:
            bad("F1", e["core"][0].split(":")[0], e["name"], f"Core 会给、契约文档段落里没写的字段：{miss}")
        w = e.get("web")
        if w:
            try:
                props = ts_props(root, w["file"], w["interface"])
            except (KeyError, FileNotFoundError) as ex:
                bad("F2", w["file"], e["name"], f"字段对读不出来：{ex}")
                continue
            extra = set(w.get("extra", []))
            ghost = sorted(props - keys - extra)
            if ghost:
                bad("F2", w["file"], e["name"], f"web 接口 {w['interface']} 声明了 Core 不会给的字段：{ghost}（旧 Core 才有的写进 extra 并说明）")
    if spec.get("error_codes", True):
        core = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in (root / "core/src/pam").rglob("*.py"))
        doc = (root / "proto" / "CONTRACT.md").read_text(encoding="utf-8")
        skip = set(spec.get("error_codes_skip", []))
        for c in sorted(set(re.findall(r"RpcError\(\s*['\"]([a-z][a-z_0-9]*)['\"]", core)) - skip):
            if f"`{c}`" not in doc:
                bad("C1", "proto/CONTRACT.md", c, f"Core 会回错误码 {c}，契约文档里没写（端上只能猜它的意思）")
    return out


def check_vocab(exe: str, root: Path) -> list[dict]:
    out: list[dict] = []
    if not VOCAB.exists():
        return out
    for e in json.loads(VOCAB.read_text(encoding="utf-8"))["pairs"]:
        try:
            core = core_dict_values(root, e["core"]) if e.get("values") else core_const(root, e["core"])
            web = ts_union(exe, root, e["web"])
        except (KeyError, FileNotFoundError, SyntaxError) as ex:
            out.append({"cat": "V1", "client": "web", "file": e["web"]["file"], "line": 0, "name": e["name"], "msg": f"词表对读不出来：{ex}", "key": f"V1|web|{e['web']['file']}|{e['name']}"})
            continue
        extra = set(e.get("extra_client", []))
        only_web, only_core = sorted(web - core - extra), sorted(core - web - set(e.get("extra_core", [])))
        if only_web or only_core:
            out.append({"cat": "V1", "client": "web", "file": e["web"]["file"], "line": 0, "name": e["name"],
                        "msg": f"状态词表不一致：只在端上 {only_web}；只在 Core（{e['core']}）{only_core}", "key": f"V1|web|{e['web']['file']}|{e['name']}"})
    return out


def analyze(F: Facts, methods: dict, events: set[str], cbase: dict, sbase: dict) -> list[dict]:
    out: list[dict] = []
    ignored = set(cbase.get("client_events_ignored", []))
    params_unseen = set(cbase.get("params_unseen", []))
    returns_unseen = set(cbase.get("returns_unseen", []))

    def add(cat: str, f: str, name: str, line: int, msg: str):
        out.append({"cat": cat, "client": F.client_of.get(f, "?"), "file": f, "line": line, "name": name, "msg": msg, "key": f"{cat}|{F.client_of.get(f, '?')}|{f}|{name}"})

    # 学出「接口调用函数」名：带着表里确有的方法名被调用过的函数，按语言族分
    fam = lambda f: "ts" if f.endswith((".ts", ".tsx")) else ("kt" if f.endswith(".kt") else "swift")
    callers: dict[str, set[str]] = defaultdict(set)
    tally: dict[tuple, list[int]] = defaultdict(lambda: [0, 0])
    for c in F.calls:
        if c["name"] in methods or NAME.match(c["name"]):
            tally[(fam(c["file"]), c["callee"])][0 if c["name"] in methods else 1] += 1
    for (fm, callee), (hit, miss) in tally.items():  # 至少三分之二的点分名实参是表里的方法，才算「接口调用函数」（setOf / build 之类杂项函数挡在外面）
        if hit and hit >= 2 * miss:
            callers[fm].add(callee)
    seen_calls: dict[tuple, dict] = {}
    for c in F.calls:
        k = (c["file"], c["call"])
        if k not in seen_calls or (c["p2"] and not seen_calls[k]["p2"]):
            c = {**c, "targ": c["targ"] or (seen_calls[k]["targ"] if k in seen_calls else "")}
            seen_calls[k] = c
        elif c["targ"] and not seen_calls[k]["targ"]:
            seen_calls[k] = {**seen_calls[k], "targ": c["targ"]}
    method_calls = []
    for c in seen_calls.values():
        n = c["name"]
        if c["callee"] not in callers[fam(c["file"])] or not NAME.match(n) and n not in methods:
            continue
        if n in methods:
            method_calls.append(c)
            if methods[n]["audience"] != "client":
                add("M2", c["file"], n, c["line"], f"端上调用了 audience={methods[n]['audience']} 的方法")
        elif n in events:
            continue
        elif NAME.match(n):
            add("M1", c["file"], n, c["line"], "调用的方法不在 proto/methods.json（Core 已删 / 改名 / 还没加）")
    # M3 / M4
    for c in method_calls:
        e = methods[c["name"]]
        if c["p2"] and e["params"] is not None and c["name"] not in params_unseen:
            ks = F.keys.get((c["file"], c["p2"]), set())
            extra = sorted(ks - set(e["params"]))
            if extra:
                add("M3", c["file"], f"{c['name']}:{','.join(extra)}", c["line"], f"传了 Core 不读的参数键 {extra}（表里 params={e['params']}）")
        rk = F.rets.get((c["file"], c["call"]))
        if rk and e["returns"] is not None and c["name"] not in returns_unseen:
            extra = sorted(rk - set(e["returns"]))
            if extra:
                add("M4", c["file"], f"{c['name']}:{','.join(extra)}", c["line"], f"期望的返回键 {extra} Core 不返回（表里 returns={e['returns']}）")
    # R1：已退役的返回字段（按绑定认：结果绑给哪个变量就看对这个变量的读取，见文件头）
    retired = sbase.get("retired_returns", {})
    if retired:
        src_cache: dict[str, bytes] = {}

        def src(f: str) -> bytes:
            if f not in src_cache:
                try:
                    src_cache[f] = (F.root / f).read_bytes()
                except OSError:
                    src_cache[f] = b""
            return src_cache[f]

        wrap_ok = {"", "try", "try?", "try!", "await", "try await", "try? await", "try! await"}

        def binds_of(c: dict) -> list[dict]:
            """这次调用的结果绑给了哪些变量：右值就是这次调用（只允许 await / try 在前、! ? 在后）；或调用在 runCatching { } / .then 的前半里。"""
            got = []
            cs_, ce_ = c["call"]
            for b in F.binds.get(c["file"], ()):
                es, ee = b["expr"]
                if not (es <= cs_ and ce_ <= ee):
                    continue
                if b["scope"] is None:  # 声明：右值 = 调用本身加 await / try 外壳
                    pre = " ".join(src(c["file"])[es:cs_].decode("utf-8", "replace").split())
                    suf = src(c["file"])[ce_:ee].decode("utf-8", "replace").strip()
                    if pre not in wrap_ok or suf not in ("", "!", "?"):
                        continue
                got.append(b)
            return got

        def scope_of(c: dict, b: dict) -> tuple[int, int]:
            if b["scope"] is not None:
                return b["scope"]
            start = b["expr"][1]
            nxt = [x["expr"][0] for x in F.binds[c["file"]] if x["v"] == b["v"] and x["scope"] is None and x["expr"][0] > start]
            return start, min(nxt) if nxt else 1 << 60

        for c in method_calls:
            flds = set(retired.get(c["name"], []))
            if not flds:
                continue
            hit: set[tuple[int, str]] = set()
            for b in binds_of(c):
                lo, hi = scope_of(c, b)
                for r in F.rds.get(c["file"], ()):
                    if r["root"] == b["v"] and r["field"] in flds and lo <= r["at"] < hi:
                        hit.add((r["line"], r["field"]))
            for r in F.rds.get(c["file"], ()):  # 调用表达式上直接接的读取：(await call).f
                if r["field"] in flds and r["o"][0] <= c["call"][0] and c["call"][1] <= r["o"][1] and r["o"] != c["call"]:
                    hit.add((r["line"], r["field"]))
            for fld in sorted(flds & F.rets.get((c["file"], c["call"]), set())):  # request<{ f: X }>：内联类型声明了已删字段
                hit.add((c["line"], fld))
            tn = c.get("targ") or ""
            if tn.isidentifier():  # request<T> / useQuery<T>：T 接口里还声明着已删字段
                for fld in sorted(flds & F.ifaces.get(tn, set())):
                    hit.add((c["line"], fld))
            for ln, fld in sorted(hit):
                add("R1", c["file"], f"{c['name']}:{fld}", ln, f"端上还在读 / 声明 {c['name']}（{c['line']} 行调用）的返回字段 {fld}：Core 已删")
    # E1：事件组 + 比较
    known = set(methods) | events
    called_lits = {(c["file"], c["line"], c["name"]) for c in method_calls}
    for (f, _g), items in F.groups.items():
        if not any(s in events for s, _ in items):
            continue
        for s, line in items:
            if s not in known and s not in ignored and (f, line, s) not in called_lits:
                add("E1", f, s, line, "事件名不在 proto/events.json")
    for f, s, line in F.cmps:
        if s not in events and s not in methods and s not in ignored:
            add("E1", f, s, line, "`.event` 比较的事件名不在 proto/events.json")
    uniq = {(o["key"], o["line"]): o for o in out}
    return sorted(uniq.values(), key=lambda o: (o["cat"], o["file"], o["line"]))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", help="扫另一份工作树（它自己的 proto 表和端代码）；基线仍用本仓库的")
    ap.add_argument("--proto-ref")
    ap.add_argument("--merge", help="逗号分隔的分支：模拟合并它们的契约改动再对账")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--write-baseline", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--client", action="append")
    a = ap.parse_args()
    exe = find_ast_grep()
    global ROOT
    if a.root:
        ROOT = Path(a.root).resolve()
    methods, events, cbase = load_proto(a.proto_ref)
    sbase = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {"known": {}, "retired_returns": {}}
    if a.merge:
        methods, events, retired = simulate_merge(methods, events, [r for r in a.merge.split(",") if r])
        sbase = {**sbase, "retired_returns": {**sbase.get("retired_returns", {}), **retired}}
        sbase["known"] = {}  # 模拟合并时不看基线：要看的就是这次会新冒出来的全部
    F = collect(ROOT, exe, a.client)
    found = analyze(F, methods, events, cbase, sbase) + (check_vocab(exe, ROOT) + check_fields(ROOT) if not a.merge and not a.proto_ref else [])
    known = sbase.get("known", {})
    if a.write_baseline:
        keep = {k: v for k, v in known.items() if k in {o["key"] for o in found}}
        sbase["known"] = keep
        BASELINE.write_text(json.dumps(sbase, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"基线：保留 {len(keep)} 条（只删已消失的，不加新的）")
        return 0
    new = [o for o in found if o["key"] not in known]
    if a.json:
        json.dump({"found": found, "new": [o["key"] for o in new]}, sys.stdout, ensure_ascii=False, indent=1)
        print()
        return 1 if new else 0
    show = found if a.list else new
    for o in show:
        mark = "" if o["key"] not in known else "（基线内）"
        print(f"{o['cat']} {o['file']}:{o['line']} {o['name']} — {o['msg']}{mark}")
    stale = sorted(set(known) - {o["key"] for o in found})
    if stale:
        print(f"基线里有 {len(stale)} 条已不再出现，可以删（--write-baseline）：{stale[:5]}…", file=sys.stderr)
    print(f"契约扫描：调用点 {len(F.calls)}，违规 {len(found)}，新增 {len(new)}（基线 {len(known)}）", file=sys.stderr)
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
