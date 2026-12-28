# 外置灵感站点的目录：只拉 index.json，包和媒体按需下载、校验 sha256 后缓存，离线用缓存（docs/design/inspiration-external.md §4）。
# 用法：Inspiration 用 RemoteCatalog(app.cfg, verify_run, seed=..., from_env=...)，接口同 Catalog：[inspiration] source = "remote"，或 auto 且源码目录里没有内置目录（安装包）时。
# 第一次启动：缓存没有就用安装包自带的目录（seed，pam/data/inspiration-seed，一份同格式的小站点：index + 图标 + 小包），同时马上在后台同步站点；
# 同步失败每 retry_s 秒再试，成功后换成站点上的目录。包和媒体按 sha256 寻址：下不到时依次试这条目录所在地址、现在配置的站点、安装包自带的。
# 依赖：标准库 urllib/tarfile；缓存目录 <data_dir>/inspiration-cache/{index.json,packages/<sha>/<id>/,files/<sha><后缀>}。
from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import re
import tarfile
import tempfile
import threading
import time
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urljoin, urlsplit

from ..base import respath
from ..jobs import bg
from ..model.runtime_health import is_local_url
from .inspiration_catalog import _SAFE_ID, MARKET_CATEGORIES, PUBLISH_STATES, Catalog, _relative
from ..base import oscompat

log = logging.getLogger("pam.inspiration")
SEED_DIR = respath.pkg_file("data", "inspiration-seed")  # 安装包自带的目录（同站点格式）
INDEX_MAX = 32 * 1024 * 1024
PACKAGE_MAX = 200 * 1024 * 1024
FILE_MAX = 200 * 1024 * 1024
UNPACKED_MAX = 1024 * 1024 * 1024
_SHA = re.compile(r"[0-9a-f]{64}")
_SUFFIX = re.compile(r"\.[a-z0-9]{1,8}")
_NET_ERRORS = (OSError, ValueError, http.client.HTTPException)  # 网络、地址、格式出的错都当「这次没拿到」


