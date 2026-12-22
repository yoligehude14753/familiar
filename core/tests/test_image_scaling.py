# 送模型前的图片缩放（uploads.scaled_image）：长边 / 像素上限、EXIF 转正、透明 PNG 保留 PNG、坏图原样、缩完仍大不送。
import base64
import io

from PIL import Image

import pam.ingest.uploads as up


def _save(tmp_path, name, im, fmt, **kw):
    p = tmp_path / name
    im.save(p, format=fmt, **kw)
    st = p.stat()
    return str(p), st.st_mtime_ns, st.st_size


def _decode(b64: str) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(b64)))


def test_big_photo_scaled_to_long_side(tmp_path):
    args = _save(tmp_path, "big.jpg", Image.new("RGB", (4000, 3000), (200, 100, 50)), "JPEG")
    mime, b64 = up.scaled_image(*args, "image/jpeg")
    im = _decode(b64)
    assert mime == "image/jpeg" and max(im.size) <= up.SCALE_MAX_SIDE and im.size[0] * im.size[1] <= up.SCALE_MAX_PIXELS


def test_small_image_sent_as_is(tmp_path):
    args = _save(tmp_path, "s.png", Image.new("RGB", (40, 30)), "PNG")
    mime, b64 = up.scaled_image(*args, "image/png")
    assert mime == "image/png" and base64.b64decode(b64) == (tmp_path / "s.png").read_bytes()


def test_exif_rotation_applied(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 6  # 顺时针转 90°
    args = _save(tmp_path, "rot.jpg", Image.new("RGB", (60, 20)), "JPEG", exif=exif)
    _, b64 = up.scaled_image(*args, "image/jpeg")
    assert _decode(b64).size == (20, 60)


def test_alpha_png_stays_png(tmp_path):
    im = Image.new("RGBA", (3000, 2000), (0, 0, 0, 0))
    args = _save(tmp_path, "a.png", im, "PNG")
    mime, b64 = up.scaled_image(*args, "image/png")
    out = _decode(b64)
    assert mime == "image/png" and out.mode in ("RGBA", "LA", "P") and max(out.size) <= up.SCALE_MAX_SIDE


def test_undecodable_sent_as_is_and_oversize_dropped(tmp_path, monkeypatch):
    p = tmp_path / "bad.png"
    p.write_bytes(b"\x89PNG not really")
    st = p.stat()
    assert up.scaled_image(str(p), st.st_mtime_ns, st.st_size, "image/png") == ("image/png", base64.b64encode(p.read_bytes()).decode())
    monkeypatch.setattr(up, "SCALE_MAX_BYTES", 4)
    up.scaled_image.cache_clear()
    assert up.scaled_image(str(p), st.st_mtime_ns, st.st_size, "image/png") is None


# ---------- 送模型前按模型能力表规整（pam.image_fit）+ 视觉服务端出错时换路不重试 ----------
import httpx  # noqa: E402
import pytest  # noqa: E402

from pam.base import image_fit  # noqa: E402
from pam.conf.config import Config, Provider  # noqa: E402
from pam.model.llm import LLMClient, LLMError  # noqa: E402
from pam.model.model_errors import classify, explain  # noqa: E402

QWEN3 = image_fit.Limits(patch=32, max_pixels=1048576, max_side=1568, min_side=64, max_aspect=8.0)
VISION_DOWN = ('{"error": {"type": "server_error", "message": "the vision encoder failed to start: the vision encoder did not start: '
               '[New LWP 1] (killed by signal 9 (SIGKILL, Killed)); the next request restarts it"}}')


def _url(w, h, fmt="JPEG", mode="RGB"):
    buf = io.BytesIO()
    Image.new(mode, (w, h), (10, 20, 30, 0) if mode == "RGBA" else (10, 20, 30)).save(buf, format=fmt)
    return f"data:image/{fmt.lower()};base64," + base64.b64encode(buf.getvalue()).decode()


def _size(url):
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).size


def _ok(w, h, lim):
    assert w % lim.patch == 0 and h % lim.patch == 0, (w, h)
    assert w * h <= lim.max_pixels and max(w, h) <= lim.max_side and min(w, h) >= lim.patch
    assert max(w, h) / min(w, h) <= lim.max_aspect + 0.5


@pytest.mark.parametrize("w,h", [(450, 1000), (540, 960), (720, 1600), (1080, 2400), (1600, 720), (4000, 3000), (333, 777),
                                 (10, 10), (100, 3000), (3000, 50), (1, 1)])
def test_target_size_is_patch_multiple_within_limits(w, h):
    for lim in (QWEN3, image_fit.Limits(28, 1003520, 1568, 64, 8.0), image_fit.Limits(32, 2_000_000, 1568, 64, 8.0)):
        _, (tw, th) = image_fit.target_size(w, h, lim)
        _ok(tw, th, lim)


