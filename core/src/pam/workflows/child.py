# 工作流脚本的子进程入口：Core 用 `python -I child.py` 起它（只用标准库，不 import pam），工作目录是工作区。
# 协议：stdin / stdout 各一行一个 JSON。Core 先发 {"type":"start","script","args"}；脚本里 print 的内容改到 stderr（进运行日志），stdout 只走协议。
#   子进程 -> Core：agent {id,prompt,label,phase,schema,model} / phase {title} / log {text} / done {result} / error {error}
#   Core -> 子进程：result {id, ok, value | error}
# 脚本的顶层语句被包进一个 async 函数执行：顶层可以直接 await，最后 return 的值就是运行结果。
import ast
import asyncio
import json
import os
import sys
import threading
import traceback

_out = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
sys.stdout = sys.stderr  # 脚本里的 print 不能混进协议
_lock = threading.Lock()
_pending = {}
_loop = None
_seq = 0
_phase = None


def _send(msg):
    with _lock:
        _out.write(json.dumps(msg, ensure_ascii=False, default=str) + "\n")
        _out.flush()


class WorkflowError(Exception):
    pass


def _reader():
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        fut = _pending.pop(msg.get("id"), None)
        if fut is not None:
            _loop.call_soon_threadsafe(_settle, fut, msg)
    os._exit(3)  # Core 关了管道（停止 / Core 退出）：直接退


def _settle(fut, msg):
    if fut.done():
        return
    if msg.get("ok"):
        fut.set_result(msg.get("value"))
    else:
        fut.set_exception(WorkflowError(msg.get("error") or "agent 失败"))


async def agent(prompt, opts=None, *, label=None, phase=None, schema=None, model=None):
    """派一个子 agent（Core 侧是 subagents 的工作流步骤）。给了 schema 返回 dict，否则返回它交回的文字。"""
    global _seq
    o = dict(opts or {})
    _seq += 1
    rid = "a%d" % _seq
    fut = _loop.create_future()
    _pending[rid] = fut
    _send({"type": "agent", "id": rid, "prompt": str(prompt), "label": label or o.get("label") or "",
           "phase": phase or o.get("phase") or _phase, "schema": schema if schema is not None else o.get("schema"),
           "model": model or o.get("model")})
    return await fut


async def parallel(items):
    """并发跑一组：每项是无参函数（返回协程）或协程。全部结束后才返回；有一项失败就抛它的错（其余的结果已进缓存，续跑不重做）。"""
    coros = [x() if callable(x) else x for x in items]
    res = await asyncio.gather(*coros, return_exceptions=True)
    for r in res:
        if isinstance(r, BaseException):
            raise r
    return list(res)


async def pipeline(items, *steps):
    """每一项依次过所有步骤；某一项上一步完成就进下一步，不等别的项。step(value) 可以是普通函数或 async 函数。"""
    async def one(x):
        for s in steps:
            x = s(x)
            if asyncio.iscoroutine(x):
                x = await x
        return x

    return await parallel([one(x) for x in items])


def phase(title):
    global _phase
    _phase = str(title)
    _send({"type": "phase", "title": _phase})


def log(text):
    _send({"type": "log", "text": str(text)})


def _wrap(src):
    """顶层语句（meta 之外）包成 async def __wf_main__()，顶层的 await / return 就合法了。"""
    tree = ast.parse(src, "<workflow>")
    keep, body = [], []
    for n in tree.body:
        is_meta = isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "meta"
        (keep if is_meta or isinstance(n, (ast.Import, ast.ImportFrom)) else body).append(n)
    fn = ast.AsyncFunctionDef(name="__wf_main__", args=ast.arguments(posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[]),
                              body=body or [ast.Pass()], decorator_list=[], returns=None, type_comment=None)
    if "type_params" in ast.AsyncFunctionDef._fields:
        fn.type_params = []
    mod = ast.Module(body=keep + [fn], type_ignores=[])
    ast.fix_missing_locations(mod)
    return compile(mod, "<workflow>", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)


async def _main(start):
    global _loop
    _loop = asyncio.get_running_loop()
    threading.Thread(target=_reader, daemon=True).start()
    g = {"__name__": "__workflow__", "agent": agent, "parallel": parallel, "pipeline": pipeline, "phase": phase, "log": log,
         "args": dict(start.get("args") or {}), "WorkflowError": WorkflowError, "asyncio": asyncio}
    exec(_wrap(start["script"]), g)
    return await g["__wf_main__"]()


def run():
    first = sys.stdin.readline()
    start = json.loads(first)
    try:
        result = asyncio.run(_main(start))
    except BaseException as e:  # noqa: BLE001
        tb = traceback.format_exc(limit=4)
        sys.stderr.write(tb)
        _send({"type": "error", "error": "%s: %s" % (type(e).__name__, e)})
        _out.flush()
        os._exit(1)
    try:
        json.dumps(result)
    except (TypeError, ValueError):
        result = str(result)
    _send({"type": "done", "result": result})
    _out.flush()
    os._exit(0)


if __name__ == "__main__":
    run()
