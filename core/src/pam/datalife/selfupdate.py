# 自己装服务器的 Core 跟上新版（docs/design/self-update.md，N-D34-06）：
#   只对 install_core.sh 从安装包装的 Core 生效（代码根有 .pam-dist），发布方自己的服务器（dist/ 有 ota-manifest.json）不管。
#   每天查一次公开站点的 Core 安装包清单，build 比本机大就在主聊天说一次（每个版本一次）；设置 › 关于 出「更新 Core」，点了才更新：
#   照装的时候记下的参数（<数据目录>/install.json）跑 install_core.sh --update，换代码、补依赖、重启，数据不动。
#   各端 App 问 /v1/app/manifest 时本机没有清单，就转去公开站点取，包地址是公开站点的绝对地址，端上直接从那下（不带本机令牌）。
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from ..base import respath, design, locale as i18n
from ..guard import subproc
from ..conf.config import core_version
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.selfupdate")
REPO = respath.repo_root()  # install_core.sh 的 REPO_DIR：core/、diary/、.pam-dist
KV_AVAILABLE = "selfupdate.available"
KV_OFFERED = "selfupdate.offered"
KV_RUNNING = "selfupdate.running"
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
# 公开清单里的包路径：相对路径（按查到清单的站点补全）与 R2 上的绝对 https 直链（NEW-08）都走这个形状。
# 扩展名白名单含 ipa（iPhone 操控版）与 Linux 的 deb / AppImage。
FILE_RE = re.compile(r"/v1/app/(?:i/(?P<digest_prefix>[0-9a-f]{16})/)?[A-Za-z0-9._-]+\.(?:apk|zip|exe|ipa|deb|AppImage)")
# 平台名 / 渠道名：小写字母开头的连字符分段，单段 ≤16、整串 ≤32（原版语义）。名字来自**无需鉴权**的
# /v1/app/manifest，不卡长度就能拿任意长名字当缓存键刷缓存，所以长度上限写在正则里。
PART_RE = re.compile(r"(?=.{1,32}\Z)[a-z][a-z0-9]{0,15}(?:-[a-z0-9]{1,16})*")
CACHE_MAX = 64  # 同上：这些名字来自无需鉴权的接口，缓存必须有容量上限，超了丢最久没被用到的
_cache: dict[tuple[str, str], tuple[float, dict | None]] = {}
# 仅记录当前有在途并发 fetch 的键：[并发引用计数, 本波并发中已落盘的最高 build 条目]；最后一条协程退出时立刻删除，内存严格随在途协程数有界，且不受 LRU 淘汰影响
_inflight: dict[tuple[str, str], list] = {}


def pol(key: str, default):
    v = design.policy("update").get(key, default)
    return v if isinstance(v, type(default)) else default


def _valid_part(v: object) -> bool:
    """平台名 / 渠道名是否合法（长度与形状见 PART_RE）；非字符串一律不合法，免得校验处抛 TypeError。"""
    return isinstance(v, str) and PART_RE.fullmatch(v) is not None


def _remember(key: tuple[str, str], expires: float, got: dict | None) -> None:
    """写一条缓存并守住 CACHE_MAX：超了从最久没被用到的开始丢（命中的键会挪到末尾）。"""
    _cache.pop(key, None)
    _cache[key] = (expires, got)
    while len(_cache) > CACHE_MAX:
        _cache.pop(next(iter(_cache)), None)


def bases(app: "App | None" = None) -> list[str]:
    """公开站点的安装包入口，依次试：<数据目录>/familiar.env 的 PAM_DIST_URL（空格分隔，没写 = 默认 `<站点>/v1/app` 加备用线路；install_core.sh 读的是同一个变量），只收 https。"""
    from ..conf import familiar_env

    return [b.rstrip("/") for b in familiar_env.get("PAM_DIST_URL", app.cfg.data_dir if app else None).split() if b.startswith("https://")]


