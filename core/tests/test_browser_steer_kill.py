"""测试专家 steer/kill 功能（任务 #3）。"""
import asyncio
import pytest
from pam.browser.lease import BrowserTask
from pam.browser.manager import BrowserManager, Entry


class MockBus:
    """模拟事件总线。"""
    def __init__(self):
        self.events = []

    def emit(self, event_type, data):
        self.events.append((event_type, data))


class MockDB:
    """模拟数据库。"""
    def one(self, query, params):
        return None

    def write(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, query, params):
        pass


class MockApp:
    """模拟 app 对象。"""
    def __init__(self):
        from pathlib import Path
        import tempfile
        from types import SimpleNamespace
        self.cfg = SimpleNamespace(data_dir=Path(tempfile.mkdtemp()))
        self.bus = MockBus()
        self.db = MockDB()
        self.invoked_rpcs = []


@pytest.fixture
def manager():
    """创建 BrowserManager 实例。"""
    app = MockApp()
    return BrowserManager(app, app.db, app.cfg, None, app.bus)  # MockApp 没有 ws 也没有 _mk


@pytest.fixture
def task():
    """创建测试任务。"""
    return BrowserTask(
        task_id="test_task_001",
        session_id="sess_001",
        title="测试浏览器任务",
        status="running"
    )


@pytest.fixture
def entry(task):
    """创建 Entry 实例。"""
    return Entry(task=task, parent_session_id="parent_sess_001")


@pytest.mark.asyncio
async def test_steer_enqueue(manager, entry):
    """测试 steer 指令入队。"""
    # 添加 entry 到 manager
    manager.entries[entry.task.task_id] = entry

    # 执行 steer
    result = await manager.steer(entry.task.task_id, "navigate", {"url": "https://example.com"})

    # 验证结果
    assert "task_id" in result
    assert "steer_id" in result
    assert result["queued"] == 1
    assert len(entry.task.steer_queue) == 1

    # 验证队列内容
    steer_cmd = entry.task.steer_queue[0]
    assert steer_cmd["command"] == "navigate"
    assert steer_cmd["args"]["url"] == "https://example.com"
    assert "enqueued_at" in steer_cmd


@pytest.mark.asyncio
async def test_steer_multiple_commands(manager, entry):
    """测试多条 steer 指令排队。"""
    manager.entries[entry.task.task_id] = entry

    # 连续 steer
    await manager.steer(entry.task.task_id, "click", {"selector": "#button1"})
    await manager.steer(entry.task.task_id, "type", {"text": "hello"})
    await manager.steer(entry.task.task_id, "submit", {})

    # 验证队列
    assert len(entry.task.steer_queue) == 3
    assert entry.task.steer_queue[0]["command"] == "click"
    assert entry.task.steer_queue[1]["command"] == "type"
    assert entry.task.steer_queue[2]["command"] == "submit"


@pytest.mark.asyncio
async def test_steer_on_dead_task(manager, entry):
    """测试对已结束任务的 steer 被拒绝。"""
    entry.task.status = "stopped"
    manager.entries[entry.task.task_id] = entry

    result = await manager.steer(entry.task.task_id, "navigate", {"url": "https://example.com"})

    assert "error" in result
    assert "已结束" in result["error"]


@pytest.mark.asyncio
async def test_kill_running_task(manager, entry):
    """测试 kill 运行中的任务。"""
    manager.entries[entry.task.task_id] = entry

    result = await manager.kill(entry.task.task_id)

    assert result["task_id"] == entry.task.task_id
    assert result["kill_requested"] is True
    assert entry.task.kill_requested is True


@pytest.mark.asyncio
async def test_kill_on_dead_task(manager, entry):
    """测试对已结束任务的 kill 被拒绝。"""
    entry.task.status = "completed"
    manager.entries[entry.task.task_id] = entry

    result = await manager.kill(entry.task.task_id)

    assert "error" in result
    assert "已结束" in result["error"]


def test_session_snapshot_includes_steer_kill_state(task):
    """测试 session_snapshot 包含 steer/kill 状态。"""
    task.steer_queue.append({
        "id": "steer_test",
        "command": "click",
        "args": {},
        "enqueued_at": 1234567890.0
    })
    task.kill_requested = True

    snapshot = task.session_snapshot()

    assert snapshot["kill_requested"] is True
    assert snapshot["pending_steers"] == 1


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
