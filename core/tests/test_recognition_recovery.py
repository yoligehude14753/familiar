"""测试识别队列的按项恢复：一条失败不阻塞后续项。"""
import asyncio
import hashlib
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from pam.base.outcome import OperationFailed
from pam.ingest import recognition


@pytest.fixture
def test_images(tmp_path):
    """创建三个测试图片文件。"""
    images = []
    for i in range(3):
        img_path = tmp_path / f"test_{i}.jpg"
        img_path.write_bytes(b"\xff\xd8\xff" + b"fake_jpeg_data" + bytes([i]))
        images.append(img_path)
    return images


@pytest.fixture
def mock_app(tmp_path):
    """模拟 App 对象与数据库。"""
    from unittest.mock import MagicMock
    
    app = MagicMock()
    
    class FakeDB:
        def __init__(self):
            self.results = {}
            self.refs = {}
        
        def one(self, query, params=()):
            if "COUNT(*) AS pending" in query:
                return {"pending": 0, "failed": 0}
            if "SELECT status FROM media_results" in query:
                sha = params[0] if params else None
                return self.results.get(sha, {"status": "queued"})
            if "SELECT 1 AS x FROM media_results" in query:
                return None
            if "SELECT * FROM media_results WHERE status=?" in query:
                for sha, row in self.results.items():
                    if row.get("status") == "queued":
                        return {**row, "sha256": sha}
                return None
            return None
        
        def all(self, query, params=()):
            if "SELECT * FROM media_refs" in query:
                sha = params[0] if params else None
                return self.refs.get(sha, [])
            return []
        
        def write(self):
            return self
        
        def __enter__(self):
            return self
        
        def __exit__(self, *args):
            pass
        
        def execute(self, query, params=()):
            if "INSERT OR REPLACE INTO media_refs" in query:
                owner, ref_id, sha = params[0], params[1], params[2]
                if sha not in self.refs:
                    self.refs[sha] = []
                self.refs[sha].append({
                    "owner": owner,
                    "ref_id": ref_id,
                    "sha256": sha,
                    "path": params[3]
                })
            elif "INSERT OR IGNORE INTO media_results" in query:
                sha = params[0]
                if sha not in self.results:
                    self.results[sha] = {
                        "sha256": sha,
                        "kind": params[1],
                        "status": params[2],
                        "urgent": params[3],
                        "attempts": 0
                    }
            elif "UPDATE media_results SET" in query and "status=?" in query:
                if len(params) >= 4:
                    sha = params[-1]
                    if sha in self.results:
                        self.results[sha]["status"] = params[0]
                        self.results[sha]["error"] = params[1] if len(params) > 2 else None
            return self
        
        def fetchone(self):
            return {"status": "queued"}
        
        def ensure(self, ddl):
            pass
        
        def kv_get(self, key):
            return None
        
        def kv_set(self, key, value):
            pass
    
    db = FakeDB()
    app.db = db
    app.ingest.enabled = lambda x: True
    app.ingest.device_on = lambda x, y: True
    app.ws.path = lambda x: Path(x)
    
    return app


@pytest.mark.asyncio
async def test_one_failure_does_not_block_queue(mock_app, test_images):
    """测试场景：3 张图片，第 2 张失败，验证所有 3 张都被处理。"""
    
    sha_list = [hashlib.sha256(img.read_bytes()).hexdigest() for img in test_images]
    
    recognition.ensure(mock_app.db)
    
    for i, (img, sha) in enumerate(zip(test_images, sha_list)):
        recognition.submit(
            mock_app,
            owner=recognition.UPLOAD,
            ref_id=f"file_{i}",
            sha256=sha,
            kind="image",
            path=str(img),
            urgent=False
        )
    
    processed = []
    failed_sha = sha_list[1]
    
    async def mock_image_recognize(app, row, refs):
        sha = row["sha256"]
        processed.append(sha)
        
        if sha == failed_sha:
            raise OperationFailed("corrupt_image", "模拟图片损坏", recoverable=True)
        
        return {"text": f"Text from {sha[:8]}", "caption": f"Caption {sha[:8]}"}
    
    with patch.object(recognition, "_image", side_effect=mock_image_recognize):
        with patch.object(recognition, "_gate", return_value=None):
            with patch.object(recognition, "deliver", return_value=None):
                result = await recognition.run(mock_app, urgent_only=False)
    
    assert len(processed) == 3, f"应该处理所有 3 张图片，实际处理了 {len(processed)} 张"
    assert sha_list[0] in processed, "第 1 张图片应该被处理"
    assert sha_list[1] in processed, "第 2 张图片应该被处理（即使失败）"
    assert sha_list[2] in processed, "第 3 张图片应该被处理"
    
    assert result["done"] >= 2, "至少应该成功处理 2 张图片"


@pytest.mark.asyncio
async def test_recoverable_vs_nonrecoverable_errors():
    """测试可恢复与不可恢复错误的区别处理。"""
    
    recoverable_error = OperationFailed("network_timeout", "网络超时", recoverable=True)
    assert recoverable_error.recoverable is True
    assert recoverable_error.reason_code == "network_timeout"
    
    permanent_error = OperationFailed("permission_denied", "权限拒绝", recoverable=False)
    assert permanent_error.recoverable is False
    assert permanent_error.reason_code == "permission_denied"
    
    default_error = OperationFailed("unknown", "未知错误")
    assert default_error.recoverable is False


@pytest.mark.asyncio  
async def test_save_with_error_field_marks_recoverable(mock_app):
    """测试 _save 在遇到 error 字段时标记为可恢复错误。"""
    
    sha = "test_sha_with_error"
    found = {"text": "some text", "caption": "caption", "error": "模型拒绝处理"}
    
    with pytest.raises(OperationFailed) as exc_info:
        recognition._save(mock_app, sha, found)
    
    assert exc_info.value.recoverable is True
    assert exc_info.value.reason_code == "failed"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
