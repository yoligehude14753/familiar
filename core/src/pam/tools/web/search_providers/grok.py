# Grok Web 搜索提供者，两种模式：
#   ① 原生 HTTP（优先，WP5）：POST {jobs_url} 交任务 → 轮询 status_url → GET result_url。
#      和本机脚本模式返回的结构同构（webSearchResults / xposts / answer），所以后半段解析复用 _parse_output()。
#      公共 Grok2API 是「交任务 → 轮询」的队列：交上去可能一直 queued，靠 queue_timeout_s 提前放弃（Stalled 不干等总超时）；
#      服务端偶尔回「非任务 JSON」的 202 验证页 / 429（RateLimited，按 [search] rate_limit_cooldown_s 冷却；
#      202 带 job_id / status / status_url 的任务对象是「受理」，照常往下轮询，不算限流），
#      或经 Cloudflare 时给 502 / 503 / 52x 的非 JSON 边缘页（有界退避重试，不超出 timeout_s）。
#      单次请求的 timeout 每次按剩余 deadline 收紧、并且整次请求外面套 wait_for（见 _json）：最坏不会 2×timeout_s，
#      慢速分块（服务端一点一点滴字节，读超时永不触发）也拖不住——别把工具层的总超时先撞掉。
#   ② 本机脚本（老部署走这条）：调用 grok-public-web-search 脚本，进度看它 stderr 的 status= 行。
# 用法：GrokProvider(jobs_url=..., api_key=..., proxy=...) 或 GrokProvider(script_path=...) / GrokProvider(path, python_exe)。
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
import uuid
from urllib.parse import urljoin
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

from ....guard import subproc
from .base import Provider, RateLimited, SearchOutput, SearchResult, Stalled, is_local_target

log = logging.getLogger("pam.web")

# 交任务 / 查状态时可能是 Cloudflare 的边缘页而不是 JSON：这些码重试，52x 是 Cloudflare 自己那一组。
_EDGE = frozenset({502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 527, 528, 529, 530})
_DONE = frozenset({"completed", "complete", "succeeded", "success", "done", "finished", "ready"})
_FAILED = frozenset({"failed", "error", "cancelled", "canceled", "expired", "rejected"})
# 「已经在跑了」的 status：见过它一次就解除排队判定（之后只受总 deadline 约束，长跑算「慢」不算「队列不动」）
_RUNNING = frozenset({"running", "processing", "in_progress"})
# 202 是不是「任务受理」：正文是 JSON 对象且带这几个字段之一。不是（Cloudflare 验证页 / 空体）才按限流算。
_JOB_FIELDS = ("job_id", "status", "status_url")
MAX_POLL_WAIT_S = 2.0  # 轮询间隔上限（Retry-After 再大也不等过它：后端总超时在 [search] 里）
CONNECT_WAIT_CAP_S = 2.0  # 单次请求的 connect 超时上限：预算再宽也不在一个 TCP 握手上耗着


def _title_from(r: dict) -> str:
    """从 Grok 结果中提取标题"""
    t = (r.get("title") or "").strip()
    if t:
        return t
    for line in (r.get("preview") or "").splitlines():
        line = line.strip()
        if line.startswith("#"):
            return line.lstrip("#").strip()[:200]
    url = r.get("url") or ""
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"[-_]+", " ", slug)[:200] or url


