/* Логика popup-окна расширения BaseWork */
const serverInput = document.getElementById("serverUrlInput");
const tokenInput = document.getElementById("ingestTokenInput");
const saveCheckBtn = document.getElementById("saveCheckBtn");
const healthBadge = document.getElementById("healthBadge");
const popStatus = document.getElementById("popStatus");
const lastReportCard = document.getElementById("lastReportCard");
const lastReportLink = document.getElementById("lastReportLink");
const presetsList = document.getElementById("presetsList");
const refreshPresetsBtn = document.getElementById("refreshPresetsBtn");
const popupFileInput = document.getElementById("popupFileInput");
const popupDropZone = document.getElementById("popupDropZone");

function hasChromeRuntime() {
  return typeof chrome !== "undefined" && Boolean(chrome.runtime?.sendMessage);
}

function showStatus(text, kind = "") {
  popStatus.hidden = !text;
  popStatus.textContent = text;
  popStatus.className = kind ? `pop-status ${kind}` : "pop-status";
}

function sendBg(payload) {
  if (!hasChromeRuntime()) {
    return fallbackDirect(payload);
  }
  return new Promise((resolve) => {
    chrome.runtime.sendMessage(payload, (res) => {
      if (chrome.runtime.lastError) {
        resolve({ ok: false, error: chrome.runtime.lastError.message });
        return;
      }
      resolve(res || { ok: false, error: "Нет ответа от worker." });
    });
  });
}

async function fallbackDirect(payload) {
  const baseUrl = (serverInput.value || "http://127.0.0.1:8000").trim().replace(/\/+$/, "");
  const headers = tokenInput.value.trim() ? { "X-Ingest-Token": tokenInput.value.trim() } : {};
  try {
    if (payload.type === "CHECK_HEALTH") {
      const r = await fetch(`${baseUrl}/health`, { headers });
      const data = await r.json().catch(() => ({}));
      return r.ok ? { ok: true, ...data, serverUrl: baseUrl } : { ok: false, error: data.detail || `HTTP ${r.status}` };
    }
    if (payload.type === "GET_PRESETS") {
      const r = await fetch(`${baseUrl}/api/presets`, { headers });
      const data = await r.json().catch(() => ({}));
      return r.ok ? { ok: true, items: data.items || [], serverUrl: baseUrl } : { ok: false, error: data.detail || `HTTP ${r.status}` };
    }
    if (payload.type === "UPLOAD_REPORT") {
      const bin = atob(payload.dataBase64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const form = new FormData();
      form.append("file", new Blob([bytes], { type: payload.mimeType }), payload.filename);
      const r = await fetch(`${baseUrl}/api/reports/upload`, { method: "POST", headers, body: form });
      const data = await r.json().catch(() => ({}));
      return r.ok ? { ok: true, report: data.report, openUrl: `${baseUrl}/?report=${data.report.id}` } : { ok: false, error: data.detail || `HTTP ${r.status}` };
    }
  } catch (err) {
    return { ok: false, error: err.message };
  }
  return { ok: false, error: "Неподдерживаемая операция." };
}

function renderLastReport(last) {
  if (!last || !last.openUrl) {
    lastReportCard.hidden = true;
    return;
  }
  lastReportCard.hidden = false;
  lastReportLink.href = last.openUrl;
  lastReportLink.textContent = `Открыть #${last.id}: ${last.title} ↗`;
}

function renderPresets(items) {
  presetsList.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("div");
    empty.style.cssText = "font-size:12px;color:var(--bw-muted);";
    empty.textContent = "Наборов пока нет.";
    presetsList.appendChild(empty);
    return;
  }
  items.forEach((p) => {
    const row = document.createElement("div");
    row.className = "pop-preset-row";
    const info = document.createElement("div");
    const name = document.createElement("b");
    name.textContent = p.name;
    const sub = document.createElement("small");
    sub.textContent = `Наш: ${p.our_article_id} · всего ${p.all_article_ids.length}`;
    info.append(name, sub);

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "pop-btn sm";
    copyBtn.textContent = "Копировать";
    copyBtn.onclick = async () => {
      try {
        await navigator.clipboard.writeText(p.all_article_ids.join(", "));
        showStatus(`Скопированы артикулы: ${p.all_article_ids.join(", ")}`, "ok");
      } catch {
        showStatus(`Артикулы: ${p.all_article_ids.join(", ")}`, "ok");
      }
    };
    row.append(info, copyBtn);
    presetsList.appendChild(row);
  });
}

async function checkAndLoad() {
  healthBadge.textContent = "Проверка…";
  healthBadge.className = "pop-badge";
  const health = await sendBg({ type: "CHECK_HEALTH" });
  if (health.ok) {
    healthBadge.textContent = `Подключено (${health.version || "ok"})`;
    healthBadge.className = "pop-badge ok";
  } else {
    healthBadge.textContent = "Нет связи";
    healthBadge.className = "pop-badge err";
    showStatus(health.error || "Сервер недоступен.", "err");
  }
  const presets = await sendBg({ type: "GET_PRESETS" });
  if (presets.ok) renderPresets(presets.items || []);
}

async function sendFile(file) {
  if (!file) return;
  showStatus(`Отправляю ${file.name}…`);
  const buf = await file.arrayBuffer();
  const bytes = new Uint8Array(buf);
  const parts = [];
  for (let i = 0; i < bytes.length; i += 0x8000) {
    parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000)));
  }
  const res = await sendBg({
    type: "UPLOAD_REPORT",
    filename: file.name,
    mimeType: file.type,
    dataBase64: btoa(parts.join("")),
  });
  if (!res.ok) {
    showStatus(res.error || "Ошибка загрузки.", "err");
    return;
  }
  const last = { id: res.report.id, title: res.report.title, openUrl: res.openUrl };
  renderLastReport(last);
  showStatus(`Отчёт #${res.report.id} сохранён в BaseWork.`, "ok");
}

saveCheckBtn.onclick = async () => {
  const serverUrl = (serverInput.value || "http://127.0.0.1:8000").trim().replace(/\/+$/, "");
  const ingestToken = tokenInput.value.trim();
  if (typeof chrome !== "undefined" && chrome.storage?.local) {
    await chrome.storage.local.set({ serverUrl, ingestToken });
  }
  showStatus("");
  await checkAndLoad();
};

refreshPresetsBtn.onclick = checkAndLoad;
popupDropZone.onclick = () => popupFileInput.click();
popupFileInput.onchange = (e) => {
  const file = e.target.files?.[0];
  popupFileInput.value = "";
  sendFile(file);
};
popupDropZone.ondragover = (e) => e.preventDefault();
popupDropZone.ondrop = (e) => {
  e.preventDefault();
  sendFile(e.dataTransfer?.files?.[0]);
};

if (typeof chrome !== "undefined" && chrome.storage?.local) {
  chrome.storage.local.get(["serverUrl", "ingestToken", "lastUploaded"], (res) => {
    serverInput.value = res.serverUrl || "http://127.0.0.1:8000";
    tokenInput.value = res.ingestToken || "";
    renderLastReport(res.lastUploaded);
    checkAndLoad();
  });
} else {
  serverInput.value = "http://127.0.0.1:8000";
  checkAndLoad();
}
