// 日记网页组件：无依赖，列表按月分组 + 点开看全文 + 加载更多（游标分页，每页 30，同 Today useDiary(30)）。
// 用法：<script src="diary.js"></script> AgentDiary.mount(el, { baseUrl: "/v1", agentName: "我", headers: {} })
// 需要宿主提供 GET {baseUrl}/diaries 与 GET {baseUrl}/diaries/{date}（见 agent_diary.http）。
(function () {
  const PAGE = 30;
  const T = {
    empty: (n) => `还没有日记。\n和${n === "我" ? "我" : n}聊聊，这里会记录我们的点滴。`,
    loadErr: "无法加载你的日记", notFound: "这篇日记无法使用", retry: "重试", back: "返回日记", more: "加载更多",
  };
  const utc = (d) => new Date(`${d}T00:00:00.000Z`);
  const fmt = (d, o) => utc(d).toLocaleDateString("zh-CN", { ...o, timeZone: "UTC" });
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  function mount(root, opts = {}) {
    const base = (opts.baseUrl || "/v1").replace(/\/$/, "");
    const agent = opts.agentName || "我";
    const get = (p) => fetch(base + p, { headers: opts.headers || {} }).then((r) => r.json().then((j) => ({ ok: r.ok, j })));
    const st = { items: [], cursor: "", hasMore: false, loading: false, error: false };
    root.classList.add("ad-root");

    async function load(more) {
      if (st.loading) return;
      st.loading = true; st.error = false; render();
      const q = `?limit=${PAGE}` + (more && st.cursor ? `&cursor=${encodeURIComponent(st.cursor)}` : "");
      try {
        const { ok, j } = await get("/diaries" + q);
        if (!ok) throw new Error(j.message);
        st.items = more ? st.items.concat(j.data) : j.data;
        st.cursor = j.nextCursor; st.hasMore = j.hasMore;
      } catch (e) { st.error = true; }
      st.loading = false; render();
    }

    function render() {
      if (st.error && !st.items.length) return state(T.loadErr, T.retry, () => load(false));
      if (!st.items.length) { root.innerHTML = st.loading ? `<div class="ad-state">…</div>` : `<div class="ad-state ad-pre">${esc(T.empty(agent))}</div>`; return; }
      const groups = new Map();
      for (const d of [...st.items].sort((a, b) => b.date.localeCompare(a.date))) {
        const k = fmt(d.date, { year: "numeric", month: "long" });
        if (!groups.has(k)) groups.set(k, []);
        groups.get(k).push(d);
      }
      let h = "";
      for (const [month, list] of groups) {
        h += `<h3 class="ad-month">${esc(month)}</h3><div class="ad-grid">`;
        for (const d of list) {
          h += `<button class="ad-card" data-date="${esc(d.date)}">
            <div class="ad-date"><span>${esc(fmt(d.date, { weekday: "short" }))}</span><b>${utc(d.date).getUTCDate()}</b></div>
            <div class="ad-body"><div class="ad-title">${esc(d.title || fmt(d.date, { month: "short", day: "numeric" }))}</div>
            <div class="ad-text">${esc(d.diary)}</div></div></button>`;
        }
        h += `</div>`;
      }
      if (st.hasMore) h += `<button class="ad-more" ${st.loading ? "disabled" : ""}>${st.loading ? "…" : T.more}</button>`;
      root.innerHTML = h;
      root.querySelectorAll(".ad-card").forEach((b) => (b.onclick = () => detail(b.dataset.date)));
      const m = root.querySelector(".ad-more");
      if (m) m.onclick = () => load(true);
    }

    async function detail(date) {
      let d = st.items.find((x) => x.date === date);
      if (!d) { const { ok, j } = await get("/diaries/" + date); d = ok ? j.data : null; }
      if (!d) return state(T.notFound, T.back, render);
      const title = (d.title || "").trim() || `${fmt(d.date, { year: "numeric", month: "long", day: "numeric" })} · ${fmt(d.date, { weekday: "long" })}`;
      root.innerHTML = `<button class="ad-back">← ${T.back}</button><article class="ad-detail"><h2>${esc(title)}</h2>
        <time>${esc(d.date)}</time><p class="ad-pre">${esc(d.diary)}</p></article>`;
      root.querySelector(".ad-back").onclick = render;
    }

    function state(title, action, fn) {
      root.innerHTML = `<div class="ad-state"><p>${esc(title)}</p><button class="ad-more">${esc(action)}</button></div>`;
      root.querySelector("button").onclick = fn;
    }

    load(false);
    return { reload: () => load(false), open: detail };
  }

  window.AgentDiary = { mount };
})();
