/* Service Worker расширения: общение с сервером BaseWork (пресеты, загрузка отчётов, проверка связи). */
const DEFAULT_SETTINGS = {
  serverUrl: "http://127.0.0.1:8000",
  ingestToken: "",
  autoUpload: true,
};

function normalizeServerUrl(raw) {
  const val = String(raw || DEFAULT_SETTINGS.serverUrl).trim().replace(/\/+$/, "");
  return val || DEFAULT_SETTINGS.serverUrl;
}

async function getConfig() {
  const stored = await chrome.storage.local.get(["serverUrl", "ingestToken", "autoUpload", "lastUploaded"]);
  return {
    serverUrl: normalizeServerUrl(stored.serverUrl),
    ingestToken: String(stored.ingestToken || "").trim(),
    autoUpload: stored.autoUpload !== false,
    lastUploaded: stored.lastUploaded || null,
  };
}

function buildHeaders(cfg, extra = {}) {
  const headers = { ...extra };
  if (cfg.ingestToken) {
    headers["X-Ingest-Token"] = cfg.ingestToken;
  }
  return headers;
}

function base64ToUint8Array(base64) {
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

async function apiFetch(url, options, serverUrl) {
  try {
    return await fetch(url, options);
  } catch (_) {
    throw new Error(`Сервер BaseWork недоступен (${serverUrl}). Убедитесь, что контейнер web запущен.`);
  }
}

async function handleCheckHealth() {
  const cfg = await getConfig();
  const resp = await apiFetch(`${cfg.serverUrl}/health`, {
    headers: buildHeaders(cfg),
  }, cfg.serverUrl);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Ошибка проверки (${resp.status})`);
  }
  return { ok: true, ...data, serverUrl: cfg.serverUrl };
}

async function handleGetPresets() {
  const cfg = await getConfig();
  const resp = await apiFetch(`${cfg.serverUrl}/api/presets`, {
    headers: buildHeaders(cfg),
  }, cfg.serverUrl);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Ошибка загрузки наборов (${resp.status})`);
  }
  return { ok: true, items: data.items || [], serverUrl: cfg.serverUrl };
}

async function handleUploadReport(msg) {
  const cfg = await getConfig();
  if (!msg?.dataBase64) {
    throw new Error("Не передано содержимое файла.");
  }
  const bytes = base64ToUint8Array(msg.dataBase64);
  const blob = new Blob([bytes], { type: msg.mimeType || "application/octet-stream" });
  const form = new FormData();
  form.append("file", blob, msg.filename || "wb_compare.xlsx");
  if (msg.sellerHint) {
    form.append("seller_hint", String(msg.sellerHint));
  }

  const resp = await apiFetch(`${cfg.serverUrl}/api/reports/upload`, {
    method: "POST",
    headers: buildHeaders(cfg),
    body: form,
  }, cfg.serverUrl);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Ошибка загрузки отчёта (${resp.status})`);
  }

  const report = data.report;
  const openUrl = `${cfg.serverUrl}/?report=${report.id}`;
  const lastUploaded = {
    id: report.id,
    title: report.title,
    openUrl,
    alreadyExisted: Boolean(report.already_existed),
    uploadedAt: new Date().toISOString(),
  };
  await chrome.storage.local.set({ lastUploaded });
  return { ok: true, report, openUrl };
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    if (msg?.type === "CHECK_HEALTH") return handleCheckHealth();
    if (msg?.type === "GET_PRESETS") return handleGetPresets();
    if (msg?.type === "UPLOAD_REPORT") return handleUploadReport(msg);
    throw new Error("Неизвестная команда расширения.");
  })()
    .then((res) => sendResponse(res))
    .catch((err) => sendResponse({ ok: false, error: err.message || String(err) }));
  return true;
});
