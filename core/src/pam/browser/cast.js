// 本机核 CDP 画面流查看器（vnc.html 在 browser_stream.attach 回 protocol=cdp-screencast 时用它代替 noVNC RFB）。
// 接口照 vnc.html 用到的 RFB 子集：viewOnly、sendKey(keysym, code, down)、disconnect()、"connect" / "disconnect" / "framebufferupdate"（每画一帧）事件；另有 nav(kind, url)。
// 连接（/v1/browser/screencast）：收文本 {t:"meta", w, h, url, tab} 与二进制 JPEG 帧；发文本 JSON 输入——
//   mouse {e: down|up|move, x, y（0–1 画面比例）, button, clicks} / wheel {x, y, dx, dy} / key {keysym, down} / nav {kind, url}。
// 控制中（viewOnly=false）顶部出一条导航栏（后退 / 前进 / 刷新 / 地址）：headless Chromium 没有自己的地址栏。
// 触屏：点 = 单击，拖动 = 滚动，长按 = 右键。焦点留在 vnc.html 的 #kbd（画面 mousedown 不抢焦点），键盘仍走 noVNC Keyboard → sendKey。
const LONG_PRESS_MS = 600, DRAG_PX = 8, DBL_MS = 400;

export default class CastViewer extends EventTarget {
  constructor(target, sock, opts = {}) {
    super();
    this._t = target; this._s = sock; this._labels = opts.labels || {};
    this._viewOnly = true; this._w = 0; this._h = 0; this._url = "";
    this._rect = null; this._bmp = null; this._pending = null; this._decoding = false; this._closed = false;
    this._lastDown = { t: 0, x: 0, y: 0, n: 0 }; this._touch = null; this._moveQ = null;
    target.style.display = "flex"; target.style.flexDirection = "column";
    this._bar = this._toolbar();
    this._c = document.createElement("canvas");
    this._c.style.cssText = "flex:1;min-height:0;width:100%;display:block;touch-action:none;cursor:default";
    target.append(this._bar, this._c);
    this._ctx = this._c.getContext("2d");
    this._ro = new ResizeObserver(() => this._draw());
    this._ro.observe(this._c);
    sock.binaryType = "arraybuffer";
    sock.onopen = () => this.dispatchEvent(new Event("connect"));
    sock.onclose = () => { if (!this._closed) { this._closed = true; this._cleanup(); this.dispatchEvent(new Event("disconnect")); } };
    sock.onerror = () => {};
    sock.onmessage = (ev) => (typeof ev.data === "string" ? this._meta(ev.data) : this._frame(ev.data));
    if (sock.readyState === 1) queueMicrotask(() => this.dispatchEvent(new Event("connect")));
    this._bindPointer();
  }

  get viewOnly() { return this._viewOnly; }
  set viewOnly(v) { this._viewOnly = !!v; this._bar.style.display = this._viewOnly ? "none" : "flex"; this._c.style.cursor = this._viewOnly ? "default" : "crosshair"; }

  // noVNC 兼容：vnc.html 会设置这些，这里没有意义
  set scaleViewport(_) {} set qualityLevel(_) {} set compressionLevel(_) {} set focusOnClick(_) {}
  sendCredentials() {}

  sendKey(keysym, code, down) {
    if (this._viewOnly || !keysym) return;
    this._send({ t: "key", keysym, down: down === undefined ? null : !!down });
  }

  nav(kind, url) { if (!this._viewOnly) this._send({ t: "nav", kind, url }); }

  disconnect() {
    if (this._closed) return;
    this._closed = true;
    try { this._s.close(); } catch (_) {}
    this._cleanup();
    this.dispatchEvent(new Event("disconnect"));
  }

  _cleanup() { this._ro.disconnect(); this._bar.remove(); this._c.remove(); this._t.style.display = ""; }

  _send(m) { if (this._s.readyState === 1) this._s.send(JSON.stringify(m)); }

  _meta(text) {
    let m; try { m = JSON.parse(text); } catch (_) { return; }
    if (m.t !== "meta") return;
    this._w = m.w || this._w; this._h = m.h || this._h;
    if (m.url !== undefined && m.url !== this._url) { this._url = m.url; if (document.activeElement !== this._addr) this._addr.value = m.url; }
  }

  async _frame(buf) {
    this._pending = buf;
    if (this._decoding) return;
    this._decoding = true;
    try {
      while (this._pending && !this._closed) {
        const b = this._pending; this._pending = null;
        try {
          const bmp = await createImageBitmap(new Blob([b], { type: "image/jpeg" }));
          if (this._bmp) this._bmp.close();
          this._bmp = bmp;
          this._draw();
          // 和 noVNC 那边补的同名事件一样：一帧画上画布就通知 vnc.html。它以第一帧为准判 connected，等不到会在 30 s 后按 no_frame 断开画面流
          this.dispatchEvent(new Event("framebufferupdate"));
        } catch (_) { /* 坏帧跳过 */ }
      }
    } finally { this._decoding = false; }
  }

  _draw() {
    const c = this._c, dpr = devicePixelRatio || 1;
    const cw = Math.max(1, Math.round(c.clientWidth * dpr)), ch = Math.max(1, Math.round(c.clientHeight * dpr));
    if (c.width !== cw || c.height !== ch) { c.width = cw; c.height = ch; }
    const b = this._bmp;
    this._ctx.fillStyle = "#fffaf2"; this._ctx.fillRect(0, 0, cw, ch);
    if (!b) return;
    const s = Math.min(cw / b.width, ch / b.height), dw = b.width * s, dh = b.height * s, dx = (cw - dw) / 2, dy = (ch - dh) / 2;
    this._ctx.imageSmoothingQuality = "high";
    this._ctx.drawImage(b, dx, dy, dw, dh);
    this._rect = { x: dx / dpr, y: dy / dpr, w: dw / dpr, h: dh / dpr };
  }

