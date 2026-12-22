# 「真开一个目标 loop」这个动作的唯一实现：goal.loop_start 工具（已经开着的改设置）和提议确认（tasking.loop_proposals.accept）都调这里，
# 两边谁也不再 import 谁——提议那边只负责「存提议 + 出卡 + 点了之后调 apply」，工具那边只负责参数校验和给模型的措辞。
# 返回：出错 {"error": …, 可带 "goal_id"}；成功 {"goal_id", "goal"（目标行）, "row"（开完之后的目标行）, "goal_file", "again"（本来就开着，这次是改设置）}。
# 依赖（goals / loops / tasks / session_store）都由装配时传入（entry/app_wiring.build_proposals），这里不碰 app。
from __future__ import annotations

from typing import TYPE_CHECKING

from ..store.db import now
from .loops import until_ts

if TYPE_CHECKING:
    from ..store.db import DB


class LoopStart:
    def __init__(self, db: "DB", goals, loops, tasks, sessions):
        self.db, self.goals, self.loops, self.tasks, self.sessions = db, goals, loops, tasks, sessions

    async def apply(self, ctx, args: dict) -> dict:
        goals = self.goals
        goal_id = args.get("goal_id") or ctx.goal_id
        created = False
        old = self.db.one("SELECT loop, loop_cfg FROM goals WHERE goal_id=?", (goal_id,)) if goal_id else None
        again = bool(old and old["loop"] and old["loop"] != "finished")  # 已经开着：这次是改设置 / 让它马上接着做，没写的沿用原来的
        had = bool(old and old["loop"])  # 以前开过（停了、到期了、目标重新打开了）：重新开始也沿用原来的设置，寿命从现在重新算
        if not had and not (args.get("done_when") or "").strip() and not args.get("forever"):
            return {"error": "写 done_when（什么情况算做完，要能查得出来）；确实是一直做下去、没有做完那一天的事填 forever=true"}
        if not goal_id:
            title = (args.get("title") or "").strip()
            if not title:
                return {"error": "给已有目标开 loop 填 goal_id；这件事还没有目标就填 title（会先建目标再开）"}
            same = [g for g in goals.list("active", source="user_goal") if g["title"].strip() == title]
            created = not same  # 这次调用新建的目标：开 loop 没成功要收回，不留孤儿目标
            goal_id = same[0]["goal_id"] if same else goals.create(title, args.get("summary", ""), args.get("description", ""),
                                                                      acceptance_rules=args.get("acceptance_rules"), category=args.get("category"))["goal_id"]
        target_id = ctx.goal_id if ctx.audience == "worker" else goal_id
        if not target_id:
            return self._abandon(goal_id, created, {"error": "缺 goal_id（goal.loop_list 看有哪些）"})
        goal = self.db.one("SELECT * FROM goals WHERE goal_id=?", (target_id,))
        if not goal:
            return self._abandon(goal_id, created, {"error": "目标不存在"})
        if (goal.get("source") or "user_goal") != "user_goal":
            return self._abandon(goal_id, created, {"error": "只能给用户的目标开 loop"})
        cfg = self.loops.cfg(goal) if had else {}
        if not again and (cfg.get("until_at") or 0) <= now():
            cfg.pop("until_at", None)  # 上次的截止已经过了：重新开始不带它
        try:
            self.loops.start(goal_id, done_when="" if args.get("forever") else (args.get("done_when") or cfg.get("done_when") or ""),
                            until_at=until_ts(args.get("until"), self.tasks.tz) if args.get("until") else cfg.get("until_at"),
                            every=args.get("every") or cfg.get("every") or None, on_new=args.get("on_new") or cfg.get("on_new") or None,
                            first=args.get("first") or "now", session_id=self.sessions.visible_session(ctx.session_id))
        except (KeyError, ValueError) as error:
            failure = {"error": str(error.args[0] if error.args else error)}
            if created:  # 排程不合法（every / until / first 写错）：刚建的目标一起收回，模型改对了重来，不会留下一个没 loop 的同名目标
                goals.delete(goal_id)
                return failure
            return {**failure, "goal_id": goal_id}
        return {"goal_id": goal_id, "goal": goal, "again": again, "goal_file": goals.goal_file(goal), "row": goals._row(goal_id)}

    def _abandon(self, goal_id: str | None, created: bool, failure: dict) -> dict:
        if created and goal_id:
            self.goals.delete(goal_id)
        return failure
