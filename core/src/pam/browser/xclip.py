# 云浏览器 X 剪贴板助手：在某个 Xvfb 显示上常驻一个 Tk 进程，持有 CLIPBOARD 选区，按行 JSON 读写 UTF-8 文本。
# x11vnc 0.9.16 只有 RFB 旧版剪贴板（ISO 8859-1），中文、生僻字过不去，所以用户接管时的复制粘贴由 Core 直接读写云端 X 剪贴板。
# 用法：c = XClipboard(":150"); await c.write("张三"); await c.read()；await c.close()。子进程：python -m pam.browser.xclip（stdin/stdout 行协议）
from __future__ import annotations

import asyncio
import json
import os
import sys

from ..guard import subproc

MAX_CHARS = 200_000  # 一次粘贴 / 复制的上限（验证码、地址、一段正文足够；更大的走文件上传）


def capable() -> bool:
    """本机 Python 带 tkinter 才能当剪贴板助手（uv 自带的 CPython 有）。"""
    try:
        import tkinter  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


class XClipboard:
    def __init__(self, display: str):
        self.display = display
        self.proc: subproc.Handle | None = None
        self.lock = asyncio.Lock()
        self.on_spawn = None  # 运行环境登记挂上：助手进程起来时报一声（用到才起，登记在窗口开好之后）

    async def _ensure(self) -> subproc.Handle:
        if self.proc is None or self.proc.returncode is not None:
            self.proc = await subproc.start([sys.executable, "-X", "utf8", "-m", "pam.browser.xclip"], env={**os.environ, "DISPLAY": self.display},
                                            stdin=subproc.PIPE, stdout=subproc.PIPE, stderr=subproc.DEVNULL)
            if self.on_spawn:
                try:
                    self.on_spawn(self.proc)
                except Exception:  # noqa: BLE001  登记不能挡剪贴板
                    pass
        return self.proc

    async def _call(self, msg: dict) -> dict:
        async with self.lock:
            p = await self._ensure()
            try:
                p.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
                await p.stdin.drain()
                line = await asyncio.wait_for(p.stdout.readline(), 5)
                if not line:
                    raise RuntimeError("剪贴板助手退出了")
                return json.loads(line)
            except BaseException:
                # 一问一答的管道出了任何错（含超时）：迟到的应答会被下一次请求读到，只能杀掉重来，下次 _ensure 重启
                self.proc = None
                if p.returncode is None:
                    await asyncio.shield(subproc.stop(p))
                raise

    async def write(self, text: str) -> None:
        r = await self._call({"op": "write", "text": text[:MAX_CHARS]})
        if not r.get("ok"):
            raise RuntimeError(r.get("error") or "写剪贴板失败")

    async def read(self) -> str:
        r = await self._call({"op": "read"})
        return (r.get("text") or "")[:MAX_CHARS]

    async def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc and proc.returncode is None:
            await subproc.stop(proc)


def _serve() -> None:
    import tkinter

    root = tkinter.Tk()
    root.withdraw()

    def reply(o: dict) -> None:
        sys.stdout.write(json.dumps(o, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    def on_line(_fd, _mask) -> None:
        line = sys.stdin.readline()
        if not line:
            root.destroy()
            return
        try:
            m = json.loads(line)
            if m.get("op") == "write":
                root.clipboard_clear()
                root.clipboard_append(str(m.get("text") or ""))
                root.update()  # 立即声明选区所有权，别的程序（Chromium）马上能取
                reply({"ok": True})
            else:
                try:
                    text = root.clipboard_get(type="UTF8_STRING")
                except tkinter.TclError:
                    try:
                        text = root.clipboard_get()
                    except tkinter.TclError:
                        text = ""  # 剪贴板是空的或不是文本
                reply({"ok": True, "text": text})
        except Exception as e:  # noqa: BLE001
            reply({"ok": False, "error": str(e)})

    root.tk.createfilehandler(sys.stdin, tkinter.READABLE, on_line)
    root.mainloop()


if __name__ == "__main__":
    _serve()
