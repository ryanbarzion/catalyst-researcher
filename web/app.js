/* Catalyst Researcher — single-page app. No build step, no framework. */
(() => {
  "use strict";

  const CONFIG = window.CATALYST_CONFIG || {};
  const API = String(CONFIG.apiBase || "").replace(/\/$/, "");
  const UI_BUILD = CONFIG.build || "dev";
  const POLL_MS = 1500;

  // ------------------------------------------------------------ utilities
  const $ = (sel, root = document) => root.querySelector(sel);

  function h(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === "class") node.className = v;
        else if (k === "html") node.innerHTML = v;
        else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
        else if (k === "dataset") Object.assign(node.dataset, v);
        else if (v === true) node.setAttribute(k, "");
        else node.setAttribute(k, String(v));
      }
    }
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  const store = {
    get(key, fallback = null) {
      try { const raw = localStorage.getItem(key); return raw === null ? fallback : JSON.parse(raw); } catch { return fallback; }
    },
    set(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* ignore */ } },
    del(key) { try { localStorage.removeItem(key); } catch { /* ignore */ } },
  };

  const fmt = {
    pct(n, signed = false) {
      if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
      const v = Number(n);
      return (signed && v > 0 ? "+" : "") + v.toFixed(Math.abs(v) >= 10 ? 1 : 1) + "%";
    },
    price(n, ccy) {
      if (n === null || n === undefined) return "—";
      const v = Number(n);
      const s = v >= 1000 ? v.toLocaleString(undefined, { maximumFractionDigits: 0 }) : v.toFixed(2);
      return ccy && ccy !== "USD" ? `${s} ${ccy}` : `$${s}`;
    },
    cap(n) {
      if (!n) return "—";
      const v = Number(n);
      if (v >= 1e12) return `$${(v / 1e12).toFixed(2)}T`;
      if (v >= 1e9) return `$${(v / 1e9).toFixed(v >= 1e11 ? 0 : 1)}B`;
      if (v >= 1e6) return `$${(v / 1e6).toFixed(0)}M`;
      return `$${v.toFixed(0)}`;
    },
    date(iso) {
      if (!iso) return "—";
      const d = new Date(iso.length === 10 ? iso + "T00:00:00" : iso);
      if (Number.isNaN(d.getTime())) return iso;
      return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
    },
    time(iso) {
      if (!iso) return "—";
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return iso;
      return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
    },
    rel(iso) {
      if (!iso) return "undated";
      const t = new Date(iso).getTime();
      if (Number.isNaN(t)) return "undated";
      const s = Math.max(0, (Date.now() - t) / 1000);
      if (s < 3600) return `${Math.max(1, Math.round(s / 60))}m ago`;
      if (s < 86400) return `${Math.round(s / 3600)}h ago`;
      return `${Math.round(s / 86400)}d ago`;
    },
    ttiLabel(v) { return ({ "<1q": "under a quarter", "1-2q": "1–2 quarters", "2-4q": "2–4 quarters", ">1y": "over a year" })[v] || v || ""; },
    exposure(v) { return ({ pure_play: "pure play", major_segment: "major segment", diversified: "diversified" })[v] || v || ""; },
    resolution(v) { return ({ scheduled_event: "scheduled event", official_announcement: "official announcement", data_print: "data print", filing: "filing", price_or_index_level: "price or index level", other: "other" })[v] || v || ""; },
  };

  function toast(message, kind = "") {
    const root = $("#toasts");
    const node = h("div", { class: `toast ${kind}`, role: "status" }, message);
    root.append(node);
    requestAnimationFrame(() => node.classList.add("show"));
    setTimeout(() => { node.classList.remove("show"); setTimeout(() => node.remove(), 200); }, 4200);
  }

  // ------------------------------------------------------------ api client
  class ApiError extends Error {
    constructor(status, message) { super(message); this.status = status; }
  }

  let cachedOwner = null;
  function storageWorks() {
    try { localStorage.setItem("cr.probe", "1"); localStorage.removeItem("cr.probe"); return true; } catch { return false; }
  }
  function ownerId() {
    /* One anonymous id per browser. Without site storage there is no way to keep an id, so no header is sent
       and the server's shared "public" list is used, which at least stays consistent across reloads. */
    if (cachedOwner !== null) return cachedOwner || null;
    if (!storageWorks()) { cachedOwner = ""; return null; }
    let id = store.get("cr.owner");
    if (!id || !/^[A-Za-z0-9_-]{8,64}$/.test(id)) {
      id = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : `o${Date.now().toString(36)}${Math.random().toString(36).slice(2, 12)}`;
      store.set("cr.owner", id);
    }
    cachedOwner = id;
    return id;
  }

  function tokenHeader() {
    const token = store.get("cr.token");
    const headers = {};
    const owner = ownerId();
    if (owner) headers["X-Owner"] = owner;
    if (token) headers["X-API-Token"] = token;
    return headers;
  }

  function safeUrl(url) {
    return typeof url === "string" && /^https?:\/\//i.test(url) ? url : null;
  }

  // ------------------------------------------------------------ watchlist mirror (browser copy)
  /* The server's free-tier disk can be wiped on redeploy. Each browser keeps a copy of its own list and
     puts it back when the server has lost it. Rules: a plain read never shrinks the copy to nothing;
     deletions are recorded so a stale copy cannot bring a row back; a restore happens only when the
     server returns an empty list for this owner while the copy has rows. */
  const MIRROR_KEY = "cr.mirror";
  const DELETED_KEY = "cr.deleted";
  const MIRROR_MAX = 100;
  const itemKey = (i) => `${i.ticker}|${i.catalyst_title}`;
  let syncing = null;

  function slimItem(i, withResearch) {
    return {
      ticker: i.ticker, company_name: i.company_name, catalyst_title: i.catalyst_title, status: i.status,
      probability_pct: i.probability_pct, resolution_deadline: i.resolution_deadline, notes: i.notes,
      snapshot: i.snapshot, research: withResearch ? i.research : null, research_at: withResearch ? i.research_at : null,
      created_at: i.created_at, updated_at: i.updated_at, last_price: i.last_price, last_change_pct: i.last_change_pct, last_quote_at: i.last_quote_at,
    };
  }

  function writeMirror(items) {
    /* Try the full copy, then progressively smaller ones so a storage quota never leaves a stale copy behind. */
    const attempts = [
      () => items.slice(0, MIRROR_MAX).map((i) => slimItem(i, true)),
      () => items.slice(0, MIRROR_MAX).map((i) => slimItem(i, false)),
      () => items.slice(0, 30).map((i) => slimItem(i, false)),
    ];
    for (const build of attempts) {
      try { localStorage.setItem(MIRROR_KEY, JSON.stringify({ saved_at: new Date().toISOString(), items: build() })); state.mirrorOk = true; return true; } catch { /* try smaller */ }
    }
    state.mirrorOk = false;
    return false;
  }

  function saveMirror(items) {
    if (!Array.isArray(items) || !storageWorks()) return;
    const current = store.get(MIRROR_KEY);
    if (items.length === 0 && current?.items?.length) return; // never wipe the only copy on a plain read
    writeMirror(items);
  }

  function tombstones() {
    const raw = store.get(DELETED_KEY, {});
    const cutoff = Date.now() - 30 * 86400000;
    const live = {};
    for (const [k, t] of Object.entries(raw || {})) if (t > cutoff) live[k] = t;
    return live;
  }

  function markDeleted(item) {
    const key = itemKey(item);
    const dead = tombstones(); dead[key] = Date.now(); store.set(DELETED_KEY, dead);
    const current = store.get(MIRROR_KEY);
    if (current?.items) writeMirror(current.items.filter((i) => itemKey(i) !== key));
  }

  function applyList(items) {
    state.watchlist = items;
    state.watchKeys = new Set(items.filter((i) => i.status !== "archived").map(itemKey));
    $("#nav-watch-count").textContent = String(items.filter((i) => i.status === "watching").length || "");
    saveMirror(items);
  }

  async function fetchList() {
    return api("/watchlist?status=all&quotes=false", { timeoutMs: 20000 });
  }

  async function restoreIfReset(items) {
    /* items: the server's current list for this owner. Returns the list to use (possibly after a restore). */
    const mirror = store.get(MIRROR_KEY);
    if (items.length > 0 || !mirror?.items?.length) return items;
    const dead = tombstones();
    const candidates = mirror.items.filter((i) => i.ticker && i.catalyst_title && !dead[itemKey(i)]);
    if (!candidates.length) return items;
    try {
      const res = await api("/watchlist/import", { method: "POST", body: { exported_at: mirror.saved_at || new Date().toISOString(), items: candidates }, timeoutMs: 30000 });
      if (res?.added) toast(`Restored ${res.added} watchlist item${res.added > 1 ? "s" : ""} saved in this browser.`);
      return await fetchList();
    } catch (err) {
      toast(`Could not restore the saved watchlist: ${err.message}`, "err");
      return items;
    }
  }

  async function adoptLegacyRows(items) {
    /* First browser after the upgrade takes over rows that predate per-browser lists (one-time). */
    if (items.length || store.get("cr.claimed") || !ownerId()) return items;
    const mirror = store.get(MIRROR_KEY);
    if (mirror?.items?.length) return items;
    try {
      const res = await api("/watchlist/claim", { method: "POST", timeoutMs: 20000 });
      store.set("cr.claimed", true);
      if (res?.claimed) { toast(`Adopted ${res.claimed} existing watchlist item${res.claimed > 1 ? "s" : ""}.`); return await fetchList(); }
    } catch { /* optional */ }
    return items;
  }

  async function syncWatchlist() {
    /* Fetch the owner's list, restore it if the server lost it, and refresh the browser copy. */
    if (state.apiDown) return null;
    if (syncing) return syncing;
    syncing = (async () => {
      try {
        let items = await fetchList();
        items = await adoptLegacyRows(items);
        items = await restoreIfReset(items);
        applyList(items);
        state.synced = true;
        return items;
      } catch { return null; } finally { syncing = null; }
    })();
    return syncing;
  }

  const refreshMirror = syncWatchlist;

  async function api(path, { method = "GET", body, timeoutMs = 20000 } = {}) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    let res;
    try {
      res = await fetch(API + path, {
        method,
        headers: { "Content-Type": "application/json", ...tokenHeader() },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: ctrl.signal,
      });
    } catch (err) {
      clearTimeout(timer);
      throw new ApiError(0, err.name === "AbortError" ? "The API did not respond in time." : "Could not reach the API.");
    }
    clearTimeout(timer);
    if (res.status === 401) {
      store.del("cr.token");
      const token = window.prompt("This API requires a token (API_TOKEN on the server). Enter it once:");
      if (token) { store.set("cr.token", token.trim()); return api(path, { method, body, timeoutMs }); }
      throw new ApiError(401, "API token required.");
    }
    if (res.status === 204) return null;
    let data = null;
    const text = await res.text();
    try { data = text ? JSON.parse(text) : null; } catch { data = text; }
    if (!res.ok) {
      const detail = data && typeof data === "object" && data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : `HTTP ${res.status}`;
      throw new ApiError(res.status, detail);
    }
    return data;
  }

  // ------------------------------------------------------------ app state
  const state = {
    health: null,
    apiDown: false,
    run: null,          // latest CatalystRun
    runLoaded: false,
    expanded: store.get("cr.expanded", null),
    watchlist: null,    // cached list for count + drawer
    synced: false,      // a sync with the server completed this session
    mirrorOk: true,     // the browser copy could be written
    watchFilter: store.get("cr.watchFilter", "watching"),
    watchQuery: "",
    watchKeys: new Set(), // "TICKER|title" already watched
    jobs: {},           // pageKey -> {job, timer}
  };

  // ------------------------------------------------------------ health / wake
  let wakeTimer = null;
  async function checkHealth(silent = false) {
    const status = $("#api-status");
    const meta = $("#api-meta");
    try {
      const health = await api("/health", { timeoutMs: 6000 });
      state.health = health;
      const wasDown = state.apiDown;
      state.apiDown = false;
      status.className = "api-status " + (health.status === "ok" ? "ok" : "warn");
      meta.textContent = `${health.version || ""} · ${health.model || ""}${health.llm_mock ? " (mock)" : ""}`;
      status.title = `API ${health.version} · model ${health.model} · ${health.sec_tickers?.count || 0} SEC tickers`;
      showBanner(null);
      if (health.db && health.db.persistent === false && !storageWorks()) {
        showBanner("This browser blocks site storage, so your watchlist cannot be saved here and will be lost when the server restarts. Use Export on the Watchlist page.", "warn");
      }
      if (health.version && UI_BUILD !== "dev" && health.version !== "dev" && health.version !== UI_BUILD && !health.version.startsWith("0.0.0")) {
        meta.textContent += ` · UI ${UI_BUILD}`;
      }
      if (wasDown || !state.synced) {
        syncWatchlist().then(() => { if (wasDown) { toast("API is awake."); render(); } else if (route().name === "watchlist") render(); });
      }
      return health;
    } catch (err) {
      state.apiDown = true;
      status.className = "api-status err";
      meta.textContent = "offline";
      scheduleWake();
      return null;
    }
  }

  function scheduleWake() {
    let remaining = 8;
    clearInterval(wakeTimer);
    const tick = () => {
      showBanner(`Waking the API. Free hosting sleeps when idle, so the first request can take up to a minute. Retrying in ${remaining}s.`, "err");
      if (remaining <= 0) { clearInterval(wakeTimer); checkHealth(); return; }
      remaining -= 1;
    };
    tick();
    wakeTimer = setInterval(tick, 1000);
  }

  function showBanner(text, kind = "") {
    const banner = $("#banner");
    if (!text) { banner.hidden = true; banner.textContent = ""; return; }
    banner.hidden = false;
    banner.className = `banner ${kind}`;
    banner.textContent = text;
  }

  // ------------------------------------------------------------ jobs
  const STEP_PLANS = {
    generate: [["context", "Fetching world context"], ["predict", "Asking the model for predictions"], ["validate", "Checking claims, arithmetic, citations, and dates"], ["save", "Saving the run"]],
    beneficiaries: [["candidates", "Asking the model for exposed companies"], ["validate_tickers", "Checking tickers against NYSE and Nasdaq listings"], ["quotes", "Fetching delayed quotes"], ["save", "Saving"]],
    research: [["market", "Fetching quote, profile, and six-month history"], ["evidence", "Searching recent news for the company and the catalyst"], ["analyze", "Writing the note"], ["check", "Checking citations, dates, and wording"], ["save", "Saving"]],
  };

  function typicalSeconds(kind, key) {
    const t = store.get(`cr.timing.${kind}.${key}`);
    return t ? Math.round(t) : null;
  }
  function rememberTimings(job) {
    for (const s of job.steps || []) if (s.status === "done" && s.seconds) store.set(`cr.timing.${job.kind}.${s.key}`, s.seconds);
  }

  function renderSteps(job, kind) {
    const plan = STEP_PLANS[kind] || [];
    const seen = new Map((job?.steps || []).map((s) => [s.key, s]));
    const rows = [];
    const keys = new Set();
    for (const s of job?.steps || []) { keys.add(s.key); rows.push(s); }
    for (const [key, label] of plan) if (!keys.has(key)) rows.push({ key, label, status: "pending" });
    const list = h("div", { class: "steps" });
    for (const s of rows) {
      const typical = typicalSeconds(kind, s.key);
      const t = s.status === "pending" ? (typical ? `~${typical}s` : "") : s.seconds != null ? `${Math.round(s.seconds)}s${typical && s.status === "running" ? ` / ~${typical}s` : ""}` : "";
      list.append(h("div", { class: `step ${s.status}` },
        h("span", { class: "ico" }),
        h("span", { class: "lbl" }, s.label, s.detail ? h("span", { class: "det" }, s.detail) : null),
        h("span", { class: "t" }, t)));
    }
    void seen;
    return list;
  }

  function progressCard(job, kind, { onCancel } = {}) {
    const card = h("div", { class: "card progress fade-in" });
    card.append(renderSteps(job, kind));
    const hint = h("div", { class: "hint" },
      h("span", null, job?.status === "error" ? "" : "Model calls take one to three minutes. You can leave this page; the run keeps going."),
      onCancel ? h("button", { class: "link", type: "button", onclick: onCancel }, "Stop watching") : null);
    card.append(hint);
    return card;
  }

  async function startJob(pageKey, kind, starter, { mount, onDone, onError }) {
    let accepted;
    try {
      accepted = await starter();
    } catch (err) {
      onError?.(err);
      return;
    }
    if (accepted?.reused) toast("That run is already in progress; attached to it.");
    watchJob(pageKey, kind, accepted.job_id, { mount, onDone, onError });
  }

  function watchJob(pageKey, kind, jobId, { mount, onDone, onError }) {
    stopJob(pageKey);
    store.set(`cr.job.${pageKey}`, { job_id: jobId, kind, started_at: Date.now() });
    const entry = { jobId, kind, timer: null, stopped: false };
    state.jobs[pageKey] = entry;
    const paint = (job) => {
      if (!mount || !mount.isConnected) return;
      mount.replaceChildren(progressCard(job, kind, { onCancel: () => { stopJob(pageKey); mount.replaceChildren(); render(); } }));
    };
    paint({ status: "running", steps: [] });
    const poll = async () => {
      if (entry.stopped) return;
      let job;
      try {
        job = await api(`/jobs/${jobId}`, { timeoutMs: 10000 });
      } catch (err) {
        if (err.status === 404) { stopJob(pageKey); onError?.(new ApiError(404, "The API restarted while this ran. Start it again.")); return; }
        entry.timer = setTimeout(poll, POLL_MS * 2);
        return;
      }
      paint(job);
      if (job.status === "done") { rememberTimings(job); stopJob(pageKey); onDone?.(job.result, job); return; }
      if (job.status === "error") { stopJob(pageKey); onError?.(new ApiError(500, job.failed_step ? `${job.failed_step}: ${job.error}` : job.error || "Failed"), job); return; }
      entry.timer = setTimeout(poll, POLL_MS);
    };
    poll();
  }

  function stopJob(pageKey) {
    const entry = state.jobs[pageKey];
    if (entry) { entry.stopped = true; clearTimeout(entry.timer); delete state.jobs[pageKey]; }
    store.del(`cr.job.${pageKey}`);
  }

  function pendingJob(pageKey) {
    const saved = store.get(`cr.job.${pageKey}`);
    if (!saved) return null;
    if (Date.now() - (saved.started_at || 0) > 15 * 60 * 1000) { store.del(`cr.job.${pageKey}`); return null; }
    return saved;
  }

  // ------------------------------------------------------------ router
  function route() {
    const hash = location.hash || "#/catalysts";
    const parts = hash.replace(/^#\/?/, "").split("/");
    return { name: parts[0] || "catalysts", arg: parts[1] || null };
  }

  function setNav(name) {
    for (const a of document.querySelectorAll("#nav .tab")) a.classList.toggle("active", a.dataset.route === name);
  }

  async function render() {
    const { name, arg } = route();
    setNav(name);
    closeDrawer();
    const view = $("#view");
    if (name === "watchlist") return renderWatchlist(view);
    if (name === "research") return renderResearch(view, arg);
    return renderCatalysts(view);
  }

  function pageHead(title, lede, right) {
    return h("div", { class: "page-head" }, h("div", null, h("h1", null, title), lede ? h("p", { class: "lede" }, lede) : null), right || null);
  }

  function errorBox(err, retry) {
    return h("div", { class: "alert err fade-in" }, err?.message || String(err), retry ? [" ", h("button", { class: "link", type: "button", onclick: retry }, "Try again")] : null);
  }

  // ------------------------------------------------------------ catalysts page
  async function loadLatestRun() {
    try { state.run = await api("/catalysts/latest"); } catch { state.run = state.run || null; }
    state.runLoaded = true;
  }

  async function renderCatalysts(view) {
    if (!state.runLoaded && !state.apiDown) await loadLatestRun();
    if (route().name !== "catalysts") return;
    const focusInput = h("input", { class: "input grow", placeholder: "Optional focus, e.g. energy, rates, semiconductors, Japan", maxlength: 200, value: store.get("cr.focus", "") });
    focusInput.addEventListener("change", () => store.set("cr.focus", focusInput.value.trim()));
    const generateBtn = h("button", { class: "btn primary", type: "button" }, "Generate predictions");
    const progressMount = h("div");
    const resultsMount = h("div", { class: "stack" });

    view.replaceChildren(h("div", { class: "page fade-in" },
      pageHead("Catalysts", "Four testable claims about the next 2–12 months, inferred from the last 72 hours of news, each with a decomposed probability, cited evidence, dated signals, and US-listed companies that would feel it."),
      h("div", { class: "toolbar" }, focusInput, generateBtn),
      h("div", { class: "section" }, progressMount),
      h("div", { class: "section" }, resultsMount),
      h("p", { class: "footer-note" }, "Research only. Probabilities are model estimates checked for arithmetic and citations, not forecasts you should trade on. Quotes are delayed.")));

    const paintResults = () => {
      resultsMount.replaceChildren(...renderRun(state.run));
      $("#nav-watch-count").textContent = state.watchlist ? String(state.watchlist.filter((i) => i.status === "watching").length || "") : "";
    };
    paintResults();

    const begin = () => {
      generateBtn.disabled = true;
      resultsMount.classList.add("dim");
      startJob("catalysts", "generate", () => api("/catalysts/generate", { method: "POST", body: { focus: focusInput.value.trim() || null } }), {
        mount: progressMount,
        onDone: (result) => {
          state.run = result; generateBtn.disabled = false; resultsMount.classList.remove("dim");
          state.expanded = result?.predictions?.[0]?.id || null; store.set("cr.expanded", state.expanded);
          progressMount.replaceChildren(); paintResults();
          toast(`${result?.predictions?.length || 0} predictions generated.`);
        },
        onError: (err) => {
          generateBtn.disabled = false; resultsMount.classList.remove("dim");
          progressMount.replaceChildren(errorBox(err, begin));
        },
      });
    };
    generateBtn.addEventListener("click", begin);

    const pending = pendingJob("catalysts");
    if (pending && pending.kind === "generate") {
      generateBtn.disabled = true; resultsMount.classList.add("dim");
      watchJob("catalysts", "generate", pending.job_id, {
        mount: progressMount,
        onDone: (result) => { state.run = result; generateBtn.disabled = false; resultsMount.classList.remove("dim"); progressMount.replaceChildren(); paintResults(); },
        onError: (err) => { generateBtn.disabled = false; resultsMount.classList.remove("dim"); progressMount.replaceChildren(errorBox(err, begin)); },
      });
    }
    ensureWatchKeys();
  }

  function renderRun(run) {
    if (!run) {
      return [h("div", { class: "empty" }, h("p", null, "No predictions yet."), h("span", { class: "small" }, "Generate reads the last 72 hours of news from 26 feeds and returns four claims you can check."))];
    }
    const ctx = run.context || {};
    const failed = ctx.failed_feeds || [];
    const strip = h("div", { class: "strip" },
      h("span", null, h("span", { class: "v" }, ctx.headline_count ?? "—"), " headlines"),
      h("span", null, h("span", { class: "v" }, ctx.source_count ?? "—"), " sources"),
      h("span", { title: failed.length ? `Failed: ${failed.join(", ")}` : "All feeds responded" }, h("span", { class: "v" }, `${ctx.feeds_ok ?? "—"}/${ctx.feeds_total ?? "—"}`), " feeds"),
      h("span", null, h("span", { class: "v" }, ctx.headlines_in_prompt ?? "—"), " in prompt"),
      h("span", null, "fetched ", h("span", { class: "v" }, fmt.time(ctx.fetched_at))),
      run.model ? h("span", { class: "muted" }, run.model) : null,
      run.focus ? h("span", { class: "muted" }, `focus: ${run.focus}`) : null);
    const nodes = [strip];
    if (run.focus_note) nodes.push(h("div", { class: "alert" }, run.focus_note));
    if (!run.predictions?.length) nodes.push(h("div", { class: "empty" }, h("p", null, "The model returned no usable predictions for this run."), run.dropped?.length ? h("span", { class: "small" }, run.dropped.join(" · ")) : null));
    run.predictions?.forEach((p, i) => nodes.push(predictionCard(run, p, i)));
    if (run.dropped?.length) nodes.push(h("details", { class: "disc" }, h("summary", null, `${run.dropped.length} draft${run.dropped.length > 1 ? "s" : ""} dropped by validation`), h("div", { class: "body" }, h("ul", { class: "list small muted" }, run.dropped.map((d) => h("li", null, d))))));
    return nodes;
  }

  function sourceLink(src, label) {
    if (!src) return h("span", { class: "cite" }, label);
    const title = `${src.source || ""}${src.published ? " · " + fmt.rel(src.published) : ""}\n${src.title || ""}`;
    return safeUrl(src.url) ? h("a", { class: "cite", href: safeUrl(src.url), target: "_blank", rel: "noopener", title }, label) : h("span", { class: "cite", title }, label);
  }

  function evidenceList(points, sources, kind) {
    const map = new Map((sources || []).map((s) => [s.id, s]));
    if (!points?.length) return h("p", { class: "note" }, kind === "contrary" ? "No contrary evidence given." : "No supporting evidence cited.");
    return h("ul", { class: "list" }, points.map((pt) => h("li", null, h("span", null, pt.point, (pt.headline_ids || []).map((id) => sourceLink(map.get(id), id))))));
  }

  function signalsBlock(signals, estimate) {
    const col = (title, items) => h("div", null, h("h4", null, title),
      items?.length ? items.map((s) => h("div", { class: "sig" }, s.signal,
        h("div", { class: "meta" }, h("span", null, "check ", h("b", null, s.where_to_check)), h("span", null, "by ", h("b", null, fmt.date(s.by_when))), h("span", null, "if seen → ", h("b", null, `${s.prob_if_observed_pct}%`)))))
        : h("p", { class: "note" }, "None survived validation."));
    return h("div", { class: "signals" }, col("Confirmation", signals?.confirmation), col("Invalidation", signals?.invalidation));
  }

  function ledger(prob) {
    const rows = [];
    rows.push(h("span", { class: "pts" }, `${prob.base_rate_pct}%`), h("span", { class: "lbl" }, "Base rate", h("small", null, prob.reference_class || "reference class not named")));
    for (const a of prob.adjustments || []) rows.push(h("span", { class: "pts" }, `${a.points > 0 ? "+" : ""}${a.points}`), h("span", { class: "lbl" }, a.factor, h("small", null, a.rationale)));
    rows.push(h("span", { class: "pts total" }, `${prob.estimate_pct}%`), h("span", { class: "lbl" }, `estimate · range ${prob.range_low_pct}–${prob.range_high_pct}% · ${prob.confidence} confidence`));
    return h("div", { class: "ledger" }, rows);
  }

  function predictionCard(run, p, index) {
    const open = state.expanded === p.id;
    const card = h("article", { class: "pred fade-in" });
    const prob = p.probability || {};
    const head = h("div", { class: "pred-head", role: "button", tabindex: 0, "aria-expanded": String(open) },
      h("span", { class: "idx" }, String(index + 1).padStart(2, "0")),
      h("div", null,
        h("h3", null, p.title),
        h("div", { class: "claim" }, p.claim),
        h("div", { class: "pred-meta" },
          h("span", null, "resolves by ", fmt.date(p.resolution_deadline)),
          h("span", null, fmt.resolution(p.resolution?.type), p.resolution?.source ? ` · ${p.resolution.source}` : ""),
          h("span", null, p.already_in_headlines ? "already in headlines" : "not yet in headlines"))),
      h("div", { class: "probcol right" }, h("div", { class: "probnum" }, `${prob.estimate_pct ?? "—"}%`, h("small", null, `${prob.range_low_pct ?? ""}–${prob.range_high_pct ?? ""}`))));
    const toggle = () => { state.expanded = open ? null : p.id; store.set("cr.expanded", state.expanded); render(); };
    head.addEventListener("click", toggle);
    head.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); } });
    card.append(head);
    if (!open) return card;

    const body = h("div", { class: "pred-body" });
    body.append(h("div", { class: "section" }, h("p", null, p.thesis)));
    body.append(h("div", { class: "section" }, h("div", { class: "section-title" }, "Probability"), ledger(prob)));
    body.append(h("div", { class: "section two-col" },
      h("div", null, h("div", { class: "section-title" }, "Why it could happen"), evidenceList(p.evidence?.supporting, p.sources, "supporting")),
      h("div", null, h("div", { class: "section-title" }, "What argues against"), evidenceList(p.evidence?.contrary, p.sources, "contrary"))));
    body.append(h("div", { class: "section" }, h("div", { class: "section-title" }, "Resolution"), h("p", { class: "small" }, `${fmt.resolution(p.resolution?.type)} via ${p.resolution?.source || "unspecified"}. Counts as yes when: ${p.resolution?.threshold || "unspecified"}.`)));
    body.append(h("div", { class: "section" }, h("div", { class: "section-title" }, "Signals"), signalsBlock(p.signals, prob.estimate_pct)));
    if (p.headline_overlap && p.headline_overlap.score >= 0.2) {
      body.append(h("p", { class: "note section" }, `Closest headline in the context (${Math.round(p.headline_overlap.score * 100)}% overlap): “${p.headline_overlap.title}”`));
    }
    if (p.sources?.length) {
      body.append(h("details", { class: "disc section" }, h("summary", null, `${p.sources.length} cited headline${p.sources.length > 1 ? "s" : ""}`),
        h("div", { class: "body" }, h("ul", { class: "list small" }, p.sources.map((s) => h("li", null, h("span", { class: "mono muted" }, s.id + " "), safeUrl(s.url) ? h("a", { href: safeUrl(s.url), target: "_blank", rel: "noopener" }, s.title) : s.title, h("span", { class: "muted" }, ` · ${s.source || ""} · ${fmt.rel(s.published)}`)))))));
    }
    if (p.validation_notes?.length) {
      body.append(h("details", { class: "disc section" }, h("summary", null, `${p.validation_notes.length} server note${p.validation_notes.length > 1 ? "s" : ""}`), h("div", { class: "body" }, h("ul", { class: "list small muted" }, p.validation_notes.map((n) => h("li", null, n))))));
    }
    body.append(beneficiariesSection(run, p));
    card.append(body);
    return card;
  }

  function beneficiariesSection(run, p) {
    const section = h("div", { class: "section" });
    const mount = h("div");
    const paint = () => {
      const b = p.beneficiaries;
      if (!b) {
        const btn = h("button", { class: "btn", type: "button" }, "Find US-listed companies");
        btn.addEventListener("click", () => {
          btn.disabled = true;
          startJob(`bene.${p.id}`, "beneficiaries", () => api(`/catalysts/runs/${run.id}/predictions/${p.id}/beneficiaries`, { method: "POST" }), {
            mount,
            onDone: (result) => { p.beneficiaries = result.beneficiaries; paint(); },
            onError: (err) => { mount.replaceChildren(errorBox(err, () => { mount.replaceChildren(); paint(); })); },
          });
        });
        mount.replaceChildren(h("div", { class: "section-title" }, "Companies"), btn);
        const pending = pendingJob(`bene.${p.id}`);
        if (pending) {
          btn.disabled = true;
          watchJob(`bene.${p.id}`, "beneficiaries", pending.job_id, { mount, onDone: (result) => { p.beneficiaries = result.beneficiaries; paint(); }, onError: (err) => mount.replaceChildren(errorBox(err, () => { mount.replaceChildren(); paint(); })) });
        }
        return;
      }
      const groups = [["Benefits", b.companies.filter((c) => c.direction === "benefits")], ["Harmed", b.companies.filter((c) => c.direction !== "benefits")]];
      const nodes = [h("div", { class: "row spread" }, h("div", { class: "section-title" }, "Companies"), h("span", { class: "tiny muted mono" }, `quotes delayed · ${fmt.time(b.as_of)}`))];
      for (const [label, items] of groups) {
        if (!items.length) continue;
        nodes.push(h("div", { class: "bene-group" }, h("div", { class: "small strong" }, label), items.map((c) => companyRow(run, p, c))));
      }
      if (b.note) nodes.push(h("p", { class: "note" }, b.note));
      if (b.rejected?.length) nodes.push(h("p", { class: "note" }, `${b.rejected.length} suggestion${b.rejected.length > 1 ? "s" : ""} dropped: ${b.rejected.map((r) => `${r.ticker} (${r.reason})`).join("; ")}`));
      mount.replaceChildren(...nodes);
    };
    paint();
    section.append(mount);
    return section;
  }

  function companyRow(run, p, c) {
    const q = c.quote;
    const change = q?.change_pct;
    const key = `${c.ticker}|${p.title}`;
    const watched = state.watchKeys.has(key);
    const watchBtn = h("button", { class: "btn sm", type: "button", disabled: watched }, watched ? "Watching ✓" : "Watch");
    const researchBtn = h("button", { class: "btn sm", type: "button" }, "Research");
    const addToWatchlist = async () => {
      const body = {
        ticker: c.ticker, company_name: c.company_name, catalyst_title: p.title,
        probability_pct: p.probability?.estimate_pct || null, resolution_deadline: p.resolution_deadline,
        price_at_add: q?.price ?? null,
        snapshot: { prediction: { ...p, beneficiaries: undefined }, company: c },
      };
      const item = await api("/watchlist", { method: "POST", body });
      state.watchKeys.add(key);
      state.watchlist = null;
      refreshMirror();
      return item;
    };
    watchBtn.addEventListener("click", async () => {
      watchBtn.disabled = true;
      try { await addToWatchlist(); watchBtn.textContent = "Watching ✓"; toast(`${c.ticker} added to the watchlist.`); }
      catch (err) { watchBtn.disabled = false; toast(err.message, "err"); }
    });
    researchBtn.addEventListener("click", async () => {
      researchBtn.disabled = true;
      try { const item = await addToWatchlist(); location.hash = `#/research/${item.id}`; }
      catch (err) { researchBtn.disabled = false; toast(err.message, "err"); }
    });
    return h("div", { class: "bene" },
      h("div", null,
        h("div", { class: "l1" },
          h("span", { class: "tk" }, c.ticker),
          h("span", { class: "co" }, c.company_name, c.replaced_from ? h("span", { class: "muted tiny" }, ` (model said ${c.replaced_from})`) : null),
          q ? h("span", { class: "px" }, fmt.price(q.price, q.currency), " ", h("span", { class: change > 0 ? "up" : change < 0 ? "down" : "muted" }, fmt.pct(change, true))) : h("span", { class: "px muted", title: "No quote available" }, "—"),
          q?.market_cap ? h("span", { class: "cap" }, fmt.cap(q.market_cap)) : null,
          h("span", { class: `tag ${c.direction === "harmed" ? "harm" : ""}` }, `${c.linkage} · ${fmt.exposure(c.exposure_type)}`)),
        h("div", { class: "l2" }, c.segment ? h("span", { class: "strong" }, c.segment + ". ") : null, c.mechanism, h("span", { class: "tti" }, fmt.ttiLabel(c.time_to_impact)))),
      h("div", { class: "acts" }, watchBtn, researchBtn));
  }

  async function ensureWatchKeys() {
    if (state.watchlist) return;
    await refreshMirror();
  }

  // ------------------------------------------------------------ watchlist page
  async function renderWatchlist(view) {
    const searchInput = h("input", { class: "input", placeholder: "Search ticker, company, catalyst", value: state.watchQuery });
    const chipsMount = h("div", { class: "chips" });
    const tableMount = h("div");
    const exportBtn = h("button", { class: "btn sm quiet", type: "button" }, "Export");
    exportBtn.addEventListener("click", async () => {
      try {
        const data = await api("/watchlist/export");
        const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
        const a = h("a", { href: URL.createObjectURL(blob), download: `watchlist-${new Date().toISOString().slice(0, 10)}.json` });
        document.body.append(a); a.click(); a.remove();
      } catch (err) { toast(err.message, "err"); }
    });
    view.replaceChildren(h("div", { class: "page fade-in" },
      pageHead("Watchlist", "Companies you are tracking against a specific catalyst. Click a row for the thesis, signals, notes, and research.", exportBtn),
      h("div", { class: "toolbar" }, chipsMount, h("span", { class: "grow" }), searchInput),
      h("div", { class: "section card" }, tableMount),
      h("p", { class: "note", style: "margin-top:10px" }, !storageWorks() ? "This browser blocks site storage; use Export to keep a copy." : state.mirrorOk ? "This list is yours alone. A copy is kept in this browser and put back automatically if the server resets." : "The browser copy could not be saved (storage full); use Export to keep a copy.")));

    let items = [];
    const load = async () => {
      tableMount.replaceChildren(h("div", { class: "pad muted small" }, "Loading…"));
      try {
        items = await api(`/watchlist?status=all`, { timeoutMs: 30000 });
        if (items.length === 0 && store.get(MIRROR_KEY)?.items?.length) {
          const restored = await syncWatchlist();
          if (restored?.length) items = await api(`/watchlist?status=all`, { timeoutMs: 30000 });
        }
        applyList(items);
      } catch (err) {
        tableMount.replaceChildren(h("div", { class: "pad" }, errorBox(err, load)));
        return;
      }
      paint();
    };

    const paint = () => {
      const counts = { watching: 0, confirmed: 0, invalidated: 0, archived: 0 };
      for (const i of items) counts[i.status] = (counts[i.status] || 0) + 1;
      chipsMount.replaceChildren(...[["watching", "Watching"], ["confirmed", "Confirmed"], ["invalidated", "Invalidated"], ["archived", "Archived"], ["all", "All"]].map(([key, label]) =>
        h("button", { class: `chip ${state.watchFilter === key ? "active" : ""}`, type: "button", onclick: () => { state.watchFilter = key; store.set("cr.watchFilter", key); paint(); } }, label, h("span", { class: "count" }, key === "all" ? items.length : counts[key] || 0))));
      const q = state.watchQuery.trim().toLowerCase();
      const rows = items.filter((i) => (state.watchFilter === "all" || i.status === state.watchFilter) && (!q || `${i.ticker} ${i.company_name} ${i.catalyst_title}`.toLowerCase().includes(q)));
      if (!rows.length) {
        tableMount.replaceChildren(h("div", { class: "empty", style: "border:0" }, h("p", null, items.length ? "Nothing matches this filter." : "Your watchlist is empty."), items.length ? null : h("a", { class: "btn sm", href: "#/catalysts" }, "Find catalysts")));
        return;
      }
      const table = h("table", { class: "table" },
        h("thead", null, h("tr", null, h("th", null, "Ticker"), h("th", { class: "hide-sm" }, "Company"), h("th", null, "Catalyst"), h("th", { class: "hide-sm" }, "Deadline"), h("th", { class: "num" }, "Prob"), h("th", null, "Status"), h("th", { class: "num" }, "Price"), h("th", { class: "num hide-sm" }, "Δ day"), h("th", null))),
        h("tbody", null, rows.map((i) => {
          const q = i.quote; const px = q?.price ?? i.last_price; const ch = q?.change_pct ?? i.last_change_pct;
          const tr = h("tr", { class: "click" },
            h("td", { class: "ticker" }, i.ticker),
            h("td", { class: "hide-sm wrapcell" }, i.company_name || "—"),
            h("td", { class: "wrapcell" }, i.catalyst_title, i.research_at ? h("span", { class: "sub" }, `researched ${fmt.date(i.research_at)}`) : null),
            h("td", { class: "hide-sm mono small" }, fmt.date(i.resolution_deadline)),
            h("td", { class: "num" }, i.probability_pct != null ? `${i.probability_pct}%` : "—"),
            h("td", { class: "small" }, i.status),
            h("td", { class: "num", title: q ? `delayed · ${fmt.time(q.as_of)}` : i.last_quote_at ? `last known · ${fmt.time(i.last_quote_at)}` : "no quote" }, px != null ? fmt.price(px, q?.currency) : "—"),
            h("td", { class: `num hide-sm ${ch > 0 ? "up" : ch < 0 ? "down" : "muted"}` }, fmt.pct(ch, true)),
            h("td", { class: "actions" }, h("a", { class: "btn xs", href: `#/research/${i.id}`, onclick: (e) => e.stopPropagation() }, i.research ? "Open research" : "Research")));
          tr.addEventListener("click", () => openDrawer(i, { onChange: load }));
          return tr;
        })));
      tableMount.replaceChildren(h("div", { class: "table-wrap" }, table));
    };
    searchInput.addEventListener("input", () => { state.watchQuery = searchInput.value; paint(); });
    load();
  }

  // ------------------------------------------------------------ drawer
  function closeDrawer() {
    const root = $("#drawer-root");
    root.replaceChildren();
  }

  function openDrawer(item, { onChange } = {}) {
    const root = $("#drawer-root");
    const snap = item.snapshot || {};
    const p = snap.prediction || {};
    const c = snap.company || {};
    const backdrop = h("div", { class: "backdrop", onclick: closeDrawer });
    const drawer = h("aside", { class: "drawer", role: "dialog", "aria-label": `${item.ticker} details` });

    const statusSel = h("select", { class: "select sm" }, ["watching", "confirmed", "invalidated", "archived"].map((s) => h("option", { value: s, selected: s === item.status }, s)));
    statusSel.addEventListener("change", async () => {
      try { await api(`/watchlist/${item.id}`, { method: "PATCH", body: { status: statusSel.value } }); item.status = statusSel.value; toast(`Marked ${item.ticker} as ${statusSel.value}.`); onChange?.(); refreshMirror(); }
      catch (err) { toast(err.message, "err"); }
    });

    const notes = h("textarea", { class: "textarea", placeholder: "Notes: what you saw, what changed, what you decided." }, item.notes || "");
    const savedNote = h("span", { class: "tiny muted" });
    let lastSaved = item.notes || "";
    const saveNotes = async () => {
      if (notes.value === lastSaved) return;
      savedNote.textContent = "Saving…";
      try { await api(`/watchlist/${item.id}`, { method: "PATCH", body: { notes: notes.value } }); lastSaved = notes.value; item.notes = notes.value; savedNote.textContent = `Saved ${fmt.time(new Date().toISOString())}`; refreshMirror(); }
      catch (err) { savedNote.replaceChildren("Not saved — ", h("button", { class: "link", type: "button", onclick: saveNotes }, "retry")); }
    };
    notes.addEventListener("blur", saveNotes);

    const deleteBtn = h("button", { class: "btn sm quiet danger", type: "button" }, "Delete");
    let armed = false;
    deleteBtn.addEventListener("click", async () => {
      if (!armed) { armed = true; deleteBtn.textContent = "Delete — confirm"; setTimeout(() => { armed = false; deleteBtn.textContent = "Delete"; }, 4000); return; }
      try { await api(`/watchlist/${item.id}`, { method: "DELETE" }); markDeleted(item); toast(`${item.ticker} removed.`); closeDrawer(); onChange?.(); }
      catch (err) { toast(err.message, "err"); }
    });

    const sig = (list) => list?.length ? list.map((s) => h("div", { class: "sig" }, s.signal, h("div", { class: "meta" }, s.where_to_check ? h("span", null, "check ", h("b", null, s.where_to_check)) : null, s.by_when ? h("span", null, "by ", h("b", null, fmt.date(s.by_when))) : null, s.prob_if_observed_pct ? h("span", null, "if seen → ", h("b", null, `${s.prob_if_observed_pct}%`)) : null))) : h("p", { class: "note" }, "None recorded.");
    const research = item.research;

    drawer.append(
      h("div", { class: "drawer-head" },
        h("div", null, h("div", { class: "row" }, h("span", { class: "mono strong" }, item.ticker), h("span", { class: "muted" }, item.company_name)), h("h3", null, item.catalyst_title)),
        h("div", { class: "row" }, statusSel, h("button", { class: "btn sm quiet", type: "button", onclick: closeDrawer, "aria-label": "Close" }, "✕"))),
      h("div", { class: "drawer-body" },
        p.claim ? h("div", { class: "section quote" }, h("div", { class: "label" }, "Claim"), h("p", null, p.claim)) : null,
        h("div", { class: "section kv" },
          h("dt", null, "Probability"), h("dd", { class: "mono" }, item.probability_pct != null ? `${item.probability_pct}%` : "—"),
          h("dt", null, "Deadline"), h("dd", { class: "mono" }, fmt.date(item.resolution_deadline)),
          c.segment ? [h("dt", null, "Segment"), h("dd", null, c.segment)] : null,
          c.exposure_type ? [h("dt", null, "Exposure"), h("dd", null, `${c.linkage || ""} · ${fmt.exposure(c.exposure_type)}${c.time_to_impact ? " · " + fmt.ttiLabel(c.time_to_impact) : ""}`)] : null,
          item.last_price != null ? [h("dt", null, "Price at add"), h("dd", { class: "mono" }, fmt.price(item.last_price))] : null),
        c.mechanism ? h("div", { class: "section" }, h("div", { class: "section-title" }, "Why this company"), h("p", null, c.mechanism)) : null,
        p.thesis ? h("div", { class: "section" }, h("div", { class: "section-title" }, "Thesis"), h("p", null, p.thesis)) : null,
        h("div", { class: "section" }, h("div", { class: "section-title" }, "Confirmation signals"), sig(p.signals?.confirmation)),
        h("div", { class: "section" }, h("div", { class: "section-title" }, "Invalidation signals"), sig(p.signals?.invalidation)),
        research ? h("div", { class: "section" }, h("div", { class: "section-title" }, "Research"), h("p", null, research.summary || research.legacy_markdown?.slice(0, 400) || ""), h("p", { class: "small" }, h("a", { href: `#/research/${item.id}` }, "Open the full note →"))) : null,
        h("div", { class: "section" }, h("div", { class: "row spread" }, h("div", { class: "section-title" }, "Notes"), savedNote), notes),
        p.sources?.length ? h("details", { class: "disc section" }, h("summary", null, `${p.sources.length} sources`), h("div", { class: "body" }, h("ul", { class: "list small" }, p.sources.map((s) => h("li", null, safeUrl(s.url) ? h("a", { href: safeUrl(s.url), target: "_blank", rel: "noopener" }, s.title) : s.title, h("span", { class: "muted" }, ` · ${s.source || ""}`)))))) : null),
      h("div", { class: "drawer-foot" }, h("span", null, `added ${fmt.date(item.created_at)} · updated ${fmt.date(item.updated_at)}`), deleteBtn));

    root.replaceChildren(backdrop, drawer);
    requestAnimationFrame(() => { backdrop.classList.add("show"); drawer.classList.add("show"); });
    const onKey = (e) => { if (e.key === "Escape") { closeDrawer(); document.removeEventListener("keydown", onKey); } };
    document.addEventListener("keydown", onKey);
  }

  // ------------------------------------------------------------ research page
  async function renderResearch(view, id) {
    if (!id) {
      view.replaceChildren(h("div", { class: "page fade-in" },
        pageHead("Research", "A note on one company's exposure to one catalyst: the link to earnings, what must happen, how much is priced in, dated signals, and risks."),
        h("div", { class: "empty" }, h("p", null, "Research starts from a company on a catalyst."), h("div", { class: "row", style: "justify-content:center" }, h("a", { class: "btn sm", href: "#/catalysts" }, "Catalysts"), h("a", { class: "btn sm", href: "#/watchlist" }, "Watchlist")))));
      return;
    }
    let item;
    try { item = await api(`/watchlist/${id}`, { timeoutMs: 30000 }); }
    catch (err) { view.replaceChildren(h("div", { class: "page" }, pageHead("Research"), errorBox(err, () => render()))); return; }
    if (route().arg !== id) return;

    const runBtn = h("button", { class: "btn", type: "button" }, item.research ? "Run again" : "Run research");
    const progressMount = h("div");
    const reportMount = h("div");
    view.replaceChildren(h("div", { class: "page fade-in" },
      h("div", { class: "page-head" },
        h("div", null, h("div", { class: "row small muted" }, h("a", { href: "#/watchlist" }, "Watchlist"), h("span", null, "›"), h("span", { class: "mono" }, item.ticker), h("span", null, item.company_name)), h("h1", null, item.catalyst_title)),
        runBtn),
      h("div", { class: "section" }, progressMount),
      h("div", { class: "section" }, reportMount),
      h("p", { class: "footer-note" }, "Research only. Not a recommendation. Options-implied moves, intraday flows, and analyst revisions are outside this note's evidence; quotes are delayed.")));

    const paint = () => { reportMount.replaceChildren(item.research ? reportView(item) : h("div", { class: "empty" }, h("p", null, "No note yet."))); };
    paint();

    const begin = () => {
      runBtn.disabled = true; reportMount.classList.add("dim");
      startJob(`research.${id}`, "research", () => api(`/research/${id}`, { method: "POST" }), {
        mount: progressMount,
        onDone: (result) => { item.research = result; item.research_at = result.generated_at; runBtn.disabled = false; runBtn.textContent = "Run again"; reportMount.classList.remove("dim"); progressMount.replaceChildren(); state.watchlist = null; paint(); toast("Research note ready."); refreshMirror(); },
        onError: (err) => { runBtn.disabled = false; reportMount.classList.remove("dim"); progressMount.replaceChildren(errorBox(err, begin)); },
      });
    };
    runBtn.addEventListener("click", begin);
    const pending = pendingJob(`research.${id}`);
    if (pending) {
      runBtn.disabled = true; reportMount.classList.add("dim");
      watchJob(`research.${id}`, "research", pending.job_id, { mount: progressMount, onDone: (result) => { item.research = result; runBtn.disabled = false; reportMount.classList.remove("dim"); progressMount.replaceChildren(); paint(); }, onError: (err) => { runBtn.disabled = false; reportMount.classList.remove("dim"); progressMount.replaceChildren(errorBox(err, begin)); } });
    } else if (!item.research) {
      begin();
    }
  }

  function reportView(item) {
    const r = item.research;
    if (r.legacy_markdown) return h("div", { class: "card" }, h("div", { class: "pad" }, h("pre", { style: "white-space:pre-wrap;font-family:inherit" }, r.legacy_markdown)));
    const s = r.snapshot || {};
    const ch = s.change_pct;
    const cell = (k, v, sub) => h("div", { class: "cell" }, h("div", { class: "k" }, k), h("div", { class: "v" }, v), sub ? h("div", { class: "s" }, sub) : null);
    const srcMap = new Map((r.sources || []).map((e) => [e.id, e]));
    const cite = (ids) => (ids || []).map((id) => { const e = srcMap.get(id); return e ? h("a", { class: "cite", href: safeUrl(e.url) || "#", target: "_blank", rel: "noopener", title: `${e.source || ""} · ${e.published ? fmt.rel(e.published) : ""}\n${e.title}` }, id) : null; });
    const sig = (list) => list?.length ? list.map((x) => h("div", { class: "sig" }, x.signal, h("div", { class: "meta" }, h("span", null, "check ", h("b", null, x.where_to_check)), h("span", null, "by ", h("b", null, fmt.date(x.by_when))), h("span", null, "if seen → ", h("b", null, `${x.prob_if_observed_pct}%`))))) : h("p", { class: "note" }, "None survived validation.");

    return h("div", { class: "report fade-in" },
      h("div", { class: "snapshot" },
        cell("Price", s.price != null ? fmt.price(s.price, s.currency) : "—", ch != null ? h("span", { class: ch > 0 ? "up" : ch < 0 ? "down" : "" }, fmt.pct(ch, true) + " day") : "no quote"),
        cell("1m / 3m", `${fmt.pct(s.ret_1m, true)} / ${fmt.pct(s.ret_3m, true)}`, `vs SPY ${fmt.pct(s.rel_1m_vs_spy, true)} / ${fmt.pct(s.rel_3m_vs_spy, true)}`),
        cell("Since first headline", fmt.pct(s.ret_since_first_seen, true), s.first_seen_date ? `${fmt.date(s.first_seen_date)} · vs SPY ${fmt.pct(s.rel_since_first_seen_vs_spy, true)}` : "no dated source"),
        cell("52-week range", s.pct_of_52w_range != null ? `${Math.round(s.pct_of_52w_range)}%` : "—", "position from low"),
        cell("Market cap", fmt.cap(s.market_cap), [s.sector, s.industry].filter(Boolean).join(" · ") || ""),
        cell("Volume", s.volume_ratio_10d_vs_6m != null ? `${Number(s.volume_ratio_10d_vs_6m).toFixed(2)}×` : "—", "10d vs 6m average")),
      h("p", { class: "summary section" }, r.summary),
      h("h2", null, "Probability"),
      h("div", { class: "probflow" },
        h("div", null, h("span", { class: "big" }, `${r.catalyst_probability?.revised_pct ?? "—"}%`), h("small", null, "catalyst occurs", r.catalyst_probability?.revised_pct !== r.catalyst_probability?.carried_pct ? ` (was ${r.catalyst_probability.carried_pct}%)` : "")),
        h("span", { class: "arrow" }, "×"),
        h("div", null, h("span", { class: "big" }, `${r.company_capture?.probability_pct ?? "—"}%`), h("small", null, "company sees a material effect")),
        h("span", { class: "arrow" }, "="),
        h("div", null, h("span", { class: "big" }, `${r.joint_probability_pct ?? "—"}%`), h("small", null, "joint"))),
      r.catalyst_probability?.revision_reason ? h("p", { class: "small section" }, "Revision: ", r.catalyst_probability.revision_reason) : null,
      h("p", { class: "small", style: "margin-top:8px" }, r.company_capture?.rationale),
      h("h2", null, "Link to earnings"),
      h("div", { class: "kv" }, h("dt", null, "Segment"), h("dd", null, r.catalyst_link?.segment), h("dt", null, "Mechanism"), h("dd", null, r.catalyst_link?.mechanism), h("dt", null, "Materiality"), h("dd", null, r.catalyst_link?.materiality, h("span", { class: "muted" }, " — ", r.catalyst_link?.rationale))),
      h("h2", null, "What must happen"),
      h("ol", { class: "chain" }, (r.what_must_happen || []).map((st) => h("li", null, h("span", null, st.step, cite(st.evidence_ids)), h("span", { class: `tag ${st.status === "done" ? "" : ""}` }, st.status)))),
      h("h2", null, "Priced in"),
      h("p", null, h("span", { class: "tag" }, r.priced_in?.verdict), h("span", { class: "muted small" }, ` data prior: ${r.priced_in_prior}`)),
      h("p", { style: "margin-top:8px" }, r.priced_in?.rationale, cite(r.priced_in?.evidence_ids)),
      r.priced_in?.disagrees_with_prior_because ? h("p", { class: "small muted", style: "margin-top:6px" }, "Why it differs from the data prior: ", r.priced_in.disagrees_with_prior_because) : null,
      r.news_volume?.weeks?.length ? h("p", { class: "note", style: "margin-top:6px" }, `News volume: ${r.news_volume.total} company headlines in the last 3 weeks, ${Math.round((r.news_volume.share_mentioning_catalyst || 0) * 100)}% mentioning the catalyst.`) : null,
      h("h2", null, "Key dates"),
      r.key_dates?.length ? h("div", { class: "dates" }, r.key_dates.map((d) => [h("span", { class: "d" }, fmt.date(d.date)), h("span", null, d.event, h("span", { class: "muted" }, " — ", d.why_it_matters))])) : h("p", { class: "note" }, "None given."),
      h("h2", null, "Signals"),
      h("div", { class: "signals" }, h("div", null, h("h4", null, "Confirmation"), sig(r.signals?.confirmation)), h("div", null, h("h4", null, "Invalidation"), sig(r.signals?.invalidation))),
      h("h2", null, "Risks"),
      h("ul", { class: "list" }, (r.risks || []).map((k) => h("li", null, h("span", null, h("span", { class: "tag" }, k.severity), " ", k.risk, k.mitigant && k.mitigant !== "none" ? h("span", { class: "muted" }, ` — mitigant: ${k.mitigant}`) : null)))),
      h("h2", null, "Sources"),
      sourcesBlock(r),
      r.notes?.length ? h("details", { class: "disc section" }, h("summary", null, `${r.notes.length} server note${r.notes.length > 1 ? "s" : ""}`), h("div", { class: "body" }, h("ul", { class: "list small muted" }, r.notes.map((n) => h("li", null, n))))) : null,
      h("p", { class: "note section" }, `Generated ${fmt.date(r.generated_at)} ${fmt.time(r.generated_at)} · ${r.model || ""}`));
  }

  function sourcesBlock(r) {
    const all = r.sources || [];
    if (!all.length) return h("p", { class: "note" }, "No recent news was found; the note relies on the snapshot and general knowledge.");
    const citedIds = new Set([...(r.priced_in?.evidence_ids || []), ...(r.what_must_happen || []).flatMap((s) => s.evidence_ids || [])]);
    const cited = all.filter((e) => citedIds.has(e.id));
    const rest = all.filter((e) => !citedIds.has(e.id));
    const item = (e) => h("li", null, h("span", { class: "mono muted" }, e.id + " "), safeUrl(e.url) ? h("a", { href: safeUrl(e.url), target: "_blank", rel: "noopener" }, e.title) : e.title, h("span", { class: "muted" }, ` · ${e.source || ""} · ${e.published ? fmt.date(e.published) : "undated"}`));
    return h("div", null,
      cited.length ? h("ul", { class: "list small" }, cited.map(item)) : h("p", { class: "note" }, "The note did not cite specific items."),
      rest.length ? h("details", { class: "disc", style: "margin-top:10px" }, h("summary", null, `${rest.length} more item${rest.length > 1 ? "s" : ""} gathered (company and catalyst news, last 3–4 weeks)`), h("div", { class: "body" }, h("ul", { class: "list small" }, rest.map(item)))) : null);
  }

  // ------------------------------------------------------------ boot
  window.addEventListener("hashchange", render);
  checkHealth(true).then(() => render());
  setInterval(() => { if (!state.apiDown) checkHealth(true); }, 120000);
})();
