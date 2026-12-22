# 日记数据形状，字段与 Today zod schema 一致：date(YYYY-MM-DD) / title / diary / generatedAt(ISO)。
# 列表项 to_list_item()；BFF 风格摘要 to_card()（excerpt ≤240 字，Today 截 80）。
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Diary:
    date: str
    diary: str
    generated_at: str
    title: str = ""

    def to_list_item(self) -> dict:
        d = {"date": self.date, "diary": self.diary, "generatedAt": self.generated_at}
        if self.title:
            d["title"] = self.title
        return d

    def to_detail(self) -> dict:
        return {"date": self.date, "title": self.title, "diary": self.diary, "generatedAt": self.generated_at}

    def to_card(self, excerpt_len: int = 80) -> dict:
        return {**self.to_detail(), "title": self.title or self.date, "excerpt": self.diary[:excerpt_len]}
