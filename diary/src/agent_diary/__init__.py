# Agent 日记模块：数据模型、存储、生成、HTTP 路由，可单独嵌入任意 Python/aiohttp 应用。
# 用法：from agent_diary import DiaryStore, DiaryGenerator, add_routes
# 接口形状：/v1/diaries（见 README.md）。
from .generator import DiaryGenerator, LLMConfig
from .http import add_routes
from .models import Diary
from .sources import ListSource, MessageSource, PamSource
from .store import DiaryStore

__all__ = ["Diary", "DiaryStore", "DiaryGenerator", "LLMConfig", "MessageSource", "ListSource", "PamSource", "add_routes"]