class _SameOriginAuth(urllib.request.HTTPRedirectHandler):
    """站点令牌只跟着同一个站点走：被重定向到别的主机（或降到 http）时去掉 Authorization。urllib 默认会把请求头原样带到跳转后的地址。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            a, b = urlsplit(req.full_url), urlsplit(newurl)
            if (a.scheme, a.netloc) != (b.scheme, b.netloc):
                new.headers.pop("Authorization", None)
                new.unredirected_hdrs.pop("Authorization", None)
        return new


_OPENER = urllib.request.build_opener(_SameOriginAuth)


def _opener_for(url: str):
    """本机 / 局域网请求不走系统代理；公网照旧走默认代理和同源鉴权重定向。"""
    if is_local_url(url):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}), _SameOriginAuth)
    return _OPENER


def _ok_row(row: Any) -> bool:
    """index 条目的结构检查（完整校验在内容仓库发布时和包下载后各做一次）。"""
    if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not _SAFE_ID.fullmatch(row["id"]):
        return False
    doc, pkg, files = row.get("document"), row.get("package"), row.get("files")
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or not isinstance(doc.get("entry"), dict):
        return False
    entry = doc["entry"]
    texts = all(isinstance(entry.get(k), str) and entry[k].strip() for k in ("id", "version", "name", "summary", "icon", "skill_ref"))
    if not texts or entry["id"] != row["id"] or entry.get("publish_state") not in PUBLISH_STATES \
            or entry.get("market_category") not in MARKET_CATEGORIES \
            or not isinstance(entry.get("tags"), list) or not all(isinstance(t, str) for t in entry["tags"]):
        return False
    if not isinstance(doc.get("prerequisites"), list) or not all(isinstance(p, dict) for p in doc["prerequisites"]):
        return False
    for key in ("fixture", "media"):
        if doc.get(key) is not None and not isinstance(doc[key], dict):
            return False
    fixture = doc.get("fixture") or {}
    if not isinstance(fixture.get("files", []), list) or not all(isinstance(f, dict) and isinstance(f.get("path"), str)
                                                                 for f in fixture.get("files", [])):
        return False
    if not isinstance(pkg, dict) or not isinstance(pkg.get("url"), str) or not _SHA.fullmatch(str(pkg.get("sha256"))):
        return False
    if not isinstance(files, dict) or not all(_relative(k) and isinstance(v, dict) and isinstance(v.get("url"), str)
                                              and _SHA.fullmatch(str(v.get("sha256"))) for k, v in files.items()):
        return False
    return row.get("texts") is None or (isinstance(row["texts"], dict) and all(isinstance(v, str) for v in row["texts"].values()))


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class RemoteCatalog(Catalog):
    def __init__(self, cfg, verify_run=None, seed: Path | None = None, from_env: bool = False):
        """seed：安装包自带的目录（含 index.json 的站点目录），缓存里没有时先用它；from_env：config.toml 没写 index_url 时读 familiar.env 的 PAM_INSPIRATION_URL
        （空 = 不联网同步），否则读 <data_dir>/inspiration-site/index.json（外置站点落在本机的老用法）。"""
        self.cache = cfg.data_dir / "inspiration-cache"
        super().__init__(self.cache / "packages", verify_run)
        self.data_dir = Path(cfg.data_dir)
        self._configured = str(cfg.inspiration_index_url or "")
        self._from_env = from_env
        self.seed_index = Path(seed) / "index.json" if seed and (Path(seed) / "index.json").is_file() else None
        self.token_file = Path(cfg.inspiration_token_file).expanduser() if cfg.inspiration_token_file else None
        self.refresh_s, self.timeout_s = float(cfg.inspiration_refresh_s), float(cfg.inspiration_timeout_s)
        self.retry_s = float(getattr(cfg, "inspiration_retry_s", 30))
        self._rows: dict[str, dict] = {}
        self._version = ""
        self._checked = 0.0  # 上次尝试拉取的 monotonic 时间；失败也记，隔 retry_s 再试（成功后隔 refresh_s），免得每个请求都重试
        self._failed = False
        self._loaded = False
        self._refreshing = False
        self._lock = threading.RLock()

    @property
    def index_url(self) -> str:
        """现在要同步的站点 index 地址（每次现取：改了 familiar.env 不用重启）；空 = 不联网同步。"""
        raw = self._configured.strip()
        if not raw and self._from_env:
            from ..conf import config_table, familiar_env

            raw = familiar_env.get("PAM_INSPIRATION_URL", self.data_dir).strip()
            if raw and (why := config_table.validate_value("PAM_INSPIRATION_URL", raw)):
                log.warning("PAM_INSPIRATION_URL 不能用（%s），不联网同步灵感库", why)
                raw = ""
        elif not raw:
            raw = (self.data_dir / "inspiration-site/index.json").as_uri()
        return raw if not raw or urlsplit(raw).scheme else Path(raw).expanduser().resolve().as_uri()

    @property
    def seed_url(self) -> str:
        return self.seed_index.as_uri() if self.seed_index else ""

    def warm(self) -> None:
        """启动时调：先把缓存或自带目录载进来（本地文件，几十毫秒），再在后台马上同步一次，不等网络。"""
        if self.seed_index:
            self._load()
        else:  # 没有自带目录：第一次载入要同步等站点，放线程里不挡启动
            bg.start_thread(self._load, kind="inspiration", name="inspiration.sync")

    # ---------- 网络 ----------
    def _url(self, relative: str, index_url: str | None = None) -> str:
        """index 里的相对地址 → 绝对地址；只允许落在 index 所在目录下（同源同前缀）。"""
        index_url = index_url or self.index_url
        base = urlsplit(index_url)
        target = urlsplit(urljoin(index_url, relative))
        prefix = base.path.rsplit("/", 1)[0] + "/"
        if (target.scheme, target.netloc) != (base.scheme, base.netloc) or not target.path.startswith(prefix) \
                or ".." in PurePosixPath(target.path).parts or target.query or target.fragment:
            raise ValueError("package_invalid: 站点地址越界")
        return target.geturl()

    def _fetch(self, url: str, limit: int) -> bytes:
        req = urllib.request.Request(url)
        if self.token_file and urlsplit(url).scheme == "https":
            token = self.token_file.read_text(encoding="utf-8").strip()
            if token:
                req.add_header("Authorization", f"Bearer {token}")
        with _opener_for(url).open(req, timeout=self.timeout_s) as resp:
            data = resp.read(limit + 1)
        if len(data) > limit:
            raise ValueError("package_invalid: 文件超过上限")
        return data

    # ---------- index ----------
    @staticmethod
    def _parse(raw: bytes, base: str = "") -> tuple[dict[str, dict], str]:
        index = json.loads(raw)
        if not isinstance(index, dict) or index.get("schema_version") != 1 or index.get("variant") != "full" \
                or not isinstance(index.get("packages"), list) or not isinstance(index.get("catalog_version"), str):
            raise ValueError("index.json 不是 schema_version 1 的完整版")
        rows: dict[str, dict] = {}
        for row in index["packages"]:
            if _ok_row(row) and row["id"] not in rows:
                row["_base"] = base  # 这条目录是从哪个 index 地址来的：包和媒体的相对地址先按它解析
                rows[row["id"]] = row
            else:
                log.warning("灵感 index 丢弃无效或重复条目：%s", row.get("id") if isinstance(row, dict) else type(row).__name__)
        return rows, index["catalog_version"]

    @staticmethod
    def _stamp(raw: bytes) -> str:
        try:
            return str(json.loads(raw).get("generated_at") or "")
        except (ValueError, AttributeError):
            return ""

    def _start_rows(self) -> None:
        """持锁调用：第一次载入。上次同步下来的缓存和安装包自带的目录取生成时间新的（升级后自带的可能比旧缓存新）；都没有就是空。"""
        best: tuple[str, dict, str] | None = None
        cached = self.cache / "index.json"
        for path, base in ((cached, self.index_url), (self.seed_index, self.seed_url)):
            if path is None or not path.is_file():
                continue
            try:
                raw = path.read_bytes()
                rows, version = self._parse(raw, base)
            except (OSError, ValueError) as exc:
                log.warning("灵感 index %s不可用：%s", "缓存" if path == cached else "自带目录", exc)
                continue
            if rows and (best is None or self._stamp(raw) > best[0]):
                best = (self._stamp(raw), rows, version)
        if best:
            self._rows, self._version = best[1], best[2]

    def _load(self) -> dict[str, dict]:
        """第一次载入缓存或自带目录；有自带目录时马上在后台同步（调用方不等网络），没有就同步拉一次（老用法）。之后过期了在后台拉，这次先用手上的。"""
        if self._loaded:
            if time.monotonic() - self._checked >= (self.retry_s if self._failed else self.refresh_s):
                self._kick_refresh()
            return self._rows
        with self._lock:
            if not self._loaded:
                self._start_rows()
                self._loaded = True
                if self.seed_index:
                    self._kick_refresh()
                else:
                    self._refresh()
            return self._rows

    def _kick_refresh(self) -> None:
        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True
            self._checked = time.monotonic()  # 线程起来之前别的调用（目录的副本等）不再重复拉
        bg.start_thread(self._refresh_bg, kind="inspiration", name="inspiration.index")

    def _refresh_bg(self) -> None:
        try:
            with self._lock:
                self._refresh()
        finally:
            self._refreshing = False

    def _refresh(self) -> None:
        """持锁调用：拉 index，成功就换上并写缓存；离线、超时、HTTP 错误、格式不对、一条可用的都没有，都继续用手上的并记失败（隔 retry_s 再试）。"""
        self._checked = time.monotonic()
        url = self.index_url
        if not url:  # PAM_INSPIRATION_URL 写成空：不联网同步，只用缓存和自带目录
            self._failed = False
            return
        cached = self.cache / "index.json"
        try:
            raw = self._fetch(url, INDEX_MAX)
            rows, version = self._parse(raw, url)
            if not rows:
                raise ValueError("index 里没有可用条目")
        except _NET_ERRORS as exc:
            self._failed = True
            log.warning("灵感 index 拉取失败，使用缓存或自带目录（%d 项）：%s", len(self._rows), exc)
            return
        self._failed = False
        try:
            if raw != (cached.read_bytes() if cached.is_file() else b""):
                _write_atomic(cached, raw)
        except OSError as exc:  # 缓存写不进去也用这次拿到的
            log.warning("灵感 index 缓存写不进去：%s", exc)
        self._rows, self._version = rows, version
        log.info("灵感库已同步：%d 项", len(rows))

    def _row(self, catalog_id: str) -> dict:
        if not isinstance(catalog_id, str) or not _SAFE_ID.fullmatch(catalog_id):
            raise KeyError(catalog_id)
        row = self._load().get(catalog_id)
        if row is None:
            raise KeyError(catalog_id)
        return row

    # ---------- Catalog 接口 ----------
    def _ids(self) -> list[str]:
        return sorted(self._load())

    def _read(self, catalog_id: str) -> dict:
        return self._row(catalog_id)["document"]

    def texts(self, catalog_id: str) -> dict:
        return self._row(catalog_id).get("texts") or {}

    def version(self, documents: list[dict] | None = None) -> str:
        self._load()
        return self._version

    def _problems(self, catalog_id: str, package: Path) -> list[str]:
        row = self._row(catalog_id)
        problems = self.validate(package, external=frozenset(row["files"]))
        try:
            if json.loads((package / "catalog.json").read_text(encoding="utf-8")) != row["document"]:
                problems.append("catalog.json 与 index 不一致")
        except (OSError, ValueError):
            problems.append("catalog.json is invalid")
        return problems

    def _package(self, catalog_id: str) -> Path:
        row = self._row(catalog_id)
        digest = row["package"]["sha256"]
        target = self.root / digest / catalog_id
        if not target.is_dir():
            self._unpack(catalog_id, row, row["package"], target)
        return target

    def asset(self, catalog_id: str, relative: str) -> Path:
        row = self._row(catalog_id)
        files, shown = self.public_assets(self.get(catalog_id))
        if isinstance(relative, str) and relative in shown and relative in row["files"]:
            return self._blob(row, row["files"][relative], PurePosixPath(relative).suffix.lower())
        if isinstance(relative, str) and relative in files:
            return super().asset(catalog_id, relative)
        raise KeyError(relative)

    # ---------- 下载与缓存 ----------
    def _bases(self, row: dict) -> list[str]:
        """同一个 sha256 的文件可以在哪些站点上找：这条目录来的地址、现在配置的站点、安装包自带的（自带目录只带图标和小包，大文件靠前两个）。"""
        return [b for b in dict.fromkeys([row.get("_base") or "", self.index_url, self.seed_url]) if b]

    def _download(self, row: dict, item: dict, limit: int) -> bytes:
        failure: Exception = ValueError("package_invalid: 没有可用的站点地址")
        for base in self._bases(row):
            try:
                data = self._fetch(self._url(item["url"], base), limit)
            except OSError as exc:
                failure = ValueError(f"package_invalid: 下载失败（{exc}）")
                continue
            except (ValueError, http.client.HTTPException) as exc:
                failure = exc if isinstance(exc, ValueError) else ValueError(f"package_invalid: 下载失败（{exc}）")
                continue
            if hashlib.sha256(data).hexdigest() != item["sha256"]:
                failure = ValueError("package_invalid: sha256 不符")
                continue
            return data
        raise failure

    def _blob(self, row: dict, item: dict, suffix: str) -> Path:
        path = self.cache / "files" / (item["sha256"] + (suffix if _SUFFIX.fullmatch(suffix) else ""))
        if not path.is_file():
            with self._lock:
                if not path.is_file():
                    _write_atomic(path, self._download(row, item, FILE_MAX))
        return path

    def _unpack(self, catalog_id: str, row: dict, item: dict, target: Path) -> None:
        with self._lock:
            if target.is_dir():
                return
            data = self._download(row, item, PACKAGE_MAX)
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = Path(tempfile.mkdtemp(prefix=".unpack-", dir=target.parent))
            try:
                archive = temp / "package.tar.gz"
                archive.write_bytes(data)
                with tarfile.open(archive, "r:gz") as tar:
                    total = 0
                    for m in tar.getmembers():
                        parts = PurePosixPath(m.name).parts
                        if not parts or parts[0] != catalog_id or m.name.startswith("/") or ".." in parts \
                                or not (m.isfile() or m.isdir()):
                            raise ValueError("package_invalid: 包内路径不安全")
                        total += m.size
                    if total > UNPACKED_MAX:
                        raise ValueError("package_invalid: 解压后超过上限")
                    tar.extractall(temp / "out", filter="data")
                if not (temp / "out" / catalog_id).is_dir():
                    raise ValueError("package_invalid: 包里没有包目录")
                problems = self._problems(catalog_id, temp / "out" / catalog_id)
                if problems:  # 坏包不进缓存：添加、跑示例、取 fixture 都走这里
                    raise ValueError("package_invalid: " + "; ".join(problems))
                os.replace(temp / "out" / catalog_id, target)
            except (OSError, tarfile.TarError) as exc:
                raise ValueError(f"package_invalid: 解压失败（{exc}）") from exc
            finally:
                oscompat.rmtree(temp, ignore_errors=True)
