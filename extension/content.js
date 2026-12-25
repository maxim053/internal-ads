/* Плавающий виджет BaseWork в ЛК seller.wildberries.ru */
(function () {
  if (document.getElementById("bw-ext-root")) return;

  const isAnalyticsPage = /analyt|compare|jam|card/i.test(window.location.href);
  let expanded = isAnalyticsPage;
  let autoUpload = true;
  let presets = [];

  const root = document.createElement("div");
  root.id = "bw-ext-root";

  const fab = document.createElement("button");
  fab.type = "button";
  fab.className = "bw-ext-fab";
  fab.textContent = "BaseWork · Сравнение";

  const panel = document.createElement("div");
  panel.className = "bw-ext-panel";

  panel.innerHTML = `
    <div class="bw-ext-head">
      <strong>BaseWork · WB Сравнение</strong>
      <div style="display:flex;gap:6px;">
        <button type="button" class="bw-ext-btn" id="bwExtRefresh">Обновить</button>
        <button type="button" class="bw-ext-btn" id="bwExtMin">×</button>
      </div>
    </div>
    <div class="bw-ext-body">
      <label class="bw-ext-toggle">
        <input type="checkbox" id="bwExtAuto" checked />
        <span>Автоотправка скачанного Excel в BaseWork</span>
      </label>
      <div class="bw-ext-status" id="bwExtStatus">Готово к приёму выгрузки Excel/CSV.</div>
      <div id="bwExtOpenWrap" hidden>
        <a class="bw-ext-btn primary" id="bwExtOpenLink" href="#" target="_blank" rel="noopener noreferrer" style="width:100%;">Открыть отчёт в BaseWork ↗</a>
      </div>
      <div>
        <div style="font-size:11px;font-weight:600;color:#505e67;text-transform:uppercase;margin-bottom:6px;">Наборы артикулов</div>
        <div class="bw-ext-presets" id="bwExtPresets">
          <div style="font-size:12px;color:#505e67;">Загрузка наборов…</div>
        </div>
      </div>
      <input type="file" id="bwExtFile" accept=".xlsx,.csv,.zip" hidden />
      <button type="button" class="bw-ext-btn" id="bwExtManualBtn">Отправить файл вручную (.xlsx / .csv / .zip)</button>
    </div>
  `;

  root.append(fab, panel);
  document.documentElement.appendChild(root);

  const statusEl = panel.querySelector("#bwExtStatus");
  const openWrap = panel.querySelector("#bwExtOpenWrap");
  const openLink = panel.querySelector("#bwExtOpenLink");
  const presetsBox = panel.querySelector("#bwExtPresets");
  const autoBox = panel.querySelector("#bwExtAuto");
  const fileInput = panel.querySelector("#bwExtFile");

  function syncMode() {
    fab.hidden = expanded;
    panel.hidden = !expanded;
  }

  function setStatus(text, kind = "") {
    statusEl.textContent = text;
    statusEl.className = kind ? `bw-ext-status ${kind}` : "bw-ext-status";
  }

  function sendMessage(payload) {
    return new Promise((resolve) => {
      chrome.runtime.sendMessage(payload, (res) => {
        if (chrome.runtime.lastError) {
          resolve({ ok: false, error: chrome.runtime.lastError.message });
          return;
        }
        resolve(res || { ok: false, error: "Пустой ответ от background worker." });
      });
    });
  }

  function renderPresets() {
    presetsBox.replaceChildren();
    if (!presets.length) {
      const empty = document.createElement("div");
      empty.style.cssText = "font-size:12px;color:#505e67;";
      empty.textContent = "Сохранённых наборов пока нет. Сохраните группу в дашборде BaseWork.";
      presetsBox.appendChild(empty);
      return;
    }
    presets.forEach((p) => {
      const card = document.createElement("div");
      card.className = "bw-ext-preset";
      const meta = document.createElement("div");
      meta.className = "bw-ext-preset-meta";
      const title = document.createElement("div");
      title.textContent = p.name;
      const sub = document.createElement("small");
      sub.textContent = `${p.all_article_ids.length} арт. · наш ${p.our_article_id}`;
      meta.append(title, sub);

      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "bw-ext-btn";
      copyBtn.textContent = "Копировать";
      copyBtn.onclick = async () => {
        try {
          await navigator.clipboard.writeText(p.all_article_ids.join(", "));
          setStatus(`Артикулы набора «${p.name}» скопированы: ${p.all_article_ids.join(", ")}`, "ok");
        } catch {
          setStatus(`Артикулы: ${p.all_article_ids.join(", ")}`, "ok");
        }
      };
      card.append(meta, copyBtn);
      presetsBox.appendChild(card);
    });
  }

  async function refreshPresets() {
    const res = await sendMessage({ type: "GET_PRESETS" });
    if (res.ok) {
      presets = res.items || [];
      renderPresets();
    } else {
      presetsBox.textContent = res.error || "Нет связи с BaseWork";
    }
  }

  function detectCabinetSeller() {
    const sellerRe = /^(?:ИП|ООО|АО|ПАО|ЗАО|ОАО|ТОО|Самозанятый)\s+\S+/i;
    const headerScope = document.querySelectorAll(
      "header *, nav *, [class*='header' i] *, [class*='navbar' i] *, [class*='profile' i] *"
    );
    for (const el of headerScope) {
      if (el.closest("#bw-ext-root")) continue;
      if (el.children.length > 2) continue;
      const text = (el.textContent || "").replace(/\s+/g, " ").trim();
      if (text.length >= 5 && text.length <= 80 && sellerRe.test(text)) {
        return text;
      }
    }
    for (const el of document.querySelectorAll("button, a, span, div")) {
      if (el.closest("#bw-ext-root") || el.children.length > 2) continue;
      const rect = el.getBoundingClientRect();
      if (rect.top < 0 || rect.top > 90 || rect.width === 0) continue;
      const text = (el.textContent || "").replace(/\s+/g, " ").trim();
      if (text.length >= 5 && text.length <= 80 && sellerRe.test(text)) {
        return text;
      }
    }
    return "";
  }

  async function uploadPayload(payload) {
    setStatus(`Отправляю ${payload.filename} в BaseWork…`);
    openWrap.hidden = true;
    const sellerHint = detectCabinetSeller();
    const res = await sendMessage({ type: "UPLOAD_REPORT", ...payload, sellerHint });
    if (!res.ok) {
      setStatus(res.error || "Ошибка отправки отчёта.", "err");
      return;
    }
    openLink.href = res.openUrl;
    openLink.textContent = `Открыть отчёт #${res.report.id} в BaseWork ↗`;
    openWrap.hidden = false;
    setStatus(
      res.report.already_existed
        ? `Отчёт уже был в базе — обновлён (#${res.report.id}).`
        : `Готово: отчёт #${res.report.id} сохранён в BaseWork.`,
      "ok"
    );
  }

  function arrayBufferToBase64(buf) {
    const bytes = new Uint8Array(buf);
    const parts = [];
    for (let i = 0; i < bytes.length; i += 0x8000) {
      parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000)));
    }
    return btoa(parts.join(""));
  }

  chrome.storage.local.get(["autoUpload"], (res) => {
    autoUpload = res.autoUpload !== false;
    autoBox.checked = autoUpload;
  });

  autoBox.onchange = () => {
    autoUpload = autoBox.checked;
    chrome.storage.local.set({ autoUpload });
  };

  fab.onclick = () => { expanded = true; syncMode(); refreshPresets(); };
  panel.querySelector("#bwExtMin").onclick = () => { expanded = false; syncMode(); };
  panel.querySelector("#bwExtRefresh").onclick = refreshPresets;
  panel.querySelector("#bwExtManualBtn").onclick = () => fileInput.click();

  fileInput.onchange = async (e) => {
    const file = e.target.files?.[0];
    fileInput.value = "";
    if (!file) return;
    const buf = await file.arrayBuffer();
    await uploadPayload({
      filename: file.name,
      mimeType: file.type,
      dataBase64: arrayBufferToBase64(buf),
    });
  };

  window.addEventListener("message", async (event) => {
    if (event.origin !== window.origin) return;
    const m = event.data;
    if (!m || m.source !== "bw-wb-compare-hook" || !m.dataBase64) return;
    if (!autoUpload) return;
    expanded = true;
    syncMode();
    await uploadPayload({
      filename: m.filename,
      mimeType: m.mimeType,
      dataBase64: m.dataBase64,
    });
  });

  syncMode();
  if (expanded) refreshPresets();
})();
