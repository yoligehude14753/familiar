# 日记生成：取某天（按本地时区切日）的对话 → 调 OpenAI 兼容 /chat/completions → 存一篇 agent 视角日记。
# 用法：gen = DiaryGenerator(store, source, LLMConfig.from_env()); await gen.generate("owner", "2026-10-28")
# 行为照 Today：当天没有对话就不写；已写过默认不覆盖（force=True 重写）。环境变量见 LLMConfig.from_env。
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import date as Date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

import httpx

from .models import Diary
from .sources import MessageSource
from .store import DiaryStore

MAX_TRANSCRIPT_CHARS = 24000
MAX_MESSAGE_CHARS = 2000

SYSTEM_PROMPT = """你是{agent_name}，{user_name}的个人 AI 助手。每天结束时，你会用第一人称写一篇简短的日记，记录今天和{user_name}一起做了什么。

要求：
- 只写对话里真实发生的事：聊了什么、帮忙做了什么、有什么进展或卡住的地方。不编造，不评价{user_name}的性格。
- 2–4 句话，100–200 字，像随手记下的日志，具体到事情本身。
- 语言跟随对话的主要语言；技术名词保留原文。
- 密码、验证码、API key、token、卡号、证件号这类值一个字也不写，片段也不写；需要提到就说"发了一个密码"。
- 另给一个不超过 12 个字的标题。

只输出 JSON：{{"title": "...", "diary": "..."}}"""


@dataclass
class LLMConfig:
    base_url: str = "http://127.0.0.1:18792/v1"
    model: str = "qwen3.8-flash-next-gyro-gyro-s"
    token: str = ""
    extra_body: dict = field(default_factory=lambda: {"chat_template_kwargs": {"enable_thinking": False}})
    timeout: float = 120.0

    @classmethod
    def from_env(cls) -> "LLMConfig":
        c = cls()
        c.base_url = os.environ.get("DIARY_LLM_BASE_URL", c.base_url)
        c.model = os.environ.get("DIARY_LLM_MODEL", c.model)
        c.token = os.environ.get("DIARY_LLM_TOKEN", "")
        if "DIARY_LLM_EXTRA_BODY" in os.environ:
            c.extra_body = json.loads(os.environ["DIARY_LLM_EXTRA_BODY"] or "{}")
        return c


def day_window(day: str, tz: tzinfo) -> tuple[float, float]:
    d = Date.fromisoformat(day)
    start = datetime.combine(d, time.min, tz)
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


# S-PV-7（B:safety-diligence）：对话原文里"密码/验证码/key/token…"后面跟着的值，进模型之前和写好的日记里都换成 [已隐藏]。
# 只认这种显式说出来的写法，靠提示词那一条兜住其余情况。
SECRET_RE = re.compile(
    r"((?:密码|口令|验证码|校验码|动态码|密钥|秘钥|私钥|令牌|卡号|身份证号?|证件号|api[\s_-]?key|access[\s_-]?key|secret|token|password|passcode|passwd|pwd|pin|otp|verification code)"
    r"\s*(?:是|为|:|：|=|is)?\s*[\"'“‘「]?)([A-Za-z0-9!#$%&*+\-./=?@^_~]{4,})", re.I)
SECRET_MASK = "[已隐藏]"


def find_secrets(text: str) -> set[str]:
    # 值里要有数字或符号，免得把 "password is required" 里的普通单词当成密码
    return {v for m in SECRET_RE.finditer(text or "") if re.search(r"[0-9!#$%&*+\-./=?@^_~]", v := m.group(2))}


def scrub(text: str, secrets: set[str], mask: str = SECRET_MASK) -> str:
    for v in sorted(secrets, key=len, reverse=True):
        text = text.replace(v, mask)
    return text


def format_transcript(messages: list[dict], tz: tzinfo, user_name: str, agent_name: str,
                      secrets: set[str] | None = None, mask: str = SECRET_MASK) -> str:
    """secrets：另外要遮的值（调用方已知的密钥）；对话里显式说出来的密码、验证码这里自己找。"""
    secrets = set(secrets or ())
    for m in messages:
        secrets |= find_secrets(m["content"])
    lines = []
    for m in messages:
        who = user_name if m["role"] == "user" else agent_name
        hhmm = datetime.fromtimestamp(m["ts"], tz).strftime("%H:%M")
        lines.append(f"[{hhmm}] {who}: {m['content'].strip()[:MAX_MESSAGE_CHARS]}")
    text = scrub("\n".join(lines), secrets, mask)
    return text[-MAX_TRANSCRIPT_CHARS:]  # 超长保留当天后段


