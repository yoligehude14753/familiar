# 让路任务续上与新开任务共用同一个占用判据（app_holder / order_holder，r2 S14-F1）。
# 数据取自 tmp/lean-audit/r2/S14-phone-task-lifecycle/repro_resume.py；只构造 Center 和假任务，不碰库、不发网络。
# 跑：uv run pytest tests/test_phone_resume_blocker.py -q
from types import SimpleNamespace

from pam.phone import phone_center as pc

MEITUAN = "com.sankuai.meituan"


def make_task(run_id, phase, app_key=None, order_key="", yielded=False, background=False, urgency=0, waiting=None):
    return SimpleNamespace(run_id=run_id, phase=phase, app=None, app_key=app_key, order_key=order_key,
                           queued_at=0.0, session_id=f"s_{run_id}", background=background, yielded=yielded,
                           held="", stopping=None, waiting=waiting, inbox=None, urgency=urgency, main_only=False)


def make_center(*tasks):
    center = pc.Center("phone1", lambda: pc.Limit(2, pausable=True))
    center.tasks = list(tasks)
    return center


def test_resume_blocked_by_waiting_user_same_app():
    yielded_background = make_task("B", pc.PAUSED, app_key=MEITUAN, yielded=True, background=True)
    waiting_user = make_task("U", pc.WAITING_USER, app_key=MEITUAN)
    center = make_center(yielded_background, waiting_user)
    assert center.next_ready() == []
    assert yielded_background.phase == pc.PAUSED


def test_resume_blocked_by_same_order():
    yielded_verify = make_task("V", pc.PAUSED, order_key="order-9", yielded=True)
    paying = make_task("P", pc.RUNNING, order_key="order-9", urgency=1)
    center = make_center(yielded_verify, paying)
    assert center.next_ready() == []
    assert yielded_verify.phase == pc.PAUSED


def test_resume_ok_when_holder_ended():
    was_waiting = make_task("B", pc.PAUSED, app_key=MEITUAN, yielded=True, background=True,
                            waiting={"label": "付款"})
    holder = make_task("U", pc.WAITING_USER, app_key=MEITUAN)
    center = make_center(was_waiting, holder)
    assert center.next_ready() == []
    center.ended(holder)
    released = [(task.run_id, start.kind) for task, start in center.next_ready()]
    assert released == [("B", "resumed")]
    assert was_waiting.phase == pc.WAITING_USER  # 让路前停在等批，续上后照旧等


def test_resume_ok_for_other_app_and_other_order():
    yielded_task = make_task("B", pc.PAUSED, app_key=MEITUAN, order_key="order-1", yielded=True, background=True)
    unrelated = make_task("X", pc.RUNNING, app_key="com.taobao.taobao", order_key="order-2")
    center = make_center(yielded_task, unrelated)
    assert [(task.run_id, start.kind) for task, start in center.next_ready()] == [("B", "resumed")]
    assert yielded_task.phase == pc.RUNNING
