"""Core 自己那一份识别模型：用到时才下（docs/design/voice-input.md「模型分发」）。

模型清单（DEFAULT）常驻在握手 hello_ok.voice.asr_models 里下发，每个文件带下载地址（Core 已有这份模型时第一个是 Core 自己，后面是公开镜像）；
手机直接从公开镜像或 Core 取，不依赖 Core 的状态。
Core 自己的那份不再启动就下：只有两个触发点调 Stager.kick——有端发来 voice.dictation.start 而 Core 还没有模型（stream_asr.open）、
有待转的录音 / 视频而 Core 还没有模型（ingest/media_text）。从官方托管（先 hf-mirror.com，再 huggingface.co）下到 dist/asr/.part/，
断了按 Range 续传，大小和 sha256 都对上才放进 dist/asr/，清单 <id>.json 最后原子替换。
放进去的文件名带内容摘要（<id>-<role>-<sha8>.onnx）：换版本时新旧文件名不同，正在下旧版的手机不会拿到被原地覆盖的新文件。
下载状态变化时给已连接的端推事件 voice.model{state, have, size, error?}（开始、按间隔的进度、ready、失败）；
失败不打断 Core，原因类别放在 Stager.fail_reason（network / http / size / checksum / disk / error）。
PAM_ASR_AUTOSTAGE=0 连按需也不下；familiar.env 的 PAM_ASR_MIRRORS（逗号分隔的地址模板，含 {repo} 和 {file}）换托管。
模型：sherpa-onnx streaming-zipformer-multi-zh-hans int8（Apache-2.0，k2-fsa/sherpa-onnx），开源、不含用户数据。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..app import App
    from ..conf.config import Config
    from ..store.events import EventBus

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModelFile:
    role: str
    upstream: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ModelSpec:
    id: str
    version: str
    kind: str
    repo: str
    files: tuple[ModelFile, ...]


# 这一版的模型清单（换模型 = 改这里，随 Core 升级生效；文件 sha256 变了端上静默重下，不提示）
DEFAULT = ModelSpec(
    id="zh-multi-int8",
    version="sherpa-onnx-streaming-zipformer-multi-zh-hans-int8-2023-12-13",
    kind="transducer",
    repo="csukuangfj/sherpa-onnx-streaming-zipformer-multi-zh-hans-int8-2023-12-13",
    files=(
        ModelFile("encoder", "encoder-epoch-20-avg-1-chunk-16-left-128.int8.onnx", 70104213, "d6380c74c75aaf37a739061a9197440fc5ca3f73ee339e588268eff2e9d3bf84"),
        ModelFile("decoder", "decoder-epoch-20-avg-1-chunk-16-left-128.onnx", 5165084, "93f0df50c2834fe225bbabd664d59fc2488b15736fbc6acaabddec3188dea9b4"),
        ModelFile("joiner", "joiner-epoch-20-avg-1-chunk-16-left-128.int8.onnx", 1033417, "7fa442b8b35b1ab217dbceadb57a7da5388ee445c6c722eab576a57071e0dcea"),
        ModelFile("tokens", "tokens.txt", 18626, "6722bd1585f46f84456b29c3550a343a3cc375b971645773c02ed8e0b4e2405c"),
    ),
)
MIRRORS = ("https://hf-mirror.com/{repo}/resolve/main/{file}", "https://huggingface.co/{repo}/resolve/main/{file}")
TRIES = 3  # 每个文件每个地址
OWNER = "asr_model"  # 任务管理器里这条下载任务的归属名（Stager 问「还在不在跑」也按它数）
RETRY_AFTER_S = 3600  # 下失败后，再有端要用至少隔这么久才重试
CHUNK = 1 << 20


def asr_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "dist" / "asr"


def dist_name(spec: ModelSpec, f: ModelFile) -> str:
    return f"{spec.id}-{f.role}-{f.sha256[:8]}" + (".txt" if f.upstream.endswith(".txt") else ".onnx")


def own_file(model_id: str, name: str) -> bool:
    """是不是这个模型放进来的文件（带或不带摘要）：清旧文件时不误删 id 以它开头的别的模型（如 zh-multi 与 zh-multi-int8）。"""
    return re.fullmatch(re.escape(model_id) + r"-(encoder|decoder|joiner|model|tokens)(-[0-9a-f]{8})?\.(onnx|txt)", name) is not None


def staged(dist: Path, spec: ModelSpec = DEFAULT) -> bool:
    """dist 里已经是这一版：清单版本、每个角色的 sha256 / 大小都对，文件都在且大小对（不重算 sha256）。"""
    try:
        m = json.loads((dist / f"{spec.id}.json").read_text(encoding="utf-8"))
        files = {f["role"]: f for f in m["files"]}
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if m.get("version") != spec.version or set(files) != {f.role for f in spec.files}:
        return False
    for f in spec.files:
        got = files[f.role]
        if got.get("sha256") != f.sha256 or got.get("size") != f.size:
            return False
        p = dist / str(got.get("name", ""))
        if p.parent != dist or not p.is_file() or p.stat().st_size != f.size:
            return False
    return True


def mirrors(data_dir: Path | None = None) -> tuple[str, ...]:
    """下载地址模板：familiar.env 的 PAM_ASR_MIRRORS（逗号分隔）；没写用内置顺序。"""
    from ..conf import familiar_env

    env = familiar_env.get("PAM_ASR_MIRRORS", data_dir).strip()
    return tuple(x.strip() for x in env.split(",") if x.strip()) or MIRRORS


def own_urls(spec: ModelSpec, f: ModelFile) -> list[str]:
    """Core 自己托管这个文件时的相对地址（端上拼自己连的入口）。"""
    return [f"/v1/app/asr-models/{dist_name(spec, f)}"]


def manifest(data_dir: Path | None = None, spec: ModelSpec = DEFAULT, *, own: bool = False) -> dict:
    """hello_ok.voice.asr_models 的一项：文件名用带摘要的 dist_name；urls = Core 自己（own 为真才列）→ 公开镜像。"""
    tpls = mirrors(data_dir)
    files = []
    for f in spec.files:
        urls = (own_urls(spec, f) if own else []) + [t.format(repo=spec.repo, file=f.upstream) for t in tpls]
        files.append({"role": f.role, "name": dist_name(spec, f), "size": f.size, "sha256": f.sha256, "urls": urls})
    return {"id": spec.id, "version": spec.version, "kind": spec.kind, "size": sum(f.size for f in spec.files), "files": files}


def downloaded(data_dir: Path, spec: ModelSpec = DEFAULT) -> int:
    """已落盘字节数：放好的文件按整份算，没放好的算 .part 里已有的。"""
    dist = asr_dir(data_dir)
    n = 0
    for f in spec.files:
        name = dist_name(spec, f)
        try:
            dst = dist / name
            if dst.is_file() and dst.stat().st_size == f.size:
                n += f.size
                continue
            part = dist / ".part" / (name + ".part")
            n += min(part.stat().st_size, f.size) if part.is_file() else 0
        except OSError:
            pass
    return n


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


class Outcome(str):
    """ensure 的返回值：本身就是 present / done / failed，失败时 .reason 是原因类别（成功为空串）。"""

    reason: str = ""

    def __new__(cls, value: str, reason: str = ""):
        o = super().__new__(cls, value)
        o.reason = reason
        return o


# 失败原因类别（Stager.fail_reason / voice.server.model.error）：network 连不上或中途断（几个地址都试过）/ http 托管回了非 200 / 没有这个文件
# size 文件大小和清单对不上 / checksum sha256 没通过 / disk 本机写盘失败（盘满、没权限）/ error 没归类的
def _net_error(e: BaseException) -> bool:
    """连不上 / 超时 / 中途断算 network；其余 OSError（盘满、没权限）算 disk。"""
    import aiohttp

    return isinstance(e, (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError))


async def _fetch(session, url: str, part: Path, size: int, note: dict | None = None) -> bool:
    """下一段到 part（有内容就带 Range 续）；读满 size 返回 True。服务器不认 Range（回 200）就从头写。
    没读满时把原因类别记进 note["reason"]（http / size / network）。"""
    note = note if note is not None else {}
    have = part.stat().st_size if part.is_file() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    async with session.get(url, headers=headers) as r:
        if r.status == 416 and have:
            part.unlink(missing_ok=True)
            note["reason"] = "http"
            return False
        if r.status not in (200, 206):
            note["reason"] = "http"
            return False
        append = have > 0 and r.status == 206
        n = have if append else 0
        with part.open("ab" if append else "wb") as out:
            async for b in r.content.iter_chunked(CHUNK):
                if n + len(b) > size:  # 比清单说的还长：不是这个文件
                    part.unlink(missing_ok=True)
                    note["reason"] = "size"
                    return False
                await asyncio.to_thread(out.write, b)  # 每块 1 MiB：在慢盘 / 刚解开的 .app 上同步写会卡住事件循环（第一次启动正好在下 70 MB）
                n += len(b)
    if n != size:
        note["reason"] = "network"  # 对端提前关了连接
    return n == size


_lock = asyncio.Lock()


async def ensure(data_dir: Path, spec: ModelSpec = DEFAULT, urls: tuple[str, ...] | None = None, timeout_s: float = 1800) -> Outcome:
    """把 spec 放进 <data_dir>/dist/asr/。返回 present（已是这一版）/ done / failed（.reason 是原因类别）。"""
    import aiohttp

    dist = asr_dir(data_dir)
    async with _lock:
        if staged(dist, spec):
            return Outcome("present")
        tmp = dist / ".part"
        tmp.mkdir(parents=True, exist_ok=True)
        urls = urls or mirrors(data_dir)
        timeout = aiohttp.ClientTimeout(total=timeout_s, sock_read=60)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as s:
            for f in spec.files:
                name = dist_name(spec, f)
                dst = dist / name
                if dst.is_file() and dst.stat().st_size == f.size and await asyncio.to_thread(_sha256, dst) == f.sha256:
                    continue
                part = tmp / (name + ".part")
                ok = False
                note: dict = {}
                for tpl in urls:
                    url = tpl.format(repo=spec.repo, file=f.upstream)
                    for _ in range(TRIES):
                        try:
                            if await _fetch(s, url, part, f.size, note):
                                ok = True
                                break
                        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
                            note["reason"] = "network" if _net_error(e) else "disk"
                            log.info("识别模型 %s 从 %s 没下完（%s），接着试", f.upstream, url.split("/")[2], type(e).__name__)
                            if note["reason"] == "disk":
                                break  # 写盘出错：换地址没用
                    if ok or note.get("reason") == "disk":
                        break
                if not ok:
                    why = note.get("reason") or "network"
                    log.warning("识别模型 %s 下载失败（%s，试过 %s），识别暂时用不了", f.upstream, why, ", ".join(u.split("/")[2] for u in urls))
                    return Outcome("failed", why)
                if await asyncio.to_thread(_sha256, part) != f.sha256:
                    part.unlink(missing_ok=True)
                    log.warning("识别模型 %s 校验没通过（checksum），已删掉，隔一会儿重下", f.upstream)
                    return Outcome("failed", "checksum")
                os.replace(part, dst)
        files = [{"role": f.role, "name": dist_name(spec, f), "size": f.size, "sha256": f.sha256} for f in spec.files]
        m = {"id": spec.id, "version": spec.version, "kind": spec.kind, "files": files}
        out = dist / f"{spec.id}.json.tmp"
        out.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(out, dist / f"{spec.id}.json")  # 清单最后换：手机看到清单时文件都已就位
        keep = {x["name"] for x in files}
        for p in dist.glob(f"{spec.id}-*"):  # 换版本留下的旧文件（新旧文件名不同，手机拿到 404 会重取清单）
            if p.is_file() and p.name not in keep and own_file(spec.id, p.name):
                p.unlink(missing_ok=True)
        log.info("识别模型 %s 已放进 %s（%.1f MB）", spec.version, dist, sum(f.size for f in spec.files) / 1048576)
        return Outcome("done")


CONSENT_KV = "voice.model_consent"  # kv：用户同意过下载 Core 的识别模型


class Stager:
    """Core 自己那份模型用到时才下（kick 只有两个触发点，见文件头）；失败后隔 RETRY_AFTER_S 再试。
    state：idle（没在下；放好了或没开）/ downloading / failed；fail_reason：失败原因类别（见 _net_error 上面的注释），非失败时为空。"""

    def __init__(self, app: "App", cfg: "Config", bus: "EventBus", spec: ModelSpec = DEFAULT):
        self.app, self.cfg, self.bus = app, cfg, bus
        self.spec = spec
        self.failed_at = 0.0
        self.fail_reason = ""
        self._downloading = False  # _run 里的最后一次推送发生在任务结束之前，不能靠任务出账判断
        app._asr_stager = self  # stream_asr.status() 据此说明模型在下还是下失败了

    def _busy(self) -> bool:
        return self._downloading and self.app.job_manager.bg.count(OWNER) > 0  # 问任务管理器还在不在账上：任务没跑到 finally 就被取消时不卡死

    @property
    def state(self) -> str:
        if self._busy():
            return "downloading"
        return "failed" if self.failed_at else "idle"

    def model_state(self) -> dict:
        """voice.server.model / voice.model 事件的载荷：{state: missing|downloading|ready, have, size, error?}。"""
        data_dir = self.cfg.data_dir
        size = sum(f.size for f in self.spec.files)
        if staged(asr_dir(data_dir), self.spec):
            return {"state": "ready", "have": size, "size": size}
        out = {"state": "downloading" if self.state == "downloading" else "missing", "have": downloaded(data_dir, self.spec), "size": size}
        if out["state"] == "missing" and self.state == "failed":
            out["error"] = self.fail_reason or "error"
        if out["state"] == "missing" and self.needs_consent():
            out["ask"] = True  # 要先问用户：端上显示「下载约 N MB？」，同意后调 voice.model.download
        return out

    def enabled(self) -> bool:
        return os.environ.get("PAM_ASR_AUTOSTAGE", "1") != "0" and self.app.modules.enabled("voice_input")

    def needs_consent(self) -> bool:
        """新装（config.toml [permissions] voice_model_ask）：用户在端上点过「下载」之前，听写触发不自己下（D-PRO-11）；旧配置不问。"""
        return bool(getattr(self.cfg, "voice_model_ask", False)) and not self.app.db.kv_get(CONSENT_KV)

    def consent(self) -> dict:
        """voice.model.download：用户在端上同意下载。记下来（以后不再问）并开始下。"""
        self.app.db.kv_set(CONSENT_KV, "1")
        self.kick("用户同意下载", consent=True)
        return self.model_state()

    def kick(self, why: str, *, consent: bool = False) -> None:
        if not self.enabled() or self._busy():
            return
        if self.needs_consent() and not consent:
            return  # 还没问过用户：状态里带 ask=true，端上问了再调 voice.model.download
        if self.failed_at and time.time() - self.failed_at < RETRY_AFTER_S:
            return
        if staged(asr_dir(self.cfg.data_dir), self.spec):
            return
        self._downloading = True
        self.app.job_manager.spawn(self._run(why), name="asr.model_download", owner=OWNER)  # 后台档：用到时才触发的那一次下载；退出时由任务管理器取消
        self._emit()

    def _emit(self) -> None:
        from ..store.events import VOICE_MODEL

        try:
            self.bus.emit_ephemeral(VOICE_MODEL, self.model_state())
        except Exception:  # 推不出去不影响下载
            log.debug("voice.model 事件没推出去", exc_info=True)

    def _tick(self) -> None:
        """进度推送的一拍（asr.model_progress，随这次下载起停）。"""
        self._emit()

    async def _run(self, why: str) -> str:
        log.info("识别模型：%s，后台核对并放进 Core", why)
        from .stream_asr import conf

        stop_tick = asyncio.Event()
        tick = self.app.job_manager.loop("asr.model_progress", self._tick, stop=stop_tick,
                                         every_s=lambda: max(0.05, float(conf("model_event_interval_s", 2.0))), first_delay_s=lambda: max(0.05, float(conf("model_event_interval_s", 2.0))))  # 进度推送：随这次下载起停
        try:
            r = await ensure(self.cfg.data_dir, self.spec)
        except Exception as e:  # 建目录 / 落盘 / 校验读文件出错：只记日志，不打断 Core  # noqa: BLE001  既有异常边界，吞错数量由 ratchet_swallow 限制
            r = Outcome("failed", "disk" if isinstance(e, OSError) else "error")
            log.warning("识别模型没放成（%s: %s），隔一会儿重试", type(e).__name__, e)
        finally:
            stop_tick.set()
            tick.cancel()
            self._downloading = False
        self.failed_at = time.time() if r == "failed" else 0.0
        self.fail_reason = (getattr(r, "reason", "") or "error") if r == "failed" else ""
        self._emit()  # 下好（ready）或失败（missing + error）
        return r