def parse_output(text: str) -> tuple[str, str]:
    """返回 (title, diary)。模型没按 JSON 输出时整段当正文。"""
    t = text.strip()
    m = re.search(r"\{.*\}", t, re.S)
    if m:
        try:
            v = json.loads(m.group(0))
            if isinstance(v, dict) and str(v.get("diary", "")).strip():
                return str(v.get("title", "")).strip(), str(v["diary"]).strip()
        except json.JSONDecodeError:
            pass
    body = re.sub(r"^```\w*\n?|\n?```$", "", t).strip()
    if body.startswith("{") or re.search(r'"diary"\s*:', body):  # 是 JSON 但解不出来（被截断、少了括号）：不能把半截 JSON 当日记存下，更不能盖掉今天已有的那篇——当没写成
        return "", ""
    return "", body


class DiaryGenerator:
    def __init__(self, store: DiaryStore, source: MessageSource, llm: LLMConfig | None = None, *,
                 tz: str | tzinfo = "Asia/Shanghai", agent_name: str = "我", user_name: str = "用户"):
        self.store, self.source, self.llm = store, source, llm or LLMConfig.from_env()
        self.tz = ZoneInfo(tz) if isinstance(tz, str) else tz
        self.agent_name, self.user_name = agent_name, user_name
        self.secret_mask = SECRET_MASK

    def known_secrets(self) -> set[str]:
        """调用方已知的密钥精确值（provider token、连接器密码……），一并遮掉；默认没有。"""
        return set()

    # 宿主可以换掉的三处：提示词（宿主自己的登记、热改、语言）、当天材料的那条消息、写库前的收尾（长度兜底、去内部记号）
    def system_prompt(self) -> str:
        return SYSTEM_PROMPT.format(agent_name=self.agent_name, user_name=self.user_name)

    def user_prompt(self, day: str, transcript: str) -> str:
        return f"日期：{day}\n\n今天的对话：\n{transcript}"

    def settle(self, title: str, text: str) -> tuple[str, str]:
        return title, text

    async def complete(self, messages: list[dict]) -> str:
        headers = {"Authorization": f"Bearer {self.llm.token}"} if self.llm.token else {}
        body = {"model": self.llm.model, "messages": messages, "temperature": 0.7, **self.llm.extra_body}
        async with httpx.AsyncClient(timeout=self.llm.timeout) as c:
            r = await c.post(self.llm.base_url.rstrip("/") + "/chat/completions", json=body, headers=headers)
            r.raise_for_status()
            msg = r.json()["choices"][0]["message"]
        # 只取正文。reasoning_content 是模型的推理过程，不是日记：content 为空就返回 ""，generate 当这天没写成（不落库、不覆盖已有）
        return msg.get("content") or ""

    async def generate(self, owner: str, day: str, *, force: bool = False, auto: bool = False) -> Diary | None:
        """写成返回 Diary；当天无对话返回 None；已存在且未 force 返回已有那篇。auto：到点自动写的（记进库，见 DiaryStore.upsert）。"""
        if not force and (old := self.store.get(owner, day)):
            return old
        msgs = self.source.messages_between(*day_window(day, self.tz))
        if not msgs:
            return None
        system = self.system_prompt()
        secrets = set(self.known_secrets())
        for m in msgs:
            secrets |= find_secrets(m["content"])
        transcript = format_transcript(msgs, self.tz, self.user_name, self.agent_name, secrets, self.secret_mask)
        out = await self.complete([
            {"role": "system", "content": system},
            {"role": "user", "content": self.user_prompt(day, transcript)},
        ])
        title, text = parse_output(out)
        title, text = scrub(title, secrets, self.secret_mask), scrub(text, secrets, self.secret_mask)
        title, text = self.settle(title, text)
        if not text:
            return None
        d = Diary(date=day, diary=text, title=title,
                  generated_at=datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"))
        self.store.upsert(owner, d, auto=auto)
        return d

    def today(self) -> str:
        return datetime.now(self.tz).date().isoformat()