  // 视口坐标 → 画面比例（0–1）；画面外返回 null
  _pos(e, clamp) {
    const r = this._rect; if (!r) return null;
    const b = this._c.getBoundingClientRect();
    let x = (e.clientX - b.left - r.x) / r.w, y = (e.clientY - b.top - r.y) / r.h;
    if (!clamp && (x < 0 || y < 0 || x > 1 || y > 1)) return null;
    x = Math.max(0, Math.min(1, x)); y = Math.max(0, Math.min(1, y));
    return { x, y };
  }

  _bindPointer() {
    const c = this._c;
    c.addEventListener("mousedown", (e) => e.preventDefault());  // 焦点留在 #kbd（vnc.html 在 #screen 捕获阶段已把它挪到点击处）
    c.addEventListener("contextmenu", (e) => e.preventDefault());
    c.addEventListener("pointerdown", (e) => {
      if (this._viewOnly) return;
      const p = this._pos(e, false); if (!p) return;
      if (e.pointerType === "touch") { this._touch = { id: e.pointerId, x0: e.clientX, y0: e.clientY, x: e.clientX, y: e.clientY, p, t: Date.now(), drag: false }; return; }
      c.setPointerCapture?.(e.pointerId);
      const L = this._lastDown, now = Date.now();
      L.n = now - L.t < DBL_MS && Math.abs(e.clientX - L.x) < 5 && Math.abs(e.clientY - L.y) < 5 ? Math.min(3, L.n + 1) : 1;
      Object.assign(L, { t: now, x: e.clientX, y: e.clientY });
      this._send({ t: "mouse", e: "down", ...p, button: e.button, clicks: L.n });
    });
    c.addEventListener("pointermove", (e) => {
      if (this._viewOnly) return;
      if (e.pointerType === "touch") {
        const t = this._touch; if (!t || t.id !== e.pointerId) return;
        if (!t.drag && Math.hypot(e.clientX - t.x0, e.clientY - t.y0) > DRAG_PX) t.drag = true;
        if (t.drag && this._rect) {
          const k = this._w ? this._w / this._rect.w : 1;  // 画面里的像素
          this._send({ t: "wheel", ...t.p, dx: (t.x - e.clientX) * k, dy: (t.y - e.clientY) * k });
        }
        t.x = e.clientX; t.y = e.clientY;
        return;
      }
      const p = this._pos(e, true); if (!p) return;
      if (this._moveQ) { this._moveQ = p; return; }  // 每帧最多发一次移动
      this._moveQ = p;
      requestAnimationFrame(() => { const q = this._moveQ; this._moveQ = null; if (q && !this._viewOnly) this._send({ t: "mouse", e: "move", ...q }); });
    });
    const up = (e) => {
      if (this._viewOnly) return;
      if (e.pointerType === "touch") {
        const t = this._touch; if (!t || t.id !== e.pointerId) return;
        this._touch = null;
        if (t.drag || e.type === "pointercancel") return;
        const button = Date.now() - t.t >= LONG_PRESS_MS ? 2 : 0;
        this._send({ t: "mouse", e: "down", ...t.p, button, clicks: 1 });
        this._send({ t: "mouse", e: "up", ...t.p, button, clicks: 1 });
        return;
      }
      const p = this._pos(e, true); if (!p) return;
      this._send({ t: "mouse", e: "up", ...p, button: e.button, clicks: this._lastDown.n || 1 });
    };
    c.addEventListener("pointerup", up);
    c.addEventListener("pointercancel", up);
    c.addEventListener("wheel", (e) => {
      e.preventDefault();
      if (this._viewOnly) return;
      const p = this._pos(e, true); if (!p) return;
      const k = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? (this._h || 800) : 1;
      this._send({ t: "wheel", ...p, dx: e.deltaX * k, dy: e.deltaY * k });
    }, { passive: false });
  }

  _toolbar() {
    const L = this._labels, bar = document.createElement("div");
    bar.style.cssText = "display:none;gap:.35rem;align-items:center;padding:.3rem .4rem;background:#fff0d8;flex:none";
    const btn = (text, title, fn) => {
      const b = document.createElement("button"); b.type = "button"; b.textContent = text; b.title = title || ""; b.setAttribute("aria-label", title || text);
      b.style.cssText = "padding:.2rem .6rem;min-width:2rem"; b.onclick = fn; return b;
    };
    const form = document.createElement("form");
    form.style.cssText = "flex:1;display:flex;min-width:0";
    this._addr = document.createElement("input");
    Object.assign(this._addr, { type: "text", inputMode: "url", autocomplete: "off", spellcheck: false, placeholder: L.address || "" });
    this._addr.setAttribute("aria-label", L.address || "URL");
    this._addr.style.cssText = "flex:1;min-width:0;font:inherit;padding:.25rem .5rem;border-radius:.4rem;border:1px solid #b58962;background:#fff;color:#49250f";
    form.append(this._addr);
    form.onsubmit = (e) => { e.preventDefault(); const u = this._addr.value.trim(); if (u) this.nav("goto", u); this._addr.blur(); this.dispatchEvent(new Event("navigated")); };
    bar.append(btn("←", L.back, () => this.nav("back")), btn("→", L.forward, () => this.nav("forward")), btn("⟳", L.reload, () => this.nav("reload")), form);
    return bar;
  }
}