def test_phone_screenshot_sizes():
    assert image_fit.target_size(450, 1000, QWEN3)[1] == (448, 992)
    assert image_fit.target_size(540, 960, QWEN3)[1] == (544, 960)
    tw, th = image_fit.target_size(720, 1600, QWEN3)[1]
    assert (tw, th) == (672, 1536) and tw * th <= QWEN3.max_pixels


def test_too_thin_image_padded_not_cropped():
    (cw, ch), (tw, th) = image_fit.target_size(100, 3000, QWEN3)
    assert ch == 3000 and cw == 375 and th / tw <= 8.5


def test_fit_url_keeps_compliant_image_and_rescales_others():
    good = _url(448, 992)
    assert image_fit.fit_url(good, QWEN3) is good
    assert _size(image_fit.fit_url(_url(450, 1000), QWEN3)) == (448, 992)
    png = image_fit.fit_url(_url(450, 1000, "PNG", "RGBA"), QWEN3)
    assert png.startswith("data:image/png;") and _size(png) == (448, 992)
    assert image_fit.fit_url("data:image/png;base64,AAAA", QWEN3) == "data:image/png;base64,AAAA"
    assert image_fit.fit_url("https://example.com/a.png", QWEN3) == "https://example.com/a.png"


def test_fit_messages_does_not_touch_caller_messages():
    url = _url(450, 1000)
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": [{"type": "text", "text": "看"}, {"type": "image_url", "image_url": {"url": url}}]}]
    out = image_fit.fit_messages(msgs, QWEN3)
    assert out is not msgs and msgs[1]["content"][1]["image_url"]["url"] is url
    assert _size(out[1]["content"][1]["image_url"]["url"]) == (448, 992)
    assert image_fit.fit_messages(out, QWEN3) is out


def test_limits_from_capability_table_and_config(tmp_path):
    c = Config(data_dir=tmp_path)
    d = image_fit.limits_for(c, "some-cloud-model")
    assert (d.patch, d.max_pixels) == (32, 2_000_000)
    q = image_fit.limits_for(c, "src:abc", "Qwen3-VL-8B")
    assert (q.patch, q.max_pixels) == (32, 1048576)
    assert image_fit.limits_for(c, "qwen2.5-vl-72b").patch == 28
    c.image_limits = {"src:abc": {"patch": 14, "max_pixels": 500000, "bogus": 1, "max_side": "x"}}
    o = image_fit.limits_for(c, "src:abc", "Qwen3-VL-8B")
    assert (o.patch, o.max_pixels, o.max_side) == (14, 500000, 1568)


def test_vision_server_error_classified():
    assert classify(503, VISION_DOWN) == "vision"
    assert classify(400, "the image could not be read: the vision encoder stopped") == "vision"
    assert classify(503, "upstream busy") == "upstream"
    assert "看图" in explain(LLMError("HTTP 503: " + VISION_DOWN, 503))["message"]


def _cfg(tmp_path, fallback):
    provs = [Provider(name="local", base_url="http://127.0.0.1:9/v1", models=["m1"]),
             Provider(name="backup", base_url="http://127.0.0.1:8/v1", models=["m2"])]
    return Config(data_dir=tmp_path, max_retries=2, probe_ttl_s=0, providers=provs, models={"chat": "m1"}, fallback=fallback)


def _engine(seen):
    def h(req):
        body = req.read().decode()
        seen.append((req.url.host, req.url.port, body))
        if req.url.port == 9:
            return httpx.Response(503, text=VISION_DOWN)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "看到了"}, "finish_reason": "stop"}]})
    return h


async def test_vision_failure_switches_to_backup_without_resending_same_image(tmp_path):
    seen = []
    llm = LLMClient(_cfg(tmp_path, ["m2"]), transport=httpx.MockTransport(_engine(seen)))
    msgs = [{"role": "user", "content": [{"type": "text", "text": "看"}, {"type": "image_url", "image_url": {"url": _url(450, 1000)}}]}]
    try:
        res = await llm.chat(msgs, role="chat")
    finally:
        await llm.aclose()
    assert res.text == "看到了" and res.provider == "backup"
    assert [p for _, p, _ in seen] == [9, 8]  # 坏的那条只发一次，不带同一张图退避重试
    assert llm.down_until("local|m1") > 0


async def test_vision_failure_without_backup_fails_once_with_clear_kind(tmp_path):
    seen = []
    llm = LLMClient(_cfg(tmp_path, []), transport=httpx.MockTransport(_engine(seen)))
    try:
        with pytest.raises(LLMError) as ei:
            await llm.chat([{"role": "user", "content": "你好"}], role="chat")
    finally:
        await llm.aclose()
    assert len(seen) == 1 and ei.value.kind == "vision"
    assert "看图" in explain(ei.value)["message"]