def install_info(app: "App") -> dict:
    try:
        v = json.loads((Path(app.cfg.data_dir) / "install.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return v if isinstance(v, dict) and isinstance(v.get("args"), list) else {}


def _running_marker(app: "App") -> tuple[float, int] | None:
    """KV_RUNNING 的「开始时刻:目标 build」：读不出来（没有、被手改坏）返回 None 并清掉，状态查询不会因坏值抛错。"""
    raw = app.db.kv_get(KV_RUNNING)
    if not raw:
        return None
    t0, _, target = raw.partition(":")
    try:
        return float(t0), int(target)
    except ValueError:
        app.db.kv_set(KV_RUNNING, None)
        return None


def why_off_code(app: "App") -> str:
    """不管更新的原因代码（空串 = 管）：disabled / no_channel / publisher / dev_build。"""
    if not pol("enabled", True):
        return "disabled"
    if not bases(app):
        return "no_channel"
    if (Path(app.cfg.data_dir) / "dist" / "ota-manifest.json").is_file():
        return "publisher"
    if not (REPO / ".pam-dist").is_file():
        return "dev_build"
    return ""


def why_off(app: "App") -> str:
    """不管更新的原因（空串 = 管）；why_off_code 是同一件事给端上判断用的代码。"""
    code = why_off_code(app)
    return i18n.t(f"update.off.{code}", i18n.effective(app)) if code else ""


# 设置 › 关于：这个安装有没有安装包更新服务（空串 = 有）。没有服务不能说成「检查失败」——端上要照代码说
# 「不提供自动更新」，只有真的连不上、或公开站点上没有这一渠道的包，才是检查失败（settings-structure §6.3）。
NO_SERVICE_TEXT = {
    "dev_build": "自编译版不提供自动更新",  # open 档 / 开发目录：core_update_channel 是 src 或空，本来就没有官方更新源
    "no_channel": "这个安装没有配置更新站点，不提供自动更新",
    "disabled": "自动更新已关闭",
}


def no_service_reason(app: "App") -> str:
    """没有更新服务的原因代码（空串 = 有服务）。发布方自己的服务器不算：它有清单，只是随发版走。"""
    code = why_off_code(app)
    return "" if code in ("", "publisher") else code


def no_service_text(code: str) -> str:
    return NO_SERVICE_TEXT.get(code, "这个版本不提供自动更新")


def core_update_identity() -> tuple[str, str]:
    """Installed package owns its update identity; packages without a profile (unprofiled/open) keep src."""
    try:
        info = json.loads((REPO / "core" / "BUILD_INFO.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "open", "src"
    except (OSError, ValueError):
        return "", ""
    if not isinstance(info, dict):
        return "", ""
    profile = info.get("profile_id", "open")
    channel = info.get("core_update_channel", "src" if profile == "open" else "")
    if not _valid_part(profile):
        return "", ""
    if not _valid_part(channel) or (profile != "open" and channel == "src"):
        return profile, ""
    return profile, channel


def core_update_off(lang: str = "zh") -> str:
    return "" if core_update_identity()[1] else i18n.t("update.channel_missing", lang)


def current() -> tuple[str, int]:
    v = str(core_version().get("version") or "")
    try:
        return v.split("+")[0], int(v.split("+", 1)[1]) if "+" in v else 0
    except ValueError:
        return v.split("+")[0], 0


async def _get(url: str, timeout: float) -> dict | None:
    import aiohttp

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout), trust_env=True) as s:
        async with s.get(url, headers={"Cache-Control": "no-cache"}) as r:
            if r.status != 200:
                return None
            v = await r.json(content_type=None)
    return v if isinstance(v, dict) else None


def _package_url(base: str, url: str, sha: str) -> str:
    """清单里的包地址 → 端上直接能下的绝对地址；不收返回空串。

    绝对 https 直链（R2 公网域名）原样用：端上直接从那边下，不再要求文件摆在本机 dist/、也不经本机回源（NEW-08）；
    相对路径照旧按查到清单的站点补全。两种都强验：/v1/app[/i/<sha256 前 16 位>]/<file>、扩展名合法，且地址里的
    前 16 位要与清单的 sha256 一致——内容寻址，这个地址不会把别的包发出去。"""
    try:
        parts = urlsplit(url if "://" in url else base)
        _ = parts.port
    except ValueError:
        return ""
    if "://" in url:
        if parts.scheme != "https" or not parts.netloc:
            return ""
        site, path = "", parts.path
    else:
        site, path = f"{parts.scheme}://{parts.netloc}", url
    m = FILE_RE.fullmatch(path)
    if not m or not sha.startswith(m.group("digest_prefix") or ""):
        return ""
    return url if not site else site + url


async def fetch(app: "App", platform: str, channel: str, *, fresh: bool = False) -> dict | None:
    """公开站点上 platform-channel 的包：{version, build, url（绝对地址）, sha256, size, notes, site}；没有或都连不上回 None。"""
    if not (_valid_part(platform) and _valid_part(channel)):
        return None
    key, t = (platform, channel), time.monotonic()
    hit = _cache.get(key)
    if hit and not fresh and t - hit[0] < pol("cache_s", 3600):
        _remember(key, hit[0], hit[1])  # 命中也算用过：淘汰时先丢最久没用到的
        return hit[1]
    slot = _inflight.get(key)
    if slot is None:
        slot = [0, None]
        _inflight[key] = slot
    slot[0] += 1
    try:
        got = None
        for base in bases(app):
            try:
                m = await _get(f"{base}/manifest?platform={platform}&channel={channel}", float(pol("timeout_s", 10)))
            except Exception as e:  # noqa: BLE001  一个站点不通换下一个
                log.info("public manifest %s: %s", base, e)
                continue
            if not m or not SHA_RE.fullmatch(str(m.get("sha256", ""))):
                continue
            package_url = _package_url(base, str(m.get("url", "")), str(m["sha256"]))
            if not package_url:
                continue
            try:
                build, size = int(m.get("build", 0)), int(m.get("size", 0))
            except (TypeError, ValueError, OverflowError):
                continue
            from ..entry.release_http import ota_mirror_url

            mirror = ota_mirror_url(m.get("mirror"), str(m.get("url", "")), str(m["sha256"]))
            got = {"version": str(m.get("version", "")), "build": build, "url": package_url,
                   "sha256": m["sha256"], "size": size, "notes": str(m.get("notes", "")), "site": base}
            if mirror:
                got["mirror"] = mirror
            break
        now = time.monotonic()
        ttl = pol("cache_s", 3600) if got else min(60, pol("cache_s", 3600))  # 没取到的只记一分钟：一次连不上不能让各端一小时都拿不到清单
        expires = now - pol("cache_s", 3600) + ttl
        best = slot[1]
        # 若本波并发在途期间已有另一协程先拿到更高/同版有效清单（即便期间该键又被 LRU 淘汰），绝不用迟到的旧 build 或 None 覆盖
        if best is not None and (got is None or int(best.get("build") or 0) >= int(got.get("build") or 0)):
            return best
        if got is not None and (best is None or int(got.get("build") or 0) > int(best.get("build") or 0)):
            slot[1] = got
        _remember(key, expires, got)
        return got
    finally:
        slot[0] -= 1
        if slot[0] <= 0 and _inflight.get(key) is slot:
            _inflight.pop(key, None)


async def check(app: "App", trigger: str = "schedule") -> dict:
    """每天一次：公开站点的 Core 比本机新就记下，并在主聊天说一次（每个 build 一次）。"""
    if off := why_off(app) or core_update_off(i18n.effective(app)):
        return {"skipped": off}
    e = await fetch(app, "core", core_update_identity()[1], fresh=True)
    _, build = current()
    if not e:  # 站点都连不上或没清单：不知道有没有新版，已经记下的「有新版本」留着（连不上不等于没有新版）
        return {"latest": True, "build": build}
    if e["build"] <= build:
        app.db.kv_set(KV_AVAILABLE, None)
        return {"latest": True, "build": build}
    app.db.kv_set(KV_AVAILABLE, json.dumps(e, ensure_ascii=False))
    if app.db.kv_get(KV_OFFERED) != str(e["build"]):
        app.db.kv_set(KV_OFFERED, str(e["build"]))
        _say(app, e)
    return {"available": e["version"], "build": e["build"]}


def _say(app: "App", e: dict) -> None:
    agent = getattr(app, "agent", None)
    if agent is None:
        return
    ver = e["version"].split("+")[0]
    lang = i18n.effective(app)
    title = i18n.t("update.title", lang, version=ver)
    action = i18n.t("update.install" if install_info(app) else "update.manual", lang)
    body = action
    notes = e.get("notes")
    if notes and not (lang == "en" and re.search(r"[\u4e00-\u9fff]", notes)):
        body += f"\n\n{notes}"
    sid = agent.app.session_store.main_session_id()
    mid = agent.app.session_store.add_message(sid, "assistant", f"{title}\n{body}", meta={"source": "system", "self_update": e["build"]})
    agent.app.session_store.emit_bot_message(sid, mid, title, body, source="system", notify_title=title, notify_text=action)


def manual_command(app: "App") -> str:
    arguments = ["env", f"PAM_REPO_DIR={REPO}", "bash", str(REPO / "core/scripts/install_core.sh"), "--data-dir", str(app.cfg.data_dir), "--update"]
    profile, channel = core_update_identity()
    if profile != "open":
        arguments[-1:-1] = ["--profile", profile, "--core-channel", channel]
    return shlex.join(arguments)


def _log(app: "App") -> Path:
    return Path(app.cfg.data_dir) / "logs" / "self-update.log"


def status(app: "App") -> dict:
    """设置 › 关于 的「服务端更新」一行。state：off / latest / available / updating / failed。"""
    ver, build = current()
    out = {"current": ver, "build": build, "state": "off", "can_apply": bool(install_info(app))}
    if off := why_off(app) or core_update_off(i18n.effective(app)):
        return {**out, "reason": off}
    try:
        avail = json.loads(app.db.kv_get(KV_AVAILABLE) or "null")
    except json.JSONDecodeError:
        avail = None
    if isinstance(avail, dict) and avail.get("build", 0) <= build:
        app.db.kv_set(KV_AVAILABLE, None)
        avail = None
    out["available"] = {k: avail[k] for k in ("version", "build", "notes")} if avail else None
    if (marker := _running_marker(app)) is not None:
        t0, target = marker
        if build >= target:
            app.db.kv_set(KV_RUNNING, None)
        elif fail := _failed(app):
            return {**out, "state": "failed", "reason": fail}
        elif time.time() - t0 > pol("stale_min", 30) * 60:
            return {**out, "state": "failed", "reason": i18n.t("update.stale", i18n.effective(app), minutes=pol("stale_min", 30))}
        else:
            return {**out, "state": "updating"}
    return {**out, "state": "available" if avail else "latest", **({} if out["can_apply"] else {"command": manual_command(app)})}


def _failed(app: "App") -> str:
    """这一次尝试的失败原因：日志每次尝试新开（_launch），所以这里读到的 STEP:fail 只属于这一次。"""
    try:
        tail = _log(app).read_text(errors="replace", encoding="utf-8")[-20000:]
    except OSError:
        return ""
    for line in reversed(tail.splitlines()):
        if line.startswith("STEP:fail:"):
            step, _, reason = line.removeprefix("STEP:fail:").partition(":")
            key = {"download": "download_failed", "start": "restart_failed"}.get(step, "install_failed")
            if re.search(r"磁盘(?:空间)?不足|磁盘空间不够|no space left on device", reason, re.I):
                key = "disk_full"
            return i18n.t(f"update.{key}", i18n.effective(app))
    return ""


def command(app: "App", site: str) -> tuple[list[str], dict]:
    """要跑的命令和环境：照装时的参数 + --update，安装包从查到新版的那个站点取。"""
    info = install_info(app)
    env = {k: str(v) for k, v in (info.get("env") or {}).items() if re.fullmatch(r"PAM_[A-Z_]+", str(k))}
    env.update(PAM_REPO_DIR=str(REPO), PAM_DIST_URL=site)
    profile, channel = core_update_identity()
    identity = ["--profile", profile, "--core-channel", channel] if profile != "open" else []
    return ["bash", str(REPO / "core/scripts/install_core.sh"), *[str(a) for a in info["args"]], *identity, "--update"], env


def _running(app: "App", value: str | None) -> None:
    app.db.kv_set(KV_RUNNING, value)


async def apply(app: "App") -> dict:
    """用户点了「更新 Core」：脱离本进程起 install_core.sh --update（它会重启本 Core，所以不能是本进程的子进程）。"""
    lang = i18n.effective(app)
    if off := why_off(app) or core_update_off(lang):
        raise ValueError(off)
    st = status(app)
    if st["state"] == "updating":
        return st
    avail = st.get("available")
    if not avail:
        raise ValueError("Familiar is up to date." if lang == "en" else "已经是最新版本")
    if not st["can_apply"]:
        raise ValueError(i18n.t("update.manual", lang))
    e = json.loads(app.db.kv_get(KV_AVAILABLE) or "{}")
    _running(app, f"{time.time():.0f}:{avail['build']}")  # 先占位再起：起的过程中又点一次，status 已经是 updating，不会起第二份
    try:
        return await _launch(app, st, avail, e)
    except BaseException:
        _running(app, None)  # 没起来：不留「更新中」
        raise


async def _launch(app: "App", st: dict, avail: dict, e: dict) -> dict:
    argv, env = command(app, e.get("site") or bases(app)[0])
    log_file = _log(app)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    if log_file.exists():  # 每次尝试一个日志：上一次的留成 .prev 备查，它的 STEP:fail 不会串到这一次
        log_file.replace(log_file.with_name("self-update.prev.log"))
    with log_file.open("w", encoding="utf-8") as f:
        f.write(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')} 更新到 {avail['version']}\n")
    full_env = {**os.environ, **env}
    full_env.pop("INVOCATION_ID", None)
    if os.environ.get("INVOCATION_ID") and shutil.which("systemd-run"):  # 跑在 systemd 单元里：重启单元会连带杀掉子进程，交给一个临时单元跑
        argv = ["systemd-run", "--user", "--collect", "--quiet", f"--unit=pam-self-update-{int(time.time())}",
                *[f"--setenv={k}={v}" for k, v in env.items()], "bash", "-c", 'exec "$@" >>"$0" 2>&1', str(log_file), *argv]
        rc, _, _, _ = await subproc.run(argv, 30, env=full_env, stderr=subproc.PIPE)  # 超时整组结束并抛 asyncio.TimeoutError
        if rc:
            raise subproc.CalledProcessError(rc, argv)
    else:
        with log_file.open("a", encoding="utf-8") as out:
            await subproc.start(argv, env=full_env, stdin=subproc.DEVNULL, stdout=out, stderr=subproc.STDOUT, cwd=REPO, detach=True, outlive=True)
    log.warning("self-update to %s started", avail["version"])
    return {**st, "state": "updating"}


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError

    async def get(p, conn):
        return await asyncio.to_thread(status, app)

    async def run(p, conn):
        try:
            return await apply(app)
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None
        except (OSError, subproc.SubprocessError, asyncio.TimeoutError) as e:
            log.exception("Could not start the Familiar update")
            raise RpcError("unavailable", i18n.t("update.launch_failed", i18n.effective(app))) from e

    async def recheck(p, conn):
        await check(app, trigger="manual")
        return await asyncio.to_thread(status, app)

    return [
        Route("update.core.status", get, owner="U12-data-lifecycle", kind="read"),
        Route("update.core.apply", run, owner="U12-data-lifecycle", kind="write"),
        Route("update.core.check", recheck, owner="U12-data-lifecycle", kind="write")]
