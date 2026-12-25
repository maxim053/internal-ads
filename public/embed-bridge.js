/* Адаптер протокола встраивания BaseWork (embed.v1 / draft.v1 / Presence v1) с автономным локальным режимом. */
(function () {
  const confEl = document.getElementById("bwConfig");
  let conf = {
    application: "internal-ads",
    version: "0.2.0",
    contract: 1,
    issuer: "",
    shellOrigin: "",
    authRequired: false,
    path: "/overview",
    embedded: false,
  };
  try {
    if (confEl && confEl.textContent) conf = { ...conf, ...JSON.parse(confEl.textContent) };
  } catch (_) {}

  const isEmbedded = window.parent !== window;
  let channel = "";
  let attempt = "";
  let bearerToken = "";
  let expiresAtMs = 0;
  let starting = false;
  let exchanging = false;
  let booted = false;
  let stopped = false;
  let lastHeight = 0;
  let lastActivityAt = 0;
  let dirtyState = false;
  let currentPath = conf.path === "/history" ? "/history" : "/overview";
  const refreshWaiters = [];

  function expectedParentOrigin() {
    return conf.shellOrigin || conf.issuer || "";
  }

  function post(type, extra) {
    if (!isEmbedded || !channel) return;
    const targetOrigin = expectedParentOrigin();
    if (!targetOrigin) return;
    window.parent.postMessage({ v: 1, type, channel, ...(extra || {}) }, targetOrigin);
  }

  function resolveRefreshWaiters(ok) {
    const list = refreshWaiters.splice(0, refreshWaiters.length);
    list.forEach((fn) => fn(Boolean(ok)));
  }

  function getAuthHeaders() {
    return bearerToken ? { Authorization: `Bearer ${bearerToken}` } : {};
  }

  function needsAuthWait() {
    return Boolean(conf.authRequired && !bearerToken);
  }

  function applyTheme(theme) {
    if (theme === "dark") document.documentElement.setAttribute("data-theme", "dark");
    else document.documentElement.removeAttribute("data-theme");
    const lightBtn = document.getElementById("themeLight");
    const darkBtn = document.getElementById("themeDark");
    if (lightBtn && darkBtn) {
      lightBtn.setAttribute("aria-pressed", String(theme !== "dark"));
      darkBtn.setAttribute("aria-pressed", String(theme === "dark"));
    }
  }

  function notifyHeight() {
    if (!isEmbedded || !channel || stopped) return;
    const root = document.getElementById("appRoot") || document.documentElement;
    const h = Math.max(200, Math.min(6000, Math.ceil(root.getBoundingClientRect().height)));
    if (h === lastHeight) return;
    lastHeight = h;
    post("height", { height: h });
  }

  function setRoutePath(path) {
    const nextPath = path === "/history" ? "/history" : "/overview";
    currentPath = nextPath;
    conf.path = nextPath;
    if (isEmbedded && booted && !stopped && channel) {
      post("activity", { path: currentPath });
    }
  }

  function setDirty(flag) {
    const next = Boolean(flag);
    if (next === dirtyState) return;
    dirtyState = next;
    if (isEmbedded && booted && !stopped && channel) {
      post("dirty", { dirty: dirtyState });
    }
  }

  async function startHandshake(opts) {
    const background = Boolean(opts && opts.background);
    if (starting || !channel || stopped) return false;
    starting = true;
    try {
      const resp = await fetch("/basework/attempt", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ channel }),
      });
      const res = await resp.json().catch(() => ({}));
      if (!resp.ok || !res.attempt) throw new Error(res.detail || "center_unavailable");
      attempt = res.attempt;
      post("ready", { attempt: res.attempt, challenge: res.challenge, contract: 1 });
      return true;
    } catch (_) {
      if (!background || !bearerToken || Date.now() >= expiresAtMs) {
        stopped = true;
        resolveRefreshWaiters(false);
        post("error", { error: "center_unavailable" });
      }
      return false;
    } finally {
      starting = false;
    }
  }

  async function completeExchange(code) {
    if (exchanging || !attempt || !channel || stopped) return;
    exchanging = true;
    const isInitialBoot = !booted;
    try {
      const resp = await fetch("/basework/exchange", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ attempt, code, channel, contract: 1 }),
      });
      const res = await resp.json().catch(() => ({}));
      if (!resp.ok || !res.token) {
        stopped = true;
        resolveRefreshWaiters(false);
        post("error", { error: resp.status === 401 || resp.status === 403 ? "access_denied" : "center_unavailable" });
        return;
      }
      bearerToken = res.token;
      expiresAtMs = Number(res.expires || 0) * 1000;
      if (isInitialBoot) {
        if (window.BwCompareApp?.reloadData) {
          await window.BwCompareApp.reloadData();
        }
        booted = true;
        post("loaded", { version: conf.version });
        notifyHeight();
      }
      resolveRefreshWaiters(true);
    } catch (_) {
      resolveRefreshWaiters(false);
      if (isInitialBoot || !bearerToken || Date.now() >= expiresAtMs) {
        stopped = true;
        post("error", { error: "center_unavailable" });
      }
    } finally {
      exchanging = false;
    }
  }

  function refreshAuth() {
    if (!isEmbedded || !conf.authRequired || stopped || !channel) {
      return Promise.resolve(false);
    }
    return new Promise((resolve) => {
      const timer = window.setTimeout(() => {
        const idx = refreshWaiters.indexOf(done);
        if (idx >= 0) refreshWaiters.splice(idx, 1);
        resolve(false);
      }, 8000);
      function done(ok) {
        window.clearTimeout(timer);
        resolve(Boolean(ok));
      }
      refreshWaiters.push(done);
      if (!starting && !exchanging) {
        startHandshake({ background: true }).then((sent) => {
          if (!sent) resolveRefreshWaiters(false);
        });
      }
    });
  }

  function reportActivity(ev) {
    if (!ev || !ev.isTrusted || !isEmbedded || !booted || stopped || !channel) return;
    const now = Date.now();
    if (now - lastActivityAt < 25000) return;
    lastActivityAt = now;
    post("activity", { path: currentPath });
  }

  if (isEmbedded) {
    document.body.classList.add("is-embedded");
    const themeBox = document.getElementById("themeBox");
    if (themeBox) themeBox.hidden = true;
    ["pointerdown", "keydown", "wheel"].forEach((evt) => {
      window.addEventListener(evt, reportActivity, { passive: true });
    });
    // Тихое продление короткоживущего токена обмена за 25 секунд до истечения без сброса UI.
    window.setInterval(() => {
      if (!booted || stopped || !conf.authRequired || starting || exchanging || !channel) return;
      if (expiresAtMs > 0 && Date.now() > expiresAtMs - 25000) {
        void startHandshake({ background: true });
      }
    }, 5000);
  } else if (conf.authRequired && conf.shellOrigin) {
    const statusEl = document.getElementById("statusMsg");
    if (statusEl) {
      const shellUrl = `${String(conf.shellOrigin).replace(/\/+$/, "")}/apps/internal-ads${currentPath}`;
      statusEl.hidden = false;
      statusEl.className = "status-msg";
      statusEl.replaceChildren("Сервис работает внутри оболочки BaseWork. ");
      const link = document.createElement("a");
      link.href = shellUrl;
      link.textContent = "Открыть раздел в BaseWork";
      statusEl.appendChild(link);
    }
  }

  window.addEventListener("message", (ev) => {
    if (isEmbedded && ev.source !== window.parent) return;
    const expectedOrigin = expectedParentOrigin();
    if (expectedOrigin && ev.origin !== expectedOrigin) return;
    const m = ev.data;
    if (!m || typeof m !== "object" || m.v !== 1) return;

    if (m.type === "init") {
      if (typeof m.channel !== "string" || !/^[A-Za-z0-9_-]{32,64}$/.test(m.channel)) return;
      if (m.channel === channel && (starting || exchanging || attempt || booted || stopped)) {
        return;
      }
      channel = m.channel;
      attempt = "";
      booted = false;
      stopped = false;
      dirtyState = false;
      lastHeight = 0;
      currentPath = m.path === "/history" ? "/history" : "/overview";
      conf.path = currentPath;
      if (m.theme === "dark" || m.theme === "light") applyTheme(m.theme);
      if (m.path === "/history" && window.BwCompareApp?.openTab) {
        window.BwCompareApp.openTab("daily");
      }
      if (conf.authRequired) {
        void startHandshake({ background: false });
      } else {
        booted = true;
        post("loaded", { version: conf.version });
        notifyHeight();
      }
      return;
    }

    if (!channel || m.channel !== channel) return;
    if (m.type === "theme" && (m.theme === "dark" || m.theme === "light")) {
      applyTheme(m.theme);
    }
    if (m.type === "suspend") {
      bearerToken = "";
      expiresAtMs = 0;
      stopped = true;
      resolveRefreshWaiters(false);
      return;
    }
    if (m.type === "flush" && typeof m.request === "string") {
      Promise.resolve(window.BwCompareApp?.flushDraft ? window.BwCompareApp.flushDraft() : true)
        .then((ok) => post("flushed", { request: m.request, ok: Boolean(ok) }))
        .catch(() => post("flushed", { request: m.request, ok: false }));
      return;
    }
    if (m.type === "authorize" && conf.authRequired && !stopped) {
      if (m.attempt === attempt && typeof m.code === "string") {
        void completeExchange(m.code);
      }
    }
  });

  if (typeof ResizeObserver !== "undefined") {
    const root = document.getElementById("appRoot");
    if (root) new ResizeObserver(notifyHeight).observe(root);
  }

  window.BwEmbedBridge = {
    conf,
    isEmbedded,
    notifyHeight,
    applyTheme,
    getAuthHeaders,
    needsAuthWait,
    refreshAuth,
    setRoutePath,
    setDirty,
  };
})();