def _snippet(preview: str, n: int = 600) -> str:
    """从预览文本中提取摘要"""
    lines = [ln.strip() for ln in preview.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    return re.sub(r"\s+", " ", " ".join(lines))[:n]


def _date(v) -> str:
    """从 Grok 结果中提取发布日期（格式：YYYY-MM-DD）"""
    s = str(v or "").strip()
    m = re.search(r"Published:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})", s)
    if m:
        return m.group(1)
    return ""


# 脚本 stderr 的进度行：grok-public-web-search: job_id=…; status=queued; completed_attempts=0
_QUEUED = re.compile(r"status=queued")
_STARTED = re.compile(r"status=(running|completed|failed)")


class GrokProvider(Provider):
    """Grok Web 搜索提供者。两种模式见文件头：配了 jobs_url + api_key 走原生 HTTP，否则走本机脚本。
    两种模式都是「交任务 → 轮询」的队列：0.3.9.2 时 daheng 上交的任务一直 status=queued、attempts=0（服务端队列不处理，
    网络直连 / 经代理都通），每次干等满超时。所以见过 queued、queue_timeout_s 秒内没进 running/completed 就放弃（Stalled）。"""

    def __init__(self, script_path: Path | str | None = None, python_exe: str = "python3", timeout_s: float = 120,
                 queue_timeout_s: float = 0, jobs_url: str = "", api_key: str = "", proxy: str | None = None):
        self.script_path = Path(script_path).expanduser() if script_path else None
        self.python_exe = python_exe
        self.timeout_s = timeout_s
        self.queue_timeout_s = queue_timeout_s  # 0 = 不看排队，只看总超时
        self.jobs_url = (jobs_url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        self.proxy = (proxy or "").strip() or None

    @property
    def name(self) -> str:
        return "grok"

    @property
    def http_mode(self) -> bool:
        """原生 HTTP 模式就绪（交任务地址 + key 都有）：_make_provider 与 pam doctor 都按它判断走哪条路。"""
        return bool(self.jobs_url and self.api_key)

    async def search(self, query: str, max_results: int) -> SearchOutput:
        """搜索：配了 HTTP 就先用 HTTP（原生异步任务），没配（或只有脚本）走本机脚本。"""
        if self.http_mode:
            return await self._search_http(query, max_results)
        return await self._search_script(query, max_results)

    # ---------- 原生 HTTP 异步模式（WP5） ----------
    def _client(self) -> httpx.AsyncClient:
        kw: dict[str, Any] = {"timeout": httpx.Timeout(self.timeout_s, connect=min(8.0, self.timeout_s)), "follow_redirects": True}
        if is_local_target(self.jobs_url):
            kw["trust_env"] = False
        if self.proxy:
            kw["proxy"] = self.proxy
        return httpx.AsyncClient(**kw)

    async def _search_http(self, query: str, max_results: int) -> SearchOutput:
        """POST 交任务 → 轮询 status_url → GET result_url，结果喂给 _parse_output()（结构同脚本模式）。"""
        n = max(1, int(max_results))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(1.0, float(self.timeout_s))
        body = {"query": query, "mode": "fast", "prompt_id": "default", "include_answer": True, "max_results": n}
        # UA 必须显式给：Cloudflare 按浏览器签名拦默认的 python-httpx/urllib UA（实测裸 urllib 403、带 UA+Accept 才 200）
        headers = {"Authorization": f"Bearer {self.api_key}", "Idempotency-Key": str(uuid.uuid4()),
                   "Accept": "application/json", "Content-Type": "application/json",
                   "User-Agent": "Familiar/0.6.1 (core search)"}
        try:
            async with self._client() as c:
                job, r = await self._json(c, "POST", self.jobs_url, deadline, json=body, headers=headers)
                job, r = await self._poll(c, job, r, deadline)
                url = self._abs(job.get("result_url") or job.get("result") or "")
                if url:
                    data, _ = await self._json(c, "GET", url, deadline,
                                                  headers={"Authorization": headers["Authorization"],
                                                           "Accept": "application/json",
                                                           "User-Agent": headers["User-Agent"]})
                elif job.get("webSearchResults") or job.get("answer") or job.get("xposts"):
                    data = job  # 任务一完成就把结果一起回了（没有单独的 result_url）：直接用
                else:
                    raise RuntimeError(f"任务完成但没给 result_url：{str(job)[:300]}")
        except httpx.TimeoutException as e:  # 网络层超时统一成 TimeoutError：熔断与注解都按「超时」处理
            raise TimeoutError(f"超时（{self.timeout_s:g}s）：{type(e).__name__}") from e
        return self._parse_output(json.dumps(data, ensure_ascii=False), n, query)

    async def _poll(self, c: httpx.AsyncClient, job: dict, r: httpx.Response, deadline: float) -> tuple[dict, httpx.Response]:
        """轮询到 completed / failed 为止：尊重 Retry-After（单次上限 MAX_POLL_WAIT_S，且以剩余预算为上限），
        等待睡在**下一次 GET 之前**（首次轮询也按它等、完成态不再多等一次）。
        排队单独一份预算（queue_deadline = 开始 + queue_timeout_s）：**每次睡眠前**先看「还停在排队态」——
        没进过 running、也没完成 / 失败（服务端只回 {"job_id": …}、不带 status 也算排队态）——过了 queue_deadline 就 Stalled。
        一旦见过 running 就解除排队判定（之后只受总 deadline 约束：长跑是「慢」，不是「队列不动」）。
        每轮把新响应合并进 job（_merge）：服务端后面的响应只回 status 时，别把已有的 status_url / result_url 丢掉。"""
        loop = asyncio.get_running_loop()
        q = max(0.0, float(self.queue_timeout_s))  # 0 = 不看排队，只看总 deadline
        queue_deadline = loop.time() + q
        seen_running = False
        while True:
            status = self._status(job)
            if status in _DONE or (not status and (job.get("webSearchResults") or job.get("answer"))):
                break
            if status in _FAILED:
                raise RuntimeError(f"任务失败（status={status}）：{self._err(job)[:300]}")
            if status in _RUNNING:
                seen_running = True
            # 排队判定：没见过 running 且还没完成 = 仍在排队（不管服务端这次给不给 status）。
            # 首轮也判：首次等待就把总预算吃满的那种「只回 job_id」也不会一路干等到总超时。
            if q and not seen_running and loop.time() > queue_deadline:
                raise Stalled(f"排队 {q:g}s 没开始（对方的队列没在处理）")
            url = self._status_url(job)
            if not url:
                raise RuntimeError(f"交任务没返回 status_url：{str(job)[:300]}")
            left = deadline - loop.time()
            if left <= 0:
                raise TimeoutError(f"超时（{self.timeout_s:g}s），任务还停在 status={status or '未知'}")
            # 等在下一次 GET 之前：首轮不再「先打一枪再按上次的 Retry-After 睡」，完成态也不会多睡一次。
            # 睡多久同时受剩余预算约束：睡完还没到 deadline，_json 里再按剩余预算收紧这次请求的 timeout。
            await asyncio.sleep(min(self._wait(job, r), MAX_POLL_WAIT_S, left))
            data, r = await self._json(c, "GET", url, deadline,
                                              headers={"Authorization": f"Bearer {self.api_key}",
                                                       "Accept": "application/json",
                                                       "User-Agent": "Familiar/0.6.1 (core search)"})
            job = self._merge(job, data)
        return job, r

    @staticmethod
    def _merge(prev: dict, new: dict) -> dict:
        """本轮响应整体覆盖上一轮，但「最近一次拿到的有效 status_url / result_url / job_id」要留着：
        服务端后面只回 {"status": "running"} 时，丢了轮询地址就只能报错退出。新值优先，缺的才用旧的补。"""
        out = dict(new)
        for k in ("status_url", "poll_url", "result_url", "result", "job_id", "id"):
            v = prev.get(k)
            if v and not out.get(k):
                out[k] = v
        return out

    @staticmethod
    def _status(job: dict) -> str:
        return str(job.get("status") or "").strip().lower()

    def _abs(self, u: str) -> str:
        """任务里的 status_url / result_url 可能是**相对路径**（实测 Grok2API 回 /v1/search/jobs/<id>/result）：
        绝对地址原样用，斜杠开头的按 jobs_url 的源拼，其它一律当没有（不给猜测空间）。
        `//host/path` 是协议相对地址，不当相对路径拼：urljoin 会把它拼成 https://host/path，等于服务端替我们换一台主机
        （换掉的是「按 jobs_url 的源拼」这条约定，也把鉴权头带去别处），一律当没有。"""
        u = str(u or "").strip()
        if u.startswith(("http://", "https://")):
            return u
        if u.startswith("/") and not u.startswith("//") and self.jobs_url:
            return urljoin(self.jobs_url, u)
        return ""

    def _status_url(self, job: dict) -> str:
        """轮询地址：服务端给的 status_url 优先（可能是相对路径）；只给 job_id 时按 {jobs_url}/{job_id} 拼。"""
        for k in ("status_url", "poll_url"):
            u = self._abs(job.get(k) or "")
            if u:
                return u
        jid = str(job.get("job_id") or job.get("id") or "")
        return f"{self.jobs_url}/{jid}" if jid and self.jobs_url else ""

    @staticmethod
    def _wait(job: dict, r: httpx.Response | None = None) -> float:
        """下一次轮询等多久：响应头 Retry-After（秒数；HTTP 日期也认）> 服务端给的 retry_after / poll_interval > 0.5s。
        单次上限由调用方按 MAX_POLL_WAIT_S 收（服务端说 30s 也不干等，总超时在 [search] 里）。"""
        vals = [((r.headers.get("retry-after") if r is not None else "") or "").strip(),
                str(job.get("retry_after") or ""), str(job.get("poll_interval") or "")]
        for raw in vals:
            if not raw:
                continue
            try:
                s = float(raw)
            except ValueError:
                try:
                    s = parsedate_to_datetime(raw).timestamp() - time.time()
                except (TypeError, ValueError):
                    continue
            if s > 0:
                return s
        return 0.5

    @staticmethod
    def _err(job: dict) -> str:
        return str(job.get("error") or job.get("message") or job.get("detail") or "")

    async def _json(self, c: httpx.AsyncClient, method: str, url: str, deadline: float, **kw) -> tuple[dict, httpx.Response]:
        """一次请求 + 有界退避重试。提交、轮询、取结果都走这里，所以三处的 timeout 都在**每次请求之前**按剩余 deadline 收紧
        （`left` / connect ≤ 2s）：重试请求不会再用整段 timeout_s，最坏不会 2×timeout_s 把工具层的总超时先撞掉。
        429 一律 RateLimited；202 只有「正文不是任务 JSON」（Cloudflare 验证页）才算限流，带 job_id / status / status_url 的
        202 是受理，照常返回；52x 与「200 但正文不是 JSON」的边缘页重试，退避 0.25s 起翻倍（上限 2s），整体不超出 deadline。"""
        loop = asyncio.get_running_loop()
        delay, why = 0.25, ""
        while True:
            left = deadline - loop.time()
            if left <= 0:
                raise TimeoutError(f"超时（{self.timeout_s:g}s）：请求前剩余预算已用完（{method} {url}）")
            # httpx 的 read 超时管的是「两次读之间」的间隔：服务端慢速分块、每 0.1s 滴一个字节，read 超时永远不触发，
            # 一次请求就能把整段 deadline（config_check 允许 120s → 工具层总超时也会被它吃掉）拖成无限。
            # 所以整次请求外面再套一层 wait_for：不论服务端怎么滴，这一次请求整体不超过剩余预算。
            try:
                r = await asyncio.wait_for(
                    c.request(method, url, timeout=httpx.Timeout(left, connect=min(CONNECT_WAIT_CAP_S, left)), **kw),
                    timeout=left,
                )
            except TimeoutError as e:  # asyncio 的取消也走 TimeoutError（不是 httpx 的 read 超时）
                raise TimeoutError(f"超时（{self.timeout_s:g}s）：整次请求超过剩余预算（{method} {url}）") from e
            if r.status_code == 429:
                raise RateLimited(f"HTTP 429（限流）：{url}")
            if r.status_code == 202:  # 队列的「受理」也回 202：先看正文是不是任务对象，再定性
                try:
                    doc = r.json()
                except ValueError:
                    doc = None
                if isinstance(doc, dict) and any(k in doc for k in _JOB_FIELDS):
                    return doc, r
                raise RateLimited(f"HTTP 202（排队验证页 / 非任务 JSON）：{url}")
            if r.status_code in _EDGE or r.status_code >= 500:
                why = f"HTTP {r.status_code} 边缘页"
            else:
                r.raise_for_status()
                try:
                    data = r.json()
                except ValueError:
                    why = f"HTTP {r.status_code} 不是 JSON"
                else:
                    if not isinstance(data, dict):
                        raise RuntimeError(f"返回的不是 JSON 对象：{str(data)[:200]}")
                    return data, r
            left = deadline - loop.time()
            if left <= delay:
                raise RuntimeError(f"{why}（退避重试用完，还剩 {max(0.0, left):.1f}s）：{url}")
            log.info("grok: %s，%.2fs 后重试", why, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, MAX_POLL_WAIT_S)

    # ---------- 本机脚本模式 ----------
    async def _search_script(self, query: str, max_results: int) -> SearchOutput:
        """调用 grok-public-web-search 脚本执行搜索"""
        if self.script_path is None:
            raise RuntimeError("grok 既没配 HTTP（grok_url + key）也没配搜索脚本")
        if not self.script_path.exists():
            raise RuntimeError(f"搜索脚本不存在：{self.script_path}")

        n = max(1, int(max_results))
        proc = await subproc.start(
            [self.python_exe, str(self.script_path), f"--query={query}", "--max-results", str(n), "--timeout", f"{self.timeout_s:g}"],
            stdout=subproc.PIPE,
            stderr=subproc.PIPE,
        )
        err_lines: list[str] = []
        state = {"queued": False, "started": False}

        async def read_err():
            async for line in proc.stderr:
                s = line.decode("utf-8", "replace").rstrip()
                err_lines.append(s)
                if _STARTED.search(s):
                    state["started"] = True
                elif _QUEUED.search(s):
                    state["queued"] = True

        loop = asyncio.get_running_loop()
        t0 = loop.time()
        out_task = asyncio.ensure_future(proc.stdout.read())
        err_task = asyncio.ensure_future(read_err())
        wait_task = asyncio.ensure_future(proc.wait())
        try:
            q = self.queue_timeout_s
            if 0 < q < self.timeout_s:
                await asyncio.wait({wait_task}, timeout=q)
                if not wait_task.done() and state["queued"] and not state["started"]:
                    await subproc.stop(proc)
                    raise Stalled(f"排队 {q:g}s 没开始（对方的队列没在处理）")
            left = self.timeout_s - (loop.time() - t0)
            done, _ = await asyncio.wait({wait_task}, timeout=max(0.0, left))
            if not done:
                await subproc.stop(proc)
                raise TimeoutError(f"超时（{self.timeout_s:g}s）")
            out = await out_task
            await err_task
        except BaseException:
            await subproc.stop(proc)
            for t in (out_task, err_task, wait_task):
                t.cancel()
            raise

        if proc.returncode != 0:
            tail = [ln for ln in err_lines if ln.strip()][-1:] or [""]
            raise RuntimeError(f"脚本失败 rc={proc.returncode}: {tail[0][:300]}")

        return self._parse_output(out.decode("utf-8", "replace"), n, query)

    def _parse_output(self, raw: str, max_results: int, query: str) -> SearchOutput:
        """解析 Grok 脚本输出"""
        data = json.loads(raw)
        results = []
        for rank, r in enumerate(data.get("webSearchResults") or []):
            if not r.get("url"):
                continue
            results.append(
                SearchResult(
                    url=r["url"],
                    title=_title_from(r),
                    snippet=_snippet(r.get("preview") or ""),
                    source="grok",
                    rank=rank,
                    published=_date(r.get("preview") or ""),
                )
            )

        xposts = []
        for p in data.get("xposts") or []:
            if not p.get("text"):
                continue
            user = p.get("username") or p.get("screenName") or ""
            pid = p.get("postId") or ""
            url = f"https://x.com/{user or 'i'}/status/{pid}" if pid else ""
            xposts.append(
                {
                    "author": p.get("name") or user,
                    "text": html.unescape(p["text"])[:500],
                    "url": url,
                    "time": p.get("createTime", ""),
                }
            )

        return SearchOutput(
            query=query,
            answer=(data.get("answer") or "")[:1500],
            results=results[:max_results],
            xposts=xposts[:5],
        )
