/* Клиентская логика панели сравнения карточек WB и истории отчётов в PostgreSQL. */
const LOWER_IS_BETTER = new Set([
  "Среднее время доставки",
  "Средняя позиция",
  "Отмены, шт"
]);

const NO_MEDAL = new Set([
  "Минимальная цена со скидкой (по размерам), ₽",
  "Максимальная цена со скидкой (по размерам), ₽",
  "Медианная цена покупателя, ₽",
  "Видео"
]);

const PERCENT_METRICS = new Set([
  "CTR",
  "Конверсия в корзину, %",
  "Конверсия в заказ, %",
  "Процент выкупа"
]);

const METRIC_GROUPS = [
  {
    title: "Контент и карточка",
    items: ["Фотографий", "Видео", "Длина описания, симв.", "Заполнено характеристик", "Рейтинг карточки", "Рейтинг по отзывам", "Количество отзывов", "Средняя позиция"]
  },
  {
    title: "Цена",
    items: ["Минимальная цена со скидкой (по размерам), ₽", "Максимальная цена со скидкой (по размерам), ₽", "Медианная цена покупателя, ₽"]
  },
  {
    title: "Воронка",
    items: ["Показы", "Переходы в карточку, шт", "CTR", "Добавления в корзину, шт", "Конверсия в корзину, %", "Заказы, шт", "Конверсия в заказ, %", "Выкупы, шт", "Процент выкупа", "Отмены, шт"]
  },
  {
    title: "Логистика",
    items: ["Среднее время доставки"]
  }
];

const HISTORY_METRICS = [
  { key: "orders", label: "Заказы, шт", lowerBetter: false },
  { key: "clicks", label: "Переходы в карточку", lowerBetter: false },
  { key: "ctr", label: "CTR, %", lowerBetter: false },
  { key: "avg_position", label: "Средняя позиция", lowerBetter: true },
  { key: "price_median", label: "Медианная цена, ₽", lowerBetter: false },
  { key: "photo_count", label: "Фотографий", lowerBetter: false },
  { key: "reviews_count", label: "Количество отзывов", lowerBetter: false },
  { key: "wb_stock_total", label: "Остатки WB, шт", lowerBetter: false }
];

const DAILY_METRICS = [
  { key: "photo_count", label: "Фотографий", lowerBetter: false },
  { key: "desc_len", label: "Длина описания, симв.", lowerBetter: false },
  { key: "specs_filled", label: "Хар-к заполнено", lowerBetter: false },
  { key: "price_avg", label: "Ср. цена, ₽", lowerBetter: false },
  { key: "clicks", label: "Переходы в карточку", lowerBetter: false },
  { key: "orders", label: "Заказы, шт", lowerBetter: false },
  { key: "wb_stock_total", label: "Остатки WB, шт", lowerBetter: false }
];

const CHART_COLORS = [
  "var(--bw-accent)",
  "#16794c",
  "#d97706",
  "#9333ea",
  "#dc2626",
  "#0891b2"
];

let REPORTS = [];
let PRODUCTS = [];
let OUR_BRANDS = [];
let PRESETS = [];
let CURRENT_REPORT = null;
let BASELINE_REPORT = null;
let DATA = null;
let HISTORY_POINTS = [];
let DAILY_POINTS = [];
let ourId = "";
let selectedProductId = "";
let visibleIds = new Set();
let mode = "values";
let activeTab = "compare";
let dailyMode = "reports";
let historyMetric = "orders";
let dailyMetric = "photo_count";
let historyArtFilter = "";
let qSort = { key: "freq", dir: -1 };
let wSort = { key: "stock", dir: -1 };
let modalState = { artId: "", slot: 1, max: 1 };
let CURRENT_REVIEW = null;
let reviewReqSeq = 0;
let reviewRoleProfile = "content_ads";
let reviewAnalysisMode = "auto";
let reviewBenchmarkMode = "peer_avg";
let reviewBaselineId = null;
let reviewQueryMode = "auto";
let reviewQueryFilter = "all";
let reviewQuerySearch = "";
let showExcludedQueries = false;
let contextFormOpen = false;
let reviewContextDirty = false;

function markReviewContextDirty(flag) {
  reviewContextDirty = Boolean(flag);
  window.BwEmbedBridge?.setDirty?.(reviewContextDirty);
}

const fmt = (n) => (n == null || Number.isNaN(Number(n)))
  ? "—"
  : Number.isInteger(Number(n))
    ? Number(n).toLocaleString("ru-RU")
    : Number(n).toLocaleString("ru-RU", { maximumFractionDigits: 2 });

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
}[c]));

function setStatus(text, isError = false) {
  const el = document.getElementById("statusMsg");
  if (!text) {
    el.hidden = true;
    el.textContent = "";
    el.className = "status-msg";
    return;
  }
  el.hidden = false;
  el.textContent = text;
  el.className = isError ? "status-msg error" : "status-msg";
}

function formatDateRu(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric" });
}

function cardThumbUrl(card, artId, slot = 1, size = "c516x688") {
  if (!card || !card.basket) return "";
  return `https://basket-${card.basket}.wbbasket.ru/vol${card.vol}/part${card.part}/${artId}/images/${size}/${slot}.webp`;
}

// Наш товар всегда закрепляем первым слева независимо от порядка колонок в выгрузке WB.
function getOrderedArticles(onlyVisible = false) {
  const list = (DATA?.articles || []).filter((a) => !onlyVisible || visibleIds.has(a.id));
  if (!ourId) return list;
  const our = list.find((a) => a.id === ourId);
  if (!our) return list;
  return [our, ...list.filter((a) => a.id !== ourId)];
}

function formatDurationHours(hours) {
  const total = Math.round(Math.abs(hours));
  const d = Math.floor(total / 24);
  const h = total % 24;
  return d > 0 ? `${d}д ${h}ч` : `${h}ч`;
}

function roundSmart(val) {
  const sign = val < 0 ? -1 : 1;
  const abs = Math.abs(val);
  if (abs >= 100) return sign * Math.round(abs);
  if (abs >= 10) return sign * (Math.round(abs * 10) / 10);
  return sign * (Math.round(abs * 100) / 100);
}

function computePeerAverage(metric, visArticles) {
  const peers = visArticles.filter((a) => a.id !== ourId);
  const vals = peers.map((a) => metric.cur?.[a.id]).filter((v) => v != null && !Number.isNaN(Number(v))).map(Number);
  if (metric.name === "Видео") {
    const yes = vals.filter((v) => v === 1).length;
    return { avg: vals.length ? yes / vals.length : null, yes, total: vals.length };
  }
  if (!vals.length) return { avg: null, total: 0 };
  const sum = vals.reduce((acc, v) => acc + v, 0);
  return { avg: sum / vals.length, total: vals.length };
}

function formatAvgDisplay(metricName, stats) {
  if (metricName === "Видео") {
    return stats.total ? `${Math.round((stats.yes / stats.total) * 100)}% <span class="muted">(${stats.yes}/${stats.total})</span>` : "—";
  }
  if (stats.avg == null) return "—";
  if (metricName === "Среднее время доставки") return formatDurationHours(stats.avg);
  if (PERCENT_METRICS.has(metricName)) return `${fmt(roundSmart(stats.avg))}%`;
  if (metricName.includes("₽")) return `${fmt(Math.round(stats.avg))} ₽`;
  return fmt(roundSmart(stats.avg));
}

function formatDeltaVsAvg(metricName, ourVal, avgVal) {
  if (ourVal == null || avgVal == null || metricName === "Видео") return "";
  if (metricName === "Среднее время доставки") {
    const dh = Math.round(ourVal) - Math.round(avgVal);
    const cls = dh < 0 ? "good" : dh > 0 ? "bad" : "muted";
    const txt = dh === 0 ? "0 к ср." : `${dh > 0 ? "+" : "−"}${formatDurationHours(dh)} к ср.`;
    return `<div class="sub-val ${cls}">${txt}</div>`;
  }
  // Считаем отображаемую разницу от округлённого среднего, чтобы «наше − среднее» в таблице сходилось точно.
  const displayedAvg = metricName.includes("₽") ? Math.round(avgVal) : roundSmart(avgVal);
  const rawDiff = ourVal - avgVal;
  const dRound = Math.round((ourVal - displayedAvg) * 100) / 100;
  if (dRound === 0) return `<div class="sub-val muted">0 к ср.</div>`;
  const cls = NO_MEDAL.has(metricName)
    ? "muted"
    : ((LOWER_IS_BETTER.has(metricName) ? rawDiff < 0 : rawDiff > 0) ? "good" : "bad");
  const sign = dRound > 0 ? "+" : "−";
  const absTxt = fmt(Math.abs(dRound));
  if (PERCENT_METRICS.has(metricName)) {
    return `<div class="sub-val ${cls}">${sign}${absTxt} п.п. к ср.</div>`;
  }
  const unit = metricName.includes("₽") ? " ₽" : "";
  const pctTxt = avgVal !== 0 ? ` (${rawDiff > 0 ? "+" : "−"}${Math.round(Math.abs(rawDiff / avgVal) * 100)}%)` : "";
  return `<div class="sub-val ${cls}">${sign}${absTxt}${unit}${pctTxt} к ср.</div>`;
}

function wbPhotoUrl(artId, slot = 1, size = "c516x688") {
  return cardThumbUrl((DATA?.cards || {})[artId], artId, slot, size);
}

async function copyTextToClipboard(text) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch (_) {}
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.left = "-9999px";
  ta.style.top = "0";
  document.body.appendChild(ta);
  ta.select();
  const ok = Boolean(document.execCommand && document.execCommand("copy"));
  document.body.removeChild(ta);
  if (!ok) throw new Error("copy_failed");
}

async function apiJson(url, options = {}, _retried = false) {
  const authHeaders = window.BwEmbedBridge?.getAuthHeaders?.() || {};
  const mergedHeaders = { ...authHeaders, ...(options.headers || {}) };
  const resp = await fetch(url, { ...options, headers: mergedHeaders });
  if (resp.status === 401 && !_retried && window.BwEmbedBridge?.isEmbedded && window.BwEmbedBridge?.conf?.authRequired) {
    const refreshed = await window.BwEmbedBridge.refreshAuth?.();
    if (refreshed) return apiJson(url, options, true);
  }
  const body = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(body.detail || `Ошибка сервера (${resp.status})`);
  }
  return body;
}

function renderPresetSelect() {
  const pSel = document.getElementById("presetSelect");
  const saveBtn = document.getElementById("savePresetBtn");
  saveBtn.disabled = !(DATA && DATA.articles?.length);
  if (!PRESETS.length) {
    pSel.hidden = true;
    pSel.innerHTML = "";
    return;
  }
  pSel.hidden = false;
  const cur = pSel.value;
  pSel.innerHTML = `<option value="">Наборы (${PRESETS.length})…</option>` + PRESETS.map((p) =>
    `<option value="${p.id}">${esc(p.name)} (${p.all_article_ids.length})</option>`
  ).join("");
  if (cur && PRESETS.some((p) => String(p.id) === cur)) pSel.value = cur;
}

function getBaselineCandidates(targetOurId = ourId) {
  return REPORTS.filter((r) => {
    if (CURRENT_REPORT && r.id === CURRENT_REPORT.id) return false;
    if (!targetOurId) return true;
    if (String(r.our_article_id) === targetOurId) return true;
    return (r.articles || []).some((a) => String(a.id) === targetOurId);
  });
}

function renderOurBrandsBox() {
  const box = document.getElementById("ourBrandsBox");
  if (!box) return;
  const tagsHtml = OUR_BRANDS.map((b) => `
    <span class="brand-tag" title="Определяется автоматически в новых и старых выгрузках${b.supplier_id ? ` (ID поставщика: ${b.supplier_id})` : ""}">
      <span>${esc(b.brand_name)}</span>
      <button type="button" class="brand-tag-del" data-del-brand="${esc(b.brand_key)}" title="Убрать бренд из списка своих">×</button>
    </span>
  `).join("");
  box.innerHTML = `<span class="history-label">Наши бренды / ИП:</span>${tagsHtml}<button type="button" class="bw-btn sm" id="addBrandBtn">+ Бренд / ИП</button>`;

  const addBtn = document.getElementById("addBrandBtn");
  if (addBtn) {
    addBtn.onclick = async () => {
      const raw = window.prompt("Введите название нашего бренда или фамилию ИП / название ООО (как на WB):");
      if (!raw || !raw.trim()) return;
      try {
        const res = await apiJson("/api/brands", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ brand: raw.trim() })
        });
        selectedProductId = "";
        await bootstrapFromServer(CURRENT_REPORT?.id || null);
        setStatus(`Бренд «${res.brand.brand_name}» сохранён; пересчитано отчётов: ${res.reconciled_reports}.`);
      } catch (err) {
        setStatus(err.message, true);
      }
    };
  }

  box.querySelectorAll("[data-del-brand]").forEach((btn) => {
    btn.onclick = async () => {
      const key = btn.dataset.delBrand;
      if (!key) return;
      try {
        await apiJson(`/api/brands/${encodeURIComponent(key)}`, { method: "DELETE" });
        const brRes = await apiJson("/api/brands").catch(() => ({ items: [] }));
        OUR_BRANDS = brRes.items || [];
        renderOurBrandsBox();
      } catch (err) {
        setStatus(err.message, true);
      }
    };
  });
}

function renderProductsBar() {
  const wrap = document.getElementById("productsBarWrap");
  const bar = document.getElementById("productsBar");
  renderOurBrandsBox();
  if (!REPORTS.length && !OUR_BRANDS.length && !PRODUCTS.length) {
    wrap.hidden = true;
    bar.innerHTML = "";
    return;
  }
  wrap.hidden = false;
  if (!PRODUCTS.length) {
    bar.innerHTML = REPORTS.length
      ? `<span class="muted" style="font-size:12px;">Отметьте бренд выше или 2× кликом по карточке ниже</span>`
      : "";
    return;
  }

  const pillsHtml = PRODUCTS.map((p) => {
    const isActive = selectedProductId === p.id;
    const thumb = cardThumbUrl(p, p.id, 1, "c246x328");
    const imgHtml = thumb ? `<img class="thumb-sm" src="${thumb}" alt="" loading="lazy" />` : "";
    let deltaHtml = "";
    if (p.orders_delta != null && p.orders_delta !== 0) {
      const cls = p.orders_delta > 0 ? "good" : "bad";
      deltaHtml = `<span class="product-delta ${cls}">${p.orders_delta > 0 ? "+" : ""}${fmt(p.orders_delta)} зак.</span>`;
    }
    const shortTitle = esc(p.brand || p.id) + (p.name ? ` · ${esc(p.name)}` : "");
    return `
      <button type="button" class="product-pill ${isActive ? "active" : ""}" data-product-id="${esc(p.id)}" title="${esc(p.name || p.id)} (${esc(p.latest_period_label || p.latest_report_date)})">
        ${imgHtml}
        <span class="product-pill-body">
          <span class="product-pill-title">${shortTitle}</span>
          <span class="product-pill-meta">Арт. ${esc(p.id)} · ${p.reports_count} выгр.${deltaHtml}</span>
        </span>
      </button>
    `;
  }).join("");

  const allActive = selectedProductId === "__all__";
  bar.innerHTML = pillsHtml + `
    <button type="button" class="product-pill product-pill-all ${allActive ? "active" : ""}" data-product-id="__all__">
      <span>Все отчёты (${REPORTS.length})</span>
    </button>
  `;

  bar.querySelectorAll("[data-product-id]").forEach((btn) => {
    btn.onclick = async () => {
      const pid = btn.dataset.productId;
      if (pid === "__all__") {
        selectedProductId = "__all__";
        renderAll();
        return;
      }
      const prod = PRODUCTS.find((x) => x.id === pid);
      if (!prod) return;
      selectedProductId = pid;
      setStatus("");
      try {
        if (
          CURRENT_REPORT &&
          Number(CURRENT_REPORT.id) === Number(prod.latest_report_id) &&
          (DATA?.articles || []).some((a) => a.id === pid)
        ) {
          if (ourId !== pid) {
            ourId = pid;
            visibleIds.add(pid);
            const others = getBaselineCandidates(ourId);
            BASELINE_REPORT = others.length ? await apiJson(`/api/reports/${others[0].id}`) : null;
          }
          renderAll();
        } else {
          await openReport(prod.latest_report_id, true, pid);
        }
      } catch (err) {
        setStatus(err.message, true);
      }
    };
  });
}

function renderHistoryBar() {
  renderProductsBar();
  const sel = document.getElementById("reportSelect");
  const selLabel = document.getElementById("reportSelectLabel");
  const delBtn = document.getElementById("deleteReportBtn");
  const refBtn = document.getElementById("refreshCardsBtn");
  const meta = document.getElementById("historyMeta");

  if (!REPORTS.length) {
    selLabel.textContent = "Выгрузки товара:";
    sel.innerHTML = `<option value="">Нет сохранённых отчётов</option>`;
    sel.disabled = true;
    delBtn.disabled = true;
    refBtn.disabled = true;
    meta.textContent = "PostgreSQL · 0 отчётов";
    renderBaselineSelect();
    renderPresetSelect();
    return;
  }

  const isFilteredByProduct = Boolean(selectedProductId && selectedProductId !== "__all__");
  const shownReports = isFilteredByProduct
    ? REPORTS.filter((r) => String(r.our_article_id) === selectedProductId || (r.articles || []).some((a) => String(a.id) === selectedProductId))
    : REPORTS;
  selLabel.textContent = isFilteredByProduct
    ? `Выгрузки товара (${shownReports.length}):`
    : `Все отчёты (${shownReports.length}):`;

  sel.disabled = !shownReports.length;
  delBtn.disabled = !CURRENT_REPORT;
  refBtn.disabled = !CURRENT_REPORT;

  const listToRender = shownReports.length ? shownReports : REPORTS;
  sel.innerHTML = listToRender.map((r) => {
    const label = `${r.title} [${String(r.source_format || "").toUpperCase()}]`;
    return `<option value="${r.id}">${esc(label)}</option>`;
  }).join("");
  if (CURRENT_REPORT && listToRender.some((r) => r.id === CURRENT_REPORT.id)) {
    sel.value = String(CURRENT_REPORT.id);
  }

  meta.textContent = CURRENT_REPORT
    ? `Сохранено отчётов: ${REPORTS.length} · Загружен ${formatDateRu(CURRENT_REPORT.created_at)} (${CURRENT_REPORT.source_filename})`
    : `Сохранено отчётов: ${REPORTS.length}`;

  renderBaselineSelect();
  renderPresetSelect();
}

function renderBaselineSelect() {
  const baseSel = document.getElementById("baselineSelect");
  const others = getBaselineCandidates(ourId);
  const show = mode === "baseline";
  baseSel.hidden = !show;

  if (!others.length) {
    baseSel.innerHTML = `<option value="">Нет прошлых выгрузок товара ${esc(ourId)}</option>`;
    baseSel.disabled = true;
    return;
  }

  baseSel.disabled = false;
  const prevVal = baseSel.value;
  baseSel.innerHTML = others.map((r) =>
    `<option value="${r.id}">${esc(r.title)} (${formatDateRu(r.report_date)})</option>`
  ).join("");

  if (BASELINE_REPORT && others.some((r) => r.id === BASELINE_REPORT.id)) {
    baseSel.value = String(BASELINE_REPORT.id);
  } else if (prevVal && others.some((r) => String(r.id) === prevVal)) {
    baseSel.value = prevVal;
  }
}

async function ensureBaselineLoaded() {
  if (mode !== "baseline") return;
  const baseSel = document.getElementById("baselineSelect");
  const targetId = Number(baseSel.value);
  if (!targetId) {
    BASELINE_REPORT = null;
    renderCompareTable();
    return;
  }
  if (BASELINE_REPORT && BASELINE_REPORT.id === targetId) {
    renderCompareTable();
    return;
  }
  try {
    BASELINE_REPORT = await apiJson(`/api/reports/${targetId}`);
    renderCompareTable();
  } catch (err) {
    setStatus(err.message, true);
  }
}

function getSpecStats() {
  const vis = getOrderedArticles(true);
  const cards = DATA.cards || {};
  const allNames = [];
  const seen = new Set();
  const byArt = {};

  vis.forEach((a) => {
    const map = {};
    ((cards[a.id] && cards[a.id].options) || []).forEach((o) => {
      if (!seen.has(o.name)) { seen.add(o.name); allNames.push(o.name); }
      map[o.name] = o.value;
    });
    byArt[a.id] = map;
  });

  const gapsForOur = allNames.filter((name) => {
    const hasOur = Boolean((byArt[ourId] || {})[name]);
    const hasComp = vis.some((a) => a.id !== ourId && Boolean((byArt[a.id] || {})[name]));
    return !hasOur && hasComp;
  });
  return { allNames, byArt, gapsForOur };
}

function getRank(metricName, valsByArt) {
  if (NO_MEDAL.has(metricName)) return { ranks: {}, maxRank: 0 };
  const entries = Object.entries(valsByArt).filter(([, v]) => v !== null && v !== undefined);
  if (entries.length < 2) return { ranks: {}, maxRank: 0 };
  const asc = LOWER_IS_BETTER.has(metricName);
  const uniq = [...new Set(entries.map(([, v]) => v))].sort((a, b) => asc ? a - b : b - a);
  if (uniq.length < 2) return { ranks: {}, maxRank: 0 };
  const ranks = {};
  entries.forEach(([art, v]) => { ranks[art] = uniq.indexOf(v) + 1; });
  return { ranks, maxRank: uniq.length };
}

function renderHeader() {
  if (!DATA || !DATA.articles.length) return;
  const our = DATA.articles.find((a) => a.id === ourId) || DATA.articles[0];
  const compCount = Math.max(0, DATA.articles.length - 1);
  const cards = DATA.cards || {};
  const maxPhotos = Math.max(0, ...DATA.articles.map((a) => (cards[a.id] && cards[a.id].photo_count) || 0));
  const { gapsForOur } = getSpecStats();

  document.getElementById("mainTitle").textContent = `${our.brand || our.id} против ${compCount} конкурентов`;
  document.getElementById("mainSub").textContent =
    `${our.name} · ${our.subject || our.category || "WB"} · ${DATA.meta.period || "—"}` +
    (DATA.meta.prev_period ? ` (пред. ${DATA.meta.prev_period})` : "");

  const uniqueDates = dailyMode === "auto"
    ? new Set(DAILY_POINTS.map((p) => p.metric_date))
    : new Set(HISTORY_POINTS.map((p) => p.report_id));
  document.getElementById("dCount").textContent = uniqueDates.size;
  document.getElementById("qCount").textContent = DATA.queries.length;
  document.getElementById("pCount").textContent = maxPhotos;
  document.getElementById("sCount").textContent = gapsForOur.length;
  document.getElementById("wCount").textContent = DATA.warehouses.length;

  const chips = document.getElementById("articleChips");
  chips.innerHTML = "";
  getOrderedArticles(false).forEach((a) => {
    const isOur = a.id === ourId;
    const el = document.createElement("div");
    el.role = "button";
    el.tabIndex = 0;
    el.className = `chip ${isOur ? "our" : ""} ${visibleIds.has(a.id) ? "" : "off"}`;
    const thumb = wbPhotoUrl(a.id, 1, "c246x328");
    const imgHtml = thumb ? `<img class="thumb-sm" src="${thumb}" alt="" loading="lazy" />` : "";
    const starHtml = isOur
      ? ""
      : `<button type="button" class="chip-make-our" title="Назначить ${esc(a.brand || a.id)} (${esc(a.id)}) нашим товаром">☆</button>`;
    el.innerHTML = `${imgHtml}<span><b>${esc(a.brand || a.id)}</b> ${esc(a.id)}${isOur ? " · НАШ" : ""}</span>${starHtml}`;
    el.title = `Создана: ${a.created || "—"} | Продвижение: ${a.promo || "—"}\nКлик — скрыть/показать в сравнении`;
    const toggleVisible = () => {
      if (visibleIds.has(a.id)) {
        if (visibleIds.size > 1 && a.id !== ourId) visibleIds.delete(a.id);
      } else {
        visibleIds.add(a.id);
      }
      renderAll();
      loadAndRenderReview();
    };
    el.onclick = toggleVisible;
    el.onkeydown = (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        toggleVisible();
      }
    };
    const makeOurBtn = el.querySelector(".chip-make-our");
    if (makeOurBtn) {
      makeOurBtn.onclick = async (e) => {
        e.stopPropagation();
        if (!window.confirm(`Назначить «${a.brand || a.id} (${a.id})» нашим товаром в этом отчёте?`)) return;
        ourId = a.id;
        visibleIds.add(a.id);
        if (selectedProductId !== "__all__") selectedProductId = a.id;
        if (CURRENT_REPORT) {
          try {
            await apiJson(`/api/reports/${CURRENT_REPORT.id}`, {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ our_article_id: Number(a.id) })
            });
            const [listRes, prodRes] = await Promise.all([
              apiJson("/api/reports?limit=200"),
              apiJson("/api/products").catch(() => ({ items: PRODUCTS }))
            ]);
            REPORTS = listRes.items || REPORTS;
            PRODUCTS = prodRes.items || PRODUCTS;
            const others = getBaselineCandidates(ourId);
            if (!others.length) {
              BASELINE_REPORT = null;
            } else if (!BASELINE_REPORT || !others.some((r) => r.id === BASELINE_REPORT.id)) {
              BASELINE_REPORT = await apiJson(`/api/reports/${others[0].id}`);
            }
          } catch (err) {
            setStatus(`Артикул переключён локально, но не сохранён в базе: ${err.message}`, true);
          }
        }
        renderAll();
        loadAndRenderReview();
      };
    }
    chips.appendChild(el);
  });

  const hint = document.createElement("span");
  hint.className = "chip-hint";
  hint.textContent = "Клик — вкл/выкл в сравнении · ☆ — назначить нашим";
  chips.appendChild(hint);

  ["qArtFilter", "wArtFilter"].forEach((id) => {
    const sel = document.getElementById(id);
    const cur = sel.value;
    sel.innerHTML = `<option value="">Все видимые артикулы</option>` +
      getOrderedArticles(true)
        .map((a) => `<option value="${esc(a.id)}">${esc(a.brand || a.id)} (${esc(a.id)})${a.id === ourId ? " · НАШ" : ""}</option>`).join("");
    sel.value = cur;
  });
}

function renderKPIs() {
  const vis = getOrderedArticles(true);
  const leads = [];
  const lags = [];
  let gold = 0, silver = 0, bronze = 0;

  DATA.metrics.forEach((m) => {
    const sub = {};
    vis.forEach((a) => { sub[a.id] = m.cur[a.id]; });
    const { ranks } = getRank(m.name, sub);
    const r = ranks[ourId];
    if (r === 1) { gold++; leads.push({ name: m.name, val: m.cur_raw[ourId] }); }
    else if (r === 2) silver++;
    else if (r === 3) bronze++;

    if (r && r > 1) {
      const bestArt = Object.keys(ranks).find((k) => ranks[k] === 1);
      lags.push({ name: m.name, our: m.cur_raw[ourId], best: m.cur_raw[bestArt] });
    }
  });

  const missedQueries = new Set(
    DATA.queries.filter((q) => q.article !== ourId && visibleIds.has(q.article) && q.orders > 0).map((q) => q.query)
  );
  const ourQueryOrders = new Set(
    DATA.queries.filter((q) => q.article === ourId && q.orders > 0).map((q) => q.query)
  );
  const missedCount = [...missedQueries].filter((q) => !ourQueryOrders.has(q)).length;

  const ourStocks = DATA.warehouses.filter((w) => w.article === ourId && w.avg_day > 0);
  const totalOurWb = DATA.warehouses.filter((w) => w.article === ourId && w.warehouse !== "Свой склад")
    .reduce((s, w) => s + w.stock, 0);
  const totalOurAvg = ourStocks.reduce((s, w) => s + w.avg_day, 0);
  const totalDays = totalOurAvg > 0 ? Math.round((totalOurWb / totalOurAvg) * 10) / 10 : null;
  const { gapsForOur } = getSpecStats();

  document.getElementById("kpiGrid").innerHTML = `
    <div class="bw-surface kpi-card">
      <div class="kpi-title">Медали нашего артикула</div>
      <div class="kpi-big">🥇 ${gold} · 🥈 ${silver} · 🥉 ${bronze}</div>
      <div class="kpi-sub">Среди ${vis.length} видимых карточек</div>
    </div>
    <div class="bw-surface kpi-card">
      <div class="kpi-title">Где мы лидируем</div>
      <ul class="kpi-list">${leads.slice(0, 5).map((x) => `<li><span>${esc(x.name)}</span><b>${esc(x.val)}</b></li>`).join("") || "<li class='muted'>Нет лидерства</li>"}</ul>
    </div>
    <div class="bw-surface kpi-card">
      <div class="kpi-title">Где проигрываем</div>
      <ul class="kpi-list">${lags.slice(0, 5).map((x) => `<li><span>${esc(x.name)}</span><span>${esc(x.our)} <span class="muted">vs ${esc(x.best)}</span></span></li>`).join("") || "<li class='muted'>Нет отставаний</li>"}</ul>
    </div>
    <div class="bw-surface kpi-card">
      <div class="kpi-title">Риски и пробелы</div>
      <ul class="kpi-list">
        <li><span>Запросов с заказами только у конкурента</span><b>${missedCount}</b></li>
        <li><span>Незаполненных характеристик</span><b class="${gapsForOur.length > 0 ? "warn" : ""}">${gapsForOur.length}</b></li>
        <li><span>Запас на складах WB</span><b class="${totalDays !== null && totalDays <= 7 ? "bad" : ""}">${totalDays !== null ? fmt(totalDays) + " дн." : "—"}</b></li>
      </ul>
    </div>
  `;
}

function renderCompareTable() {
  const vis = getOrderedArticles(true);
  const peerCount = vis.filter((a) => a.id !== ourId).length;
  const tbl = document.getElementById("compareTable");
  const metricByName = Object.fromEntries(DATA.metrics.map((m) => [m.name, m]));
  const baselineMetricsByName = BASELINE_REPORT?.payload?.metrics
    ? Object.fromEntries(BASELINE_REPORT.payload.metrics.map((m) => [m.name, m]))
    : {};
  const used = new Set();

  let html = `<thead><tr><th>Показатель</th>${vis.map((a) => {
    const thumb = wbPhotoUrl(a.id, 1, "c246x328");
    const imgHtml = thumb ? `<img class="thumb-th" src="${thumb}" alt="" loading="lazy" />` : "";
    const ourBadge = a.id === ourId ? ` <span class="badge-our">НАШ</span>` : "";
    return `<th class="${a.id === ourId ? "our-col" : ""}">${imgHtml}<b>${esc(a.brand || a.id)}</b>${ourBadge}<br><span class="muted">${esc(a.id)}</span></th>`;
  }).join("")}<th class="avg-col"><b>Среднее</b><br><span class="muted">конкуренты (${peerCount})</span></th></tr></thead><tbody>`;

  const renderMetricRow = (m) => {
    const sub = {};
    vis.forEach((a) => { sub[a.id] = m.cur[a.id]; });
    const { ranks, maxRank } = getRank(m.name, sub);
    const baseMetric = baselineMetricsByName[m.name];
    const avgStats = computePeerAverage(m, vis);

    let rowHtml = `<tr><td>${esc(m.name)}</td>`;
    vis.forEach((a) => {
      const val = m.cur[a.id];
      const prev = m.prev?.[a.id];
      const ourVal = m.cur[ourId];
      const r = ranks[a.id];
      const medal = r === 1 ? "🥇 " : r === 2 ? "🥈 " : r === 3 ? "🥉 " : "";
      const dot = r === 1 ? `<i class="dot-best"></i>` : (maxRank > 1 && r === maxRank) ? `<i class="dot-worst"></i>` : "";

      let mainTxt = esc(m.cur_raw?.[a.id] || "—");
      if (m.name === "Видео") {
        mainTxt = val === 1 ? `<span class="good">✓ Есть</span>` : `<span class="muted">Нет</span>`;
      }

      let subTxt = "";
      if (mode === "diff" && a.id !== ourId && val != null && ourVal != null && m.name !== "Видео") {
        const d = val - ourVal;
        const cls = (LOWER_IS_BETTER.has(m.name) ? d < 0 : d > 0) ? "good" : d === 0 ? "muted" : "bad";
        subTxt = `<div class="sub-val ${cls}">${d > 0 ? "+" : ""}${fmt(d)} к нашему</div>`;
      } else if (mode === "prev" && val != null && prev != null && prev !== 0) {
        const pct = Math.round(((val - prev) / prev) * 100);
        const cls = (LOWER_IS_BETTER.has(m.name) ? pct < 0 : pct > 0) ? "good" : pct === 0 ? "muted" : "bad";
        subTxt = `<div class="sub-val ${cls}">${pct > 0 ? "▲" : pct < 0 ? "▼" : "•"} ${Math.abs(pct)}%</div>`;
      } else if (mode === "baseline") {
        if (!BASELINE_REPORT) {
          subTxt = `<div class="sub-val muted">Нет базового отчёта</div>`;
        } else if (!baseMetric || baseMetric.cur?.[a.id] == null) {
          subTxt = `<div class="sub-val muted">Не было в базе</div>`;
        } else if (m.name === "Видео") {
          const bVal = baseMetric.cur[a.id];
          if (val !== bVal) {
            subTxt = `<div class="sub-val ${val === 1 ? "good" : "bad"}">было: ${bVal === 1 ? "Есть" : "Нет"}</div>`;
          } else {
            subTxt = `<div class="sub-val muted">без изм.</div>`;
          }
        } else if (val != null) {
          const bVal = baseMetric.cur[a.id];
          const d = Math.round((val - bVal) * 100) / 100;
          const cls = (LOWER_IS_BETTER.has(m.name) ? d < 0 : d > 0) ? "good" : d === 0 ? "muted" : "bad";
          const sign = d > 0 ? "+" : "";
          subTxt = `<div class="sub-val ${cls}">${d === 0 ? "0" : `${sign}${fmt(d)}`} (было ${esc(baseMetric.cur_raw?.[a.id] ?? fmt(bVal))})</div>`;
        }
      }

      if (a.id === ourId) {
        subTxt += formatDeltaVsAvg(m.name, val, avgStats.avg);
      }

      rowHtml += `<td class="${a.id === ourId ? "our-col" : ""}">${dot}${medal}${mainTxt}${subTxt}</td>`;
    });
    rowHtml += `<td class="avg-col">${formatAvgDisplay(m.name, avgStats)}</td>`;
    return rowHtml + `</tr>`;
  };

  const totalCols = vis.length + 2;
  METRIC_GROUPS.forEach((g) => {
    const groupMetrics = g.items.map((name) => metricByName[name]).filter(Boolean);
    if (!groupMetrics.length) return;
    html += `<tr class="group-row"><td colspan="${totalCols}">${esc(g.title)}</td></tr>`;
    groupMetrics.forEach((m) => { used.add(m.name); html += renderMetricRow(m); });
  });

  const rest = DATA.metrics.filter((m) => !used.has(m.name));
  if (rest.length) {
    html += `<tr class="group-row"><td colspan="${totalCols}">Прочее</td></tr>`;
    rest.forEach((m) => { html += renderMetricRow(m); });
  }

  html += `<tr class="group-row"><td colspan="${totalCols}">Справочно</td></tr>`;
  html += `<tr><td>Дата создания</td>${vis.map((a) => `<td class="${a.id === ourId ? "our-col" : ""}">${esc(a.created || "—")}</td>`).join("")}<td class="avg-col muted">—</td></tr>`;
  html += `<tr><td>Продвижение</td>${vis.map((a) => `<td class="${a.id === ourId ? "our-col" : ""}" style="white-space:normal;max-width:190px;">${esc(a.promo || "—")}</td>`).join("")}<td class="avg-col muted">—</td></tr>`;

  tbl.innerHTML = html + `</tbody>`;
}

function buildSvgTrendChart(points, metricSpec, visArticles, options = {}) {
  const getKey = options.getKey || ((p) => String(p.report_id));
  const getDate = options.getDate || ((p) => p.report_date || formatDateRu(p.uploaded_at));
  const getLabel = options.getLabel || ((p) => p.period_label || p.report_title || getDate(p));

  const periods = [];
  const periodKeys = new Set();
  const dateCounts = {};
  points.forEach((p) => {
    const k = getKey(p);
    if (!periodKeys.has(k)) {
      periodKeys.add(k);
      const rawDate = getDate(p);
      dateCounts[rawDate] = (dateCounts[rawDate] || 0) + 1;
      periods.push({
        key: k,
        rawDate,
        period: getLabel(p)
      });
    }
  });
  periods.forEach((p) => {
    p.label = dateCounts[p.rawDate] > 1 ? `${p.rawDate} #${p.key}` : p.rawDate;
  });

  const byArtPeriod = {};
  const allVals = [];
  points.forEach((p) => {
    const v = p[metricSpec.key];
    if (v != null && visibleIds.has(String(p.nm_id))) {
      byArtPeriod[`${p.nm_id}:${getKey(p)}`] = Number(v);
      allVals.push(Number(v));
    }
  });

  if (!periods.length || !allVals.length) {
    return `<div class="bw-state"><p class="muted">Нет числовых значений по метрике «${esc(metricSpec.label)}».</p></div>`;
  }

  const W = 820, H = 220, padL = 54, padR = 20, padT = 18, padB = 34;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const minVal = Math.min(...allVals);
  const maxVal = Math.max(...allVals);
  const span = maxVal === minVal ? (maxVal === 0 ? 1 : Math.abs(maxVal) * 0.2) : (maxVal - minVal);
  const yMin = Math.max(0, minVal - span * 0.1);
  const yMax = maxVal + span * 0.1;

  const xPos = (idx) => periods.length === 1 ? padL + plotW / 2 : padL + (idx / (periods.length - 1)) * plotW;
  const yPos = (v) => padT + plotH - ((v - yMin) / (yMax - yMin || 1)) * plotH;

  let gridSvg = "";
  for (let i = 0; i <= 4; i++) {
    const y = padT + (i / 4) * plotH;
    const val = yMax - (i / 4) * (yMax - yMin);
    gridSvg += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="var(--bw-line)" stroke-dasharray="3 3" />`;
    gridSvg += `<text x="${padL - 8}" y="${y + 4}" text-anchor="end" fill="var(--bw-muted)" font-size="11">${esc(fmt(Math.round(val * 10) / 10))}</text>`;
  }

  let xLabelsSvg = "";
  periods.forEach((p, idx) => {
    const x = xPos(idx);
    xLabelsSvg += `<text x="${x}" y="${H - 10}" text-anchor="middle" fill="var(--bw-muted)" font-size="11">${esc(p.label)}</text>`;
  });

  let seriesSvg = "";
  const legendItems = [];
  visArticles.forEach((a, aIdx) => {
    const color = a.id === ourId ? "var(--bw-accent)" : CHART_COLORS[(aIdx + 1) % CHART_COLORS.length];
    const width = a.id === ourId ? 3 : 1.8;
    const coords = [];
    periods.forEach((p, idx) => {
      const v = byArtPeriod[`${a.id}:${p.key}`];
      if (v != null) coords.push({ x: xPos(idx), y: yPos(v), v, label: p.period });
    });
    if (!coords.length) return;
    if (coords.length > 1) {
      const pts = coords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
      seriesSvg += `<polyline fill="none" stroke="${color}" stroke-width="${width}" stroke-linejoin="round" stroke-linecap="round" points="${pts}" />`;
    }
    coords.forEach((c) => {
      seriesSvg += `<circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="${a.id === ourId ? 4.5 : 3.2}" fill="${color}" stroke="var(--bw-surface)" stroke-width="1.5"><title>${esc(a.brand || a.id)} · ${esc(c.label)}: ${fmt(c.v)}</title></circle>`;
    });
    legendItems.push(`<span class="chart-legend-item"><i class="chart-swatch" style="background:${color};height:${a.id === ourId ? 4 : 2}px;"></i>${esc(a.brand || a.id)}${a.id === ourId ? " (НАШ)" : ""}</span>`);
  });

  return `
    <div class="chart-wrap">
      <svg class="chart-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">
        ${gridSvg}
        ${xLabelsSvg}
        ${seriesSvg}
      </svg>
      <div class="chart-legend">${legendItems.join("")}</div>
    </div>
  `;
}

function formatDeltaBadge(delta) {
  if (delta == null || delta === 0) return "";
  const cls = delta > 0 ? "good" : "bad";
  return ` <span class="sub-val ${cls}">(${delta > 0 ? "+" : ""}${fmt(delta)})</span>`;
}

function renderDaily() {
  const box = document.getElementById("dailyContainer");
  const vis = getOrderedArticles(true);

  if (historyArtFilter && historyArtFilter !== "__our__" && !visibleIds.has(historyArtFilter)) {
    historyArtFilter = "";
  }
  const chartVis = historyArtFilter === "__our__"
    ? vis.filter((a) => a.id === ourId)
    : historyArtFilter
      ? vis.filter((a) => a.id === historyArtFilter)
      : vis;
  const artFilterOpts = [
    `<option value="">Все видимые артикулы</option>`,
    `<option value="__our__">Только наш (${esc(ourId)})</option>`,
    ...vis.map((a) => `<option value="${esc(a.id)}">${esc(a.brand || a.id)} (${esc(a.id)})</option>`),
  ].join("");

  const modeButtonsHtml = `
    <div class="seg" id="dailyModeSeg">
      <button type="button" data-daily-mode="reports" class="${dailyMode === "reports" ? "active" : ""}">По выгрузкам ЛК</button>
      <button type="button" data-daily-mode="auto" class="${dailyMode === "auto" ? "active" : ""}">Ежедневный автоснимок</button>
    </div>
  `;

  if (dailyMode === "auto") {
    const metricSpec = DAILY_METRICS.find((m) => m.key === dailyMetric) || DAILY_METRICS[0];
    const dateIds = [...new Set(DAILY_POINTS.map((p) => p.metric_date))];
    const filteredDaily = DAILY_POINTS
      .filter((row) => {
        const aid = String(row.nm_id);
        if (!visibleIds.has(aid)) return false;
        if (historyArtFilter === "__our__") return aid === ourId;
        if (historyArtFilter) return aid === historyArtFilter;
        return true;
      })
      .slice()
      .sort((a, b) => {
        const dCmp = String(b.metric_date || "").localeCompare(String(a.metric_date || ""));
        if (dCmp !== 0) return dCmp;
        const aOur = String(a.nm_id) === ourId ? 0 : 1;
        const bOur = String(b.nm_id) === ourId ? 0 : 1;
        if (aOur !== bOur) return aOur - bOur;
        return Number(a.nm_id) - Number(b.nm_id);
      });

    const selectOpts = DAILY_METRICS.map((m) =>
      `<option value="${m.key}" ${m.key === metricSpec.key ? "selected" : ""}>${esc(m.label)}</option>`
    ).join("");

    const rowsHtml = filteredDaily.map((row) => {
      const aid = String(row.nm_id);
      const isOurRow = aid === ourId;
      const srcHtml = (row.sources || []).map((s) => `<span class="badge-source">${esc(s)}</span>`).join(" ") || "—";
      const coverHtml = row.cover_changed
        ? `<span class="badge-changed">Изменена</span>`
        : row.cover_signature
          ? `<span class="muted">Без изм.</span>`
          : "—";
      const brandLabel = row.brand || (DATA.articles.find((a) => a.id === aid)?.brand) || aid;
      return `
        <tr class="${isOurRow ? "our-col" : ""}">
          <td style="white-space:nowrap;"><b>${esc(row.metric_date)}</b></td>
          <td style="white-space:nowrap;"><b>${esc(brandLabel)}</b> <span class="muted">${esc(aid)}</span>${isOurRow ? " · НАШ" : ""}</td>
          <td style="white-space:nowrap;">${srcHtml}</td>
          <td>${fmt(row.photo_count)}</td>
          <td>${coverHtml}</td>
          <td>${fmt(row.desc_len)}${formatDeltaBadge(row.desc_delta)}</td>
          <td>${fmt(row.specs_filled)}${formatDeltaBadge(row.specs_delta)}</td>
          <td>${fmt(row.price_avg)}</td>
          <td>${fmt(row.clicks)}</td>
          <td>${fmt(row.carts)}</td>
          <td><b>${fmt(row.orders)}</b></td>
          <td>${fmt(row.wb_stock_total)}</td>
        </tr>
      `;
    }).join("");

    box.innerHTML = `
      <div class="panel-head">
        <div>
          <h2>Ежедневный автоснимок (${dateIds.length})</h2>
          <div class="legend"><span>Контент и смена обложки конкурентов с wbbasket.ru + ежедневная воронка из wbToPostgre по нашим товарам</span></div>
        </div>
        <div class="panel-actions">
          ${modeButtonsHtml}
          <button type="button" class="bw-btn sm primary" id="syncDailyBtn">Снять снимок за сегодня</button>
          <select class="bw-input" id="dailyMetricSelect" aria-label="Метрика графика автоснимков">${selectOpts}</select>
        </div>
      </div>
      ${DAILY_POINTS.length
        ? buildSvgTrendChart(DAILY_POINTS, metricSpec, chartVis, {
            getKey: (p) => String(p.metric_date),
            getDate: (p) => p.metric_date,
            getLabel: (p) => p.metric_date
          })
        : `<div class="bw-state"><p class="muted">Автоснимков пока нет. Нажмите «Снять снимок за сегодня», чтобы зафиксировать текущее состояние всех видимых карточек.</p></div>`
      }
      <div class="panel-head">
        <h3>Таблица ежедневных снимков (${filteredDaily.length})</h3>
        <div class="panel-actions">
          <select class="bw-input" id="historyArtSelect" aria-label="Фильтр артикула в таблице автоснимков">${artFilterOpts}</select>
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr>
            <th>Дата</th><th>Артикул</th><th>Источник</th><th>Фото</th><th>Обложка</th>
            <th>Описание</th><th>Хар-ки</th><th>Ср. цена</th><th>Переходы</th>
            <th>Корзины</th><th>Заказы</th><th>Остатки WB</th>
          </tr></thead>
          <tbody>${rowsHtml || `<tr><td colspan="12" class="muted" style="text-align:center;">Нет снимков для выбранного фильтра</td></tr>`}</tbody>
        </table>
      </div>
    `;

    bindDailyHandlers();
    return;
  }

  const metricSpec = HISTORY_METRICS.find((m) => m.key === historyMetric) || HISTORY_METRICS[0];
  const reportIds = [...new Set(HISTORY_POINTS.map((p) => p.report_id))];

  if (!HISTORY_POINTS.length) {
    box.innerHTML = `
      <div class="panel-head">
        <div><h2>Динамика по сохранённым отчётам (0)</h2></div>
        <div class="panel-actions">${modeButtonsHtml}</div>
      </div>
      <div class="bw-state">
        <h2>История пока пуста</h2>
        <p>Загрузите CSV или XLSX выгрузку WB «Сравнение карточек» — каждый сохранённый отчёт добавляет точку в динамику.</p>
      </div>
    `;
    bindDailyModeSwitch();
    return;
  }

  // Считаем изменение заказов относительно предыдущего снимка этого же артикула.
  const prevOrdersByArt = {};
  const enrichedRows = HISTORY_POINTS.map((row) => {
    const aid = String(row.nm_id);
    const prevOrders = prevOrdersByArt[aid];
    let orderDelta = null;
    if (prevOrders != null && row.orders != null) {
      orderDelta = row.orders - prevOrders;
    }
    if (row.orders != null) prevOrdersByArt[aid] = row.orders;
    return { ...row, aid, orderDelta };
  });

  const filteredRows = enrichedRows
    .filter((row) => {
      if (!visibleIds.has(row.aid)) return false;
      if (historyArtFilter === "__our__") return row.aid === ourId;
      if (historyArtFilter) return row.aid === historyArtFilter;
      return true;
    })
    .slice()
    .sort((a, b) => {
      const dCmp = String(b.report_date || "").localeCompare(String(a.report_date || ""));
      if (dCmp !== 0) return dCmp;
      if (b.report_id !== a.report_id) return b.report_id - a.report_id;
      const aOur = a.aid === ourId ? 0 : 1;
      const bOur = b.aid === ourId ? 0 : 1;
      if (aOur !== bOur) return aOur - bOur;
      return a.aid.localeCompare(b.aid);
    });

  const selectOpts = HISTORY_METRICS.map((m) =>
    `<option value="${m.key}" ${m.key === metricSpec.key ? "selected" : ""}>${esc(m.label)}</option>`
  ).join("");

  const rowsHtml = filteredRows.map((row) => {
    let deltaHtml = `<span class="muted">—</span>`;
    if (row.orderDelta != null) {
      const cls = row.orderDelta > 0 ? "good" : row.orderDelta < 0 ? "bad" : "muted";
      deltaHtml = `<span class="${cls}">${row.orderDelta > 0 ? "+" : ""}${fmt(row.orderDelta)} зак.</span>`;
    }
    const isOurRow = row.aid === ourId;
    return `
      <tr class="${isOurRow ? "our-col" : ""}">
        <td style="white-space:nowrap;"><b>${esc(row.report_date || formatDateRu(row.uploaded_at))}</b></td>
        <td style="white-space:nowrap;"><b>${esc(row.brand || row.aid)}</b> <span class="muted">${esc(row.aid)}</span>${isOurRow ? " · НАШ" : ""}</td>
        <td><button type="button" class="link-btn" data-open-report="${row.report_id}">${esc(row.period_label || row.report_title)}</button></td>
        <td>${fmt(row.price_median)}</td>
        <td>${fmt(row.avg_position)}</td>
        <td>${fmt(row.impressions)}</td>
        <td>${fmt(row.clicks)}</td>
        <td>${row.ctr != null ? fmt(row.ctr) + "%" : "—"}</td>
        <td><b>${fmt(row.orders)}</b></td>
        <td>${fmt(row.photo_count)}</td>
        <td>${fmt(row.reviews_count)}</td>
        <td>${fmt(row.wb_stock_total)}</td>
        <td>${deltaHtml}</td>
      </tr>
    `;
  }).join("");

  box.innerHTML = `
    <div class="panel-head">
      <div>
        <h2>Динамика по сохранённым отчётам (${reportIds.length})</h2>
        <div class="legend"><span>Каждая загруженная выгрузка WB автоматически попадает на график и в таблицу снимков</span></div>
      </div>
      <div class="panel-actions">
        ${modeButtonsHtml}
        <span class="history-label">Метрика:</span>
        <select class="bw-input" id="historyMetricSelect">${selectOpts}</select>
      </div>
    </div>
    ${buildSvgTrendChart(HISTORY_POINTS, metricSpec, chartVis)}
    ${reportIds.length < 2 ? `<div class="bw-state" style="border-bottom:1px solid var(--bw-line);"><p>В PostgreSQL пока 1 снимок. Загрузите отчёт за прошлую или следующую неделю, чтобы увидеть линию тренда и дельту в режиме «К прошлому отчёту».</p></div>` : ""}
    <div class="panel-head">
      <h3>Таблица снимков по датам и артикулам (${filteredRows.length})</h3>
      <div class="panel-actions">
        <select class="bw-input" id="historyArtSelect" aria-label="Фильтр артикула в таблице истории">${artFilterOpts}</select>
      </div>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr>
          <th>Дата</th><th>Артикул</th><th>Период выгрузки</th><th>Мед. цена</th><th>Ср. позиция</th>
          <th>Показы</th><th>Переходы</th><th>CTR</th><th>Заказы</th>
          <th>Фото</th><th>Отзывы</th><th>Остатки WB</th><th>Динамика</th>
        </tr></thead>
        <tbody>${rowsHtml || `<tr><td colspan="13" class="muted" style="text-align:center;">Нет снимков для выбранного фильтра</td></tr>`}</tbody>
      </table>
    </div>
  `;

  bindDailyHandlers();
}

function bindDailyModeSwitch() {
  document.querySelectorAll("#dailyModeSeg button").forEach((btn) => {
    btn.onclick = () => {
      dailyMode = btn.dataset.dailyMode;
      renderHeader();
      renderDaily();
      window.BwEmbedBridge?.notifyHeight();
    };
  });
}

function bindDailyHandlers() {
  bindDailyModeSwitch();

  const hMetricSel = document.getElementById("historyMetricSelect");
  if (hMetricSel) {
    hMetricSel.onchange = (e) => {
      historyMetric = e.target.value;
      renderDaily();
      window.BwEmbedBridge?.notifyHeight();
    };
  }

  const dMetricSel = document.getElementById("dailyMetricSelect");
  if (dMetricSel) {
    dMetricSel.onchange = (e) => {
      dailyMetric = e.target.value;
      renderDaily();
      window.BwEmbedBridge?.notifyHeight();
    };
  }

  const hArtSel = document.getElementById("historyArtSelect");
  if (hArtSel) {
    hArtSel.value = historyArtFilter;
    hArtSel.onchange = (e) => {
      historyArtFilter = e.target.value;
      renderDaily();
      window.BwEmbedBridge?.notifyHeight();
    };
  }

  const syncBtn = document.getElementById("syncDailyBtn");
  if (syncBtn) {
    syncBtn.onclick = async () => {
      syncBtn.disabled = true;
      setStatus("Снимаю ежедневный снимок карточек с wbbasket.ru…");
      try {
        const ids = DATA.articles.filter((a) => visibleIds.has(a.id)).map((a) => Number(a.id));
        const res = await apiJson("/api/daily/sync", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ article_ids: ids })
        });
        await loadTimelineForCurrent();
        renderHeader();
        renderDaily();
        setStatus(`Автоснимок за ${res.date} сохранён: обновлено карточек ${res.synced_articles}, смен обложки ${res.cover_changes}.`);
      } catch (err) {
        setStatus(err.message, true);
      } finally {
        syncBtn.disabled = false;
      }
    };
  }

  document.querySelectorAll("#dailyContainer [data-open-report]").forEach((btn) => {
    btn.onclick = async () => {
      const rid = Number(btn.dataset.openReport);
      if (!rid) return;
      try {
        const keepProduct = selectedProductId && selectedProductId !== "__all__" ? selectedProductId : null;
        await openReport(rid, true, keepProduct);
        openTab("compare");
      } catch (err) {
        setStatus(err.message, true);
      }
    };
  });
}

function renderPhotos() {
  const vis = getOrderedArticles(true);
  const cards = DATA.cards || {};
  const maxSlots = Math.max(0, ...vis.map((a) => (cards[a.id] && cards[a.id].photo_count) || 0));

  document.getElementById("photosKpiGrid").innerHTML = vis.map((a) => {
    const c = cards[a.id];
    return `
      <div class="bw-surface kpi-card ${a.id === ourId ? "our-col" : ""}">
        <div class="kpi-title">${esc(a.brand || a.id)} · ${esc(a.id)}</div>
        <div class="kpi-big">${c ? c.photo_count + " фото" : "Нет данных"}</div>
        <div class="kpi-sub">${c ? (c.has_video ? "Есть видеообложка" : "Без видео") + " · Описание " + fmt(c.desc_len) + " симв." : "Нажмите «Обновить WB»"}</div>
      </div>
    `;
  }).join("");

  if (!maxSlots) {
    document.getElementById("photosTable").innerHTML = `<tbody><tr><td class="muted" style="text-align:center;padding:24px;">Фотографии карточек ещё не загружены.</td></tr></tbody>`;
    return;
  }

  let html = `<thead><tr><th>Слот</th>${vis.map((a) => `<th class="${a.id === ourId ? "our-col" : ""}"><b>${esc(a.brand || a.id)}</b><br><span class="muted">${esc(a.id)}</span>${(cards[a.id] && cards[a.id].has_video) ? `<br><span class="badge-video">▶ Видео</span>` : ""}</th>`).join("")}</tr></thead><tbody>`;
  for (let slot = 1; slot <= maxSlots; slot++) {
    html += `<tr><td>${slot === 1 ? "1 · Главная" : "Слот " + slot}</td>`;
    vis.forEach((a) => {
      const c = cards[a.id];
      if (c && slot <= c.photo_count) {
        const url = wbPhotoUrl(a.id, slot, "c516x688");
        html += `<td class="${a.id === ourId ? "our-col" : ""}"><img class="slot-img" src="${url}" data-art="${esc(a.id)}" data-slot="${slot}" alt="${esc(a.brand)} фото ${slot}" loading="lazy" /></td>`;
      } else {
        html += `<td class="${a.id === ourId ? "our-col" : ""}"><span class="slot-empty">—</span></td>`;
      }
    });
    html += `</tr>`;
  }
  document.getElementById("photosTable").innerHTML = html + `</tbody>`;
  document.querySelectorAll(".slot-img").forEach((img) => {
    img.onclick = () => openPhotoModal(img.dataset.art, Number(img.dataset.slot));
  });
}

function openPhotoModal(artId, slot) {
  const c = (DATA.cards || {})[artId];
  if (!c) return;
  modalState = { artId, slot, max: c.photo_count };
  updatePhotoModal();
  document.getElementById("photoModal").showModal();
}

function updatePhotoModal() {
  const art = DATA.articles.find((a) => a.id === modalState.artId);
  document.getElementById("photoModalTitle").textContent = `${art ? art.brand : modalState.artId} · Слот ${modalState.slot} из ${modalState.max}`;
  document.getElementById("photoModalImg").src = wbPhotoUrl(modalState.artId, modalState.slot, "big");
}

function renderSpecs() {
  const vis = getOrderedArticles(true);
  const { allNames, byArt, gapsForOur } = getSpecStats();
  const sText = document.getElementById("sSearch").value.trim().toLowerCase();
  const gapsOnly = document.getElementById("sGapsOnly").checked;
  const gapSet = new Set(gapsForOur);

  document.getElementById("specsKpiGrid").innerHTML = vis.map((a) => {
    const filled = Object.keys(byArt[a.id] || {}).length;
    const isOur = a.id === ourId;
    return `
      <div class="bw-surface kpi-card ${isOur ? "our-col" : ""}">
        <div class="kpi-title">${esc(a.brand || a.id)} · ${esc(a.id)}</div>
        <div class="kpi-big">${filled} из ${allNames.length}</div>
        <div class="kpi-sub">${isOur ? "Пропущено по сравнению с группой: " + gapsForOur.length : "Заполнено полей"}</div>
      </div>
    `;
  }).join("");

  const rows = allNames.filter((name) => {
    if (sText && !name.toLowerCase().includes(sText)) return false;
    if (gapsOnly && !gapSet.has(name)) return false;
    return true;
  });

  document.getElementById("specsTable").innerHTML = `
    <thead><tr><th style="text-align:left;">Характеристика</th>${vis.map((a) => `<th class="${a.id === ourId ? "our-col" : ""}" style="text-align:left;"><b>${esc(a.brand || a.id)}</b> <span class="muted">${esc(a.id)}</span></th>`).join("")}</tr></thead>
    <tbody>
      ${rows.map((name) => `
        <tr>
          <td><b>${esc(name)}</b></td>
          ${vis.map((a) => {
            const val = (byArt[a.id] || {})[name];
            const isGap = a.id === ourId && !val && gapSet.has(name);
            return `<td class="${a.id === ourId ? "our-col" : ""}">${val ? esc(val) : (isGap ? `<span class="spec-gap">Не заполнено</span>` : `<span class="muted">—</span>`)}</td>`;
          }).join("")}
        </tr>
      `).join("") || `<tr><td colspan="${vis.length + 1}" class="muted" style="text-align:center;">Нет подходящих характеристик</td></tr>`}
    </tbody>
  `;
}

function renderQueries() {
  const qText = document.getElementById("qSearch").value.trim().toLowerCase();
  const missedOnly = document.getElementById("qMissedOnly").checked;
  const artFilter = document.getElementById("qArtFilter").value;
  const ourOrderQueries = new Set(DATA.queries.filter((q) => q.article === ourId && q.orders > 0).map((q) => q.query));

  const rows = DATA.queries.filter((q) => {
    if (!visibleIds.has(q.article)) return false;
    if (artFilter && q.article !== artFilter) return false;
    if (qText && !q.query.toLowerCase().includes(qText)) return false;
    if (missedOnly && (q.article === ourId || q.orders <= 0 || ourOrderQueries.has(q.query))) return false;
    return true;
  }).sort((a, b) => (a[qSort.key] - b[qSort.key]) * qSort.dir);

  const arrow = (k) => qSort.key === k ? (qSort.dir === -1 ? " ↓" : " ↑") : "";
  document.getElementById("queriesTable").innerHTML = `
    <thead><tr>
      <th>Запрос</th><th>Бренд</th>
      <th class="sortable" data-qsort="freq">Частотность${arrow("freq")}</th>
      <th class="sortable" data-qsort="pos">Позиция${arrow("pos")}</th>
      <th class="sortable" data-qsort="clicks">Переходы${arrow("clicks")}</th>
      <th class="sortable" data-qsort="carts">Корзина${arrow("carts")}</th>
      <th class="sortable" data-qsort="orders">Заказы${arrow("orders")}</th>
      <th class="sortable" data-qsort="cr_order">CR в заказ${arrow("cr_order")}</th>
    </tr></thead>
    <tbody>
      ${rows.map((q) => `
        <tr class="${q.article === ourId ? "our-col" : ""}">
          <td>${esc(q.query)}</td>
          <td><b>${esc(q.brand)}</b> <span class="muted">${esc(q.article)}</span></td>
          <td>${fmt(q.freq)}</td>
          <td>${q.pos || "—"}</td>
          <td>${fmt(q.clicks)}</td>
          <td>${fmt(q.carts)}</td>
          <td><b>${fmt(q.orders)}</b></td>
          <td>${q.cr_order}%</td>
        </tr>
      `).join("") || `<tr><td colspan="8" class="muted" style="text-align:center;">Нет подходящих запросов</td></tr>`}
    </tbody>
  `;
  document.querySelectorAll("[data-qsort]").forEach((th) => {
    th.onclick = () => {
      const k = th.dataset.qsort;
      qSort.dir = qSort.key === k ? -qSort.dir : -1;
      qSort.key = k;
      renderQueries();
    };
  });
}

function renderWarehouses() {
  const artFilter = document.getElementById("wArtFilter").value;
  const riskOnly = document.getElementById("wRiskOnly").checked;
  const vis = getOrderedArticles(true);

  document.getElementById("whKpiGrid").innerHTML = vis.map((a) => {
    const items = DATA.warehouses.filter((w) => w.article === a.id);
    const wbStock = items.filter((w) => w.warehouse !== "Свой склад").reduce((s, w) => s + w.stock, 0);
    const ownStock = items.filter((w) => w.warehouse === "Свой склад").reduce((s, w) => s + w.stock, 0);
    const avgDay = items.reduce((s, w) => s + w.avg_day, 0);
    const days = avgDay > 0 ? Math.round((wbStock / avgDay) * 10) / 10 : null;
    return `
      <div class="bw-surface kpi-card ${a.id === ourId ? "our-col" : ""}">
        <div class="kpi-title">${esc(a.brand || a.id)} · ${esc(a.id)}</div>
        <div class="kpi-big">${fmt(wbStock)} шт. WB</div>
        <div class="kpi-sub">Свой склад: ${fmt(ownStock)} · Заказов/дн: ${fmt(Math.round(avgDay * 10) / 10)} · Запас WB: <b>${days !== null ? fmt(days) + " дн." : "—"}</b></div>
      </div>
    `;
  }).join("");

  const rows = DATA.warehouses.filter((w) => {
    if (!visibleIds.has(w.article)) return false;
    if (artFilter && w.article !== artFilter) return false;
    if (riskOnly && !(w.days_left !== null && w.days_left <= 7)) return false;
    return true;
  }).sort((a, b) => ((a[wSort.key] ?? -1) - (b[wSort.key] ?? -1)) * wSort.dir);

  const arrow = (k) => wSort.key === k ? (wSort.dir === -1 ? " ↓" : " ↑") : "";
  document.getElementById("warehousesTable").innerHTML = `
    <thead><tr>
      <th>Бренд</th><th>Регион</th><th>Склад</th>
      <th class="sortable" data-wsort="stock">Остаток${arrow("stock")}</th>
      <th class="sortable" data-wsort="to_client">К клиенту${arrow("to_client")}</th>
      <th class="sortable" data-wsort="from_client">От клиента${arrow("from_client")}</th>
      <th class="sortable" data-wsort="avg_day">Заказов/день${arrow("avg_day")}</th>
      <th class="sortable" data-wsort="days_left">Хватит на${arrow("days_left")}</th>
    </tr></thead>
    <tbody>
      ${rows.map((w) => `
        <tr class="${w.article === ourId ? "our-col" : ""}">
          <td><b>${esc(w.brand)}</b> <span class="muted">${esc(w.article)}</span></td>
          <td>${esc(w.region)}</td>
          <td>${esc(w.warehouse)}</td>
          <td><b>${fmt(w.stock)}</b></td>
          <td>${fmt(w.to_client)}</td>
          <td>${fmt(w.from_client)}</td>
          <td>${fmt(w.avg_day)}</td>
          <td class="${w.days_left !== null && w.days_left <= 7 ? "bad" : ""}">${w.days_left !== null ? fmt(w.days_left) + " дн." : "—"}</td>
        </tr>
      `).join("") || `<tr><td colspan="8" class="muted" style="text-align:center;">Нет подходящих записей</td></tr>`}
    </tbody>
  `;
  document.querySelectorAll("[data-wsort]").forEach((th) => {
    th.onclick = () => {
      const k = th.dataset.wsort;
      wSort.dir = wSort.key === k ? -wSort.dir : -1;
      wSort.key = k;
      renderWarehouses();
    };
  });
}

function getFilteredReviewQueries(rev) {
  const qData = rev?.queries || {};
  const allShown = showExcludedQueries
    ? [...(qData.items || []), ...(qData.excluded_items || [])]
    : (qData.items || []);
  const normSearch = reviewQuerySearch.trim().toLowerCase().replace(/ё/g, "е");
  const activeFilter = (reviewQueryFilter === "ads" && !qData.has_ads_queries) ? "all" : reviewQueryFilter;

  const filtered = allShown.filter((q) => {
    if (normSearch) {
      const qNorm = String(q.query || "").toLowerCase().replace(/ё/g, "е");
      if (!qNorm.includes(normSearch)) return false;
    }
    if (activeFilter === "p1") {
      return q.priority === 1 && !q.is_comp_brand_or_sku;
    }
    if (activeFilter === "p12") {
      return (q.priority === 1 || q.priority === 2) && !q.is_comp_brand_or_sku;
    }
    if (activeFilter === "no_seo") {
      return (q.seo_status === "missing" || q.seo_status === "partial")
        && !q.fit_conflict
        && !q.type_conflict
        && !q.attr_conflict
        && !q.is_comp_brand_or_sku;
    }
    if (activeFilter === "ads") {
      return Boolean(q.ads && (q.ads.spend > 0 || q.ads.clicks > 0));
    }
    return true;
  });

  const p1Relevant = filtered.filter(
    (q) => q.priority === 1
      && !q.excluded
      && !q.fit_conflict
      && !q.type_conflict
      && !q.attr_conflict
      && !q.is_comp_brand_or_sku
  );
  return { allShown, filtered, p1Relevant };
}

function buildReviewQueryRowsHtml(filtered, isLosses) {
  const seoBadge = (q) => {
    const map = {
      in_title: ["В названии", "good"],
      in_body: ["В описании", "good"],
      partial: ["Частично", "warn"],
      missing: ["Нет в SEO", "bad"],
      no_card_text: ["Нет текста WB", "muted"]
    };
    const [lbl, cls] = map[q.seo_status] || ["—", "muted"];
    const miss = (q.missing_tokens || []).length
      ? `<div class="sub-val muted">Нет: ${esc(q.missing_tokens.slice(0, 4).join(", "))}</div>`
      : "";
    return `<span class="rev-badge ${cls}">${esc(lbl)}</span>${miss}`;
  };

  const emptyCols = isLosses ? 9 : 10;
  if (!filtered.length) {
    return `<tr><td colspan="${emptyCols}" class="muted" style="text-align:center;">Нет подходящих запросов</td></tr>`;
  }

  return filtered.map((q) => {
    const note = q.relevance_note ? `<div class="sub-val warn">${esc(q.relevance_note)}</div>` : "";
    const exclTag = q.excluded ? ` <span class="rev-badge muted">Исключён</span>` : "";
    const adsLine = q.ads
      ? `<div class="sub-val muted">РК: ${fmt(q.ads.clicks)} кл. · ${fmt(Math.round(q.ads.spend))} ₽ · ${fmt(q.ads.orders)} зак.</div>`
      : "";
    const actBtn = q.excluded
      ? `<button type="button" class="bw-btn sm rev-q-toggle" title="Вернуть запрос в разбор" data-q="${esc(q.query)}" data-act="restore">Вернуть</button>`
      : `<button type="button" class="bw-btn sm rev-q-toggle" title="Исключить запрос из разбора" data-q="${esc(q.query)}" data-act="exclude">Скрыть</button>`;

    if (isLosses) {
      const ourTxt = q.our_present
        ? `${fmt(q.our_clicks)} кл. / ${q.our_cr_cart != null ? `${fmt(q.our_cr_cart)}%` : "—"}${q.our_pos ? ` <span class="muted">(#${q.our_pos})</span>` : ""}`
        : `<span class="muted">нет строки</span>`;
      const compTxt = q.comp_cr_avg != null
        ? `${fmt(q.comp_cr_avg)}% <span class="muted">(взвеш. ${q.comp_cr_weighted != null ? `${fmt(q.comp_cr_weighted)}%` : "—"})</span>`
        : "—";
      return `
        <tr class="${q.excluded ? "rev-row-muted" : ""}">
          <td><div class="rev-query-head"><span class="rev-prio prio-${q.priority}">П${q.priority}</span><b>${esc(q.query)}</b>${exclTag}</div>${note}</td>
          <td>${seoBadge(q)}</td>
          <td>${fmt(q.freq)}</td>
          <td>${ourTxt}${adsLine}</td>
          <td>${compTxt}</td>
          <td>${q.gap_pp != null ? `<span class="${q.gap_pp > 0 ? "bad" : "good"}">${q.gap_pp > 0 ? "+" : ""}${fmt(q.gap_pp)} п.п.</span>` : "—"}</td>
          <td><b>${q.loss_score != null ? fmt(q.loss_score) : "—"}</b></td>
          <td class="rev-text-cell">${esc(q.action)}</td>
          <td>${actBtn}</td>
        </tr>`;
    }

    const breakdown = (q.comp_breakdown || [])
      .filter((c) => (c.orders || 0) > 0 || (c.carts || 0) > 0 || (c.clicks || 0) > 0)
      .slice(0, 4)
      .map((c) => `${esc(c.brand)}: ${c.orders ?? 0} зак. / ${c.carts ?? 0} корз.${c.pos ? ` (#${c.pos})` : ""}`)
      .join("<br />");
    const ourSt = q.our_present
      ? `${fmt(q.our_clicks)} кл. / ${fmt(q.our_carts)} корз. / ${fmt(q.our_orders)} зак.${q.our_pos ? ` (#${q.our_pos})` : ""}`
      : `<span class="muted">нет строки</span>`;
    return `
      <tr class="${q.excluded ? "rev-row-muted" : ""}">
        <td><div class="rev-query-head"><span class="rev-prio prio-${q.priority}">П${q.priority}</span><b>${esc(q.query)}</b>${exclTag}</div>${note}</td>
        <td>${seoBadge(q)}</td>
        <td>${fmt(q.freq)}</td>
        <td>${fmt(q.comp_clicks)}</td>
        <td>${fmt(q.comp_carts)}</td>
        <td><b>${fmt(q.comp_orders)}</b></td>
        <td class="rev-text-cell">${breakdown || "—"}</td>
        <td>${ourSt}${adsLine}</td>
        <td class="rev-text-cell">${esc(q.action)}</td>
        <td>${actBtn}</td>
      </tr>`;
  }).join("");
}

function updateReviewQueriesTable(rev) {
  if (!rev) return;
  const qData = rev.queries || {};
  const isLosses = qData.mode === "losses";
  const { allShown, filtered, p1Relevant } = getFilteredReviewQueries(rev);
  const tbody = document.getElementById("revQueriesTbody");
  if (tbody) tbody.innerHTML = buildReviewQueryRowsHtml(filtered, isLosses);
  const cntEl = document.getElementById("revQueriesCount");
  if (cntEl) {
    cntEl.textContent = filtered.length === allShown.length
      ? `(${filtered.length})`
      : `(${filtered.length} из ${allShown.length})`;
  }
  const copyP1Btn = document.getElementById("revCopyP1Btn");
  if (copyP1Btn) {
    copyP1Btn.textContent = p1Relevant.length ? `Скопировать П1 (${p1Relevant.length})` : "Скопировать П1";
    copyP1Btn.disabled = !p1Relevant.length;
  }
  window.BwEmbedBridge?.notifyHeight();
}

async function saveReviewContextFromDom() {
  if (!CURRENT_REPORT) return true;
  const ownerEl = document.getElementById("revCtxOwner");
  const dateEl = document.getElementById("revCtxDate");
  const drrEl = document.getElementById("revCtxTargetDrr");
  const walletEl = document.getElementById("revCtxWallet");
  const changesEl = document.getElementById("revCtxChanges");
  const photoEl = document.getElementById("revCtxPhotoOk");
  if (!ownerEl || !dateEl || !drrEl || !walletEl || !changesEl || !photoEl) return true;

  const rawWallet = walletEl.value.trim();
  const rawDrr = drrEl.value.trim();
  const patch = {
    owner: ownerEl.value.trim(),
    changes_date: dateEl.value.trim(),
    changes_summary: changesEl.value.trim(),
    wallet_price_our: rawWallet ? Number(rawWallet) : null,
    target_drr_pct: rawDrr ? Number(rawDrr) : null,
    photo_confirmed_ok: photoEl.checked,
    role_profile: reviewRoleProfile,
    analysis_mode: reviewAnalysisMode,
    benchmark_mode: reviewBenchmarkMode,
    baseline_report_id: reviewBaselineId
  };
  try {
    const res = await apiJson(`/api/reports/${CURRENT_REPORT.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile_nm_id: Number(ourId), review_context: patch })
    });
    if (res.report) CURRENT_REPORT.review_context = res.report.review_context;
    markReviewContextDirty(false);
    setStatus("Контекст и профиль SKU сохранены в PostgreSQL.");
    await loadAndRenderReview();
    return true;
  } catch (err) {
    setStatus(err.message, true);
    return false;
  }
}

function renderReview() {
  const wrap = document.getElementById("reviewContainer");
  if (!wrap) return;
  if (!DATA || !DATA.articles?.length) {
    wrap.innerHTML = "";
    return;
  }
  if (!CURRENT_REVIEW) {
    wrap.innerHTML = `<div class="bw-surface bw-state"><p class="muted">Формирую разбор карточки по регламенту…</p></div>`;
    return;
  }

  const rev = CURRENT_REVIEW;
  const meta = rev.meta || {};
  const ctx = rev.context || {};
  const qData = rev.queries || {};
  const summary = rev.short_summary || {};
  const ads = rev.ads || null;
  const baseCandidates = getBaselineCandidates(ourId);
  const visPeers = getOrderedArticles(true).filter((a) => a.id !== ourId);

  const levelBadge = (lvl, lbl) => {
    const cls = lvl === "confirmed" ? "good" : lvl === "preliminary" ? "warn" : "muted";
    return `<span class="rev-badge ${cls}">${esc(lbl || lvl || "")}</span>`;
  };

  const evMeta = meta.content_events || {};
  const hasDailyOurHint = Boolean(!ctx.changes_summary && evMeta.our && evMeta.our.length);

  const alerts = [];
  if (meta.ambiguity_warning) alerts.push(esc(meta.ambiguity_warning));
  if (meta.missing_baseline) alerts.push("Выбран режим А → Б, но прошлый отчёт Точки А для этого SKU не найден — показан первичный разбор А.");
  if (!meta.card_text_loaded) {
    alerts.push(`Текст описания/характеристик WB не загружен для автосверки SEO. <button type="button" class="link-btn" id="revRefreshWbBtn">Обновить WB</button>`);
  } else if (meta.card_desc_missing) {
    alerts.push(`Текст описания из кэша WB ещё не догружен — нажмите <button type="button" class="link-btn" id="revRefreshWbBtn">Обновить WB</button> для полной SEO-сверки.`);
  }
  if (hasDailyOurHint) {
    alerts.push(`Автоснимки зафиксировали изменения нашего SKU (${esc(evMeta.suggested_date || "за период")}) — откройте «Контекст и правки» для автоподстановки.`);
  }

  let adsBlockHtml = "";
  if (!ads) {
    adsBlockHtml = `
      <div class="bw-surface review-ads-bar">
        <input type="file" id="revAdsFileInput" accept=".csv,.xlsx,.zip" hidden />
        <div class="review-ads-head">
          <div class="review-ads-title">
            <b>Статистика РК:</b> <span class="muted">не прикреплена — рекомендации по ставкам и минусации ограничены</span>
          </div>
          <div class="panel-actions">
            <button type="button" class="bw-btn sm" id="revAdsUploadBtn">Загрузить CSV/XLSX РК</button>
            ${meta.wb_ads_api_configured ? `<button type="button" class="bw-btn sm primary" id="revAdsSyncBtn">Подтянуть из WB API</button>` : ""}
          </div>
        </div>
      </div>`;
  } else {
    const ac = ads.cur || {};
    const drrVal = ac.drr_ads != null ? ac.drr_ads : ac.tacos_est;
    const drrTitle = ac.drr_ads != null ? "ДРР РК" : "Оценка ДРР к карточке";
    const drrCls = ac.drr_status === "within_target" ? "good" : ac.drr_status === "above_target" ? "bad" : "";
    const drrPlan = ac.target_drr_pct != null ? ` / план ${fmt(ac.target_drr_pct)}%` : "";
    const campHtml = (ads.campaigns || []).slice(0, 6).map((c) => {
      const cDrr = c.orders_sum > 0 ? ` · ДРР ${fmt((c.spend / c.orders_sum) * 100)}%` : "";
      return `<li><b>${esc(c.name || c.id)}</b>: расход ${fmt(Math.round(c.spend))} ₽, клики ${fmt(c.clicks)}, корз. ${fmt(c.carts)}, зак. ${fmt(c.orders)}${cDrr}</li>`;
    }).join("");
    const wasteHtml = (ads.waste_queries || []).slice(0, 5).map(
      (w) => `<li><b>${esc(w.query)}</b>: ${fmt(Math.round(w.spend))} ₽, ${fmt(w.clicks)} кл., 0 корз., 0 зак.</li>`
    ).join("");
    adsBlockHtml = `
      <div class="bw-surface review-ads-bar">
        <input type="file" id="revAdsFileInput" accept=".csv,.xlsx,.zip" hidden />
        <div class="review-ads-head">
          <div class="review-ads-title">
            <b>Статистика РК:</b> <span>${esc(ads.source_label)}</span>
            ${ads.data_period?.start ? `<span class="muted"> · ${esc(ads.data_period.start)}..${esc(ads.data_period.end || ads.data_period.start)}</span>` : ""}
          </div>
          <div class="panel-actions">
            <button type="button" class="bw-btn sm" id="revAdsUploadBtn">Обновить CSV/XLSX</button>
            ${meta.wb_ads_api_configured ? `<button type="button" class="bw-btn sm" id="revAdsSyncBtn">WB API</button>` : ""}
            <button type="button" class="bw-btn sm danger" id="revAdsClearBtn">Очистить РК</button>
          </div>
        </div>
        <div class="review-ads-metrics">
          <span class="review-ads-chip">Расход: <b>${fmt(Math.round(ac.spend))} ₽</b></span>
          <span class="review-ads-chip">Клики: <b>${fmt(ac.clicks)}</b>${ac.cpc != null ? ` (CPC ${fmt(ac.cpc)} ₽)` : ""}</span>
          <span class="review-ads-chip">Корзины / Заказы: <b>${fmt(ac.carts)} / ${fmt(ac.orders)}</b>${ac.cpo != null ? ` (CPO ${fmt(Math.round(ac.cpo))} ₽)` : ""}</span>
          ${drrVal != null ? `<span class="review-ads-chip ${drrCls}">${drrTitle}: <b>${fmt(drrVal)}%</b>${drrPlan}</span>` : ""}
          ${ac.clicks_share_pct != null ? `<span class="review-ads-chip">Доля кликов РК: <b>${fmt(ac.clicks_share_pct)}%</b></span>` : ""}
        </div>
        ${(campHtml || wasteHtml) ? `
          <details class="review-irrelevant-box" style="margin-top:8px;padding:8px 0 0;">
            <summary>Детализация РК (кампании: ${(ads.campaigns || []).length}, фразы без корзин: ${(ads.waste_queries || []).length})</summary>
            ${campHtml ? `<div class="muted" style="margin-top:6px;">Кампании:</div><ul>${campHtml}</ul>` : ""}
            ${wasteHtml ? `<div class="muted" style="margin-top:6px;">Сливные фразы без корзин и заказов:</div><ul>${wasteHtml}</ul>` : ""}
          </details>` : ""}
      </div>`;
  }

  const isLosses = qData.mode === "losses";
  const { allShown, filtered, p1Relevant } = getFilteredReviewQueries(rev);
  const queryRowsHtml = buildReviewQueryRowsHtml(filtered, isLosses);
  const activeFilter = (reviewQueryFilter === "ads" && !qData.has_ads_queries) ? "all" : reviewQueryFilter;
  const cntText = filtered.length === allShown.length ? `(${filtered.length})` : `(${filtered.length} из ${allShown.length})`;

  wrap.innerHTML = `
    <div class="bw-surface review-toolbar">
      <div class="review-toolbar-group">
        <span class="history-label">Режим:</span>
        <div class="seg" id="revModeSeg">
          <button type="button" data-rmode="auto" class="${reviewAnalysisMode === "auto" ? "active" : ""}">Авто</button>
          <button type="button" data-rmode="point_a" class="${reviewAnalysisMode === "point_a" ? "active" : ""}">Точка А</button>
          <button type="button" data-rmode="point_ab" class="${reviewAnalysisMode === "point_ab" ? "active" : ""}">А → Б</button>
        </div>
        <select class="bw-input" id="revBaselineSel" ${reviewAnalysisMode === "point_a" || !baseCandidates.length ? "hidden" : ""}>
          ${baseCandidates.map((r) => `<option value="${r.id}" ${Number(reviewBaselineId) === r.id ? "selected" : ""}>Точка А: ${esc(r.title)} (${formatDateRu(r.report_date)})</option>`).join("")}
        </select>
        <span class="history-label">Эталон:</span>
        <select class="bw-input" id="revBenchmarkSel">
          <option value="peer_avg" ${reviewBenchmarkMode === "peer_avg" ? "selected" : ""}>Среднее конк.</option>
          ${visPeers.map((a) => `<option value="${esc(a.id)}" ${reviewBenchmarkMode === a.id ? "selected" : ""}>${esc(a.brand || a.id)} (${esc(a.id)})</option>`).join("")}
        </select>
        <span class="history-label">Профиль:</span>
        <div class="seg" id="revRoleSeg">
          <button type="button" data-rrole="content_ads" class="${reviewRoleProfile === "content_ads" ? "active" : ""}">Контент / SEO / РК</button>
          <button type="button" data-rrole="full_owner" class="${reviewRoleProfile === "full_owner" ? "active" : ""}">Все рычаги (+ цена и склады)</button>
        </div>
      </div>
      <div class="review-toolbar-group">
        <button type="button" class="bw-btn sm" id="revCtxToggleBtn" aria-pressed="${contextFormOpen}">${contextFormOpen ? "Скрыть паспорт" : "Контекст и правки"}</button>
        <button type="button" class="bw-btn sm primary" id="revCopyBtn">Скопировать разбор</button>
      </div>
    </div>

    ${alerts.length ? `<div class="status-msg review-alert">${alerts.join(" · ")}</div>` : ""}

    <div class="bw-surface review-ctx-card" id="revCtxCard" ${contextFormOpen ? "" : "hidden"}>
      <div class="review-ctx-grid">
        <label class="review-field">
          <span>Кто ведёт</span>
          <input class="bw-input" type="text" id="revCtxOwner" value="${esc(ctx.owner || "")}" placeholder="Имя ответственного" />
        </label>
        <label class="review-field">
          <span>Дата изменений</span>
          <input class="bw-input" type="date" id="revCtxDate" value="${esc(ctx.changes_date || "")}" />
        </label>
        <label class="review-field">
          <span>Плановый ДРР, %</span>
          <input class="bw-input" type="number" step="0.5" min="0" max="100" id="revCtxTargetDrr" value="${ctx.target_drr_pct != null ? esc(ctx.target_drr_pct) : ""}" placeholder="Например: 15" />
        </label>
        <label class="review-field">
          <span>Цена с кошельком WB, ₽</span>
          <input class="bw-input" type="number" step="1" min="0" id="revCtxWallet" value="${ctx.wallet_price_our != null ? esc(ctx.wallet_price_our) : ""}" placeholder="Если известна" />
        </label>
        <label class="review-field review-field-wide">
          <span>Что меняли (гипотеза / выполненные правки)</span>
          <input class="bw-input" type="text" id="revCtxChanges" value="${esc(ctx.changes_summary || "")}" placeholder="Например: обновили SEO и главное фото; запущен тест ключа..." />
        </label>
      </div>
      ${hasDailyOurHint ? `
        <div class="review-daily-hint">
          <span>По автоснимкам найдены правки SKU: <b>${esc(evMeta.suggested_summary || "")}</b></span>
          <button type="button" class="bw-btn sm" id="revFillFromDailyBtn">Подставить из автоснимков</button>
        </div>` : ""}
      <div class="review-ctx-foot">
        <label class="bw-check">
          <input type="checkbox" id="revCtxPhotoOk" ${ctx.photo_confirmed_ok ? "checked" : ""} />
          Фото соответствует реальному товару (не назначать пересъёмку без недостатка)
        </label>
        <button type="button" class="bw-btn sm primary" id="revCtxSaveBtn">Сохранить контекст</button>
      </div>
    </div>

    ${adsBlockHtml}

    <div class="kpi-grid review-summary-grid">
      <div class="bw-surface kpi-card">
        <div class="kpi-title">Конкуренты</div>
        <div class="review-summary-text">${esc(summary.competitors || "—")}</div>
      </div>
      <div class="bw-surface kpi-card">
        <div class="kpi-title">Наша динамика</div>
        <div class="review-summary-text">${esc(summary.our_dynamics || "—")}</div>
      </div>
      <div class="bw-surface kpi-card">
        <div class="kpi-title">Задачи (${(summary.tasks || []).length})</div>
        <ol class="review-tasks-list">
          ${(summary.tasks || []).map((t) => `<li>${esc(t)}</li>`).join("") || `<li class="muted">Нет задач</li>`}
        </ol>
      </div>
    </div>

    <div class="bw-surface" style="margin-bottom:18px;">
      <div class="panel-head">
        <div>
          <h2>Выводы и рекомендации (${meta.analysis_mode === "point_ab" ? "Повторный замер А → Б" : "Первичный разбор А"})</h2>
          <div class="legend">
            <span>Эталон: ${esc(meta.benchmark_label || "Среднее конк.")}</span>
            <span>Период: ${esc(meta.period_cur?.label || "—")}</span>
            ${meta.baseline_period ? `<span>База А: ${esc(meta.baseline_period)}</span>` : ""}
          </div>
        </div>
      </div>
      <div class="table-wrap">
        <table class="review-table">
          <tbody>
            ${(rev.fields || []).map((f) => `
              <tr>
                <th>
                  <div>${esc(f.label)}</div>
                  <div style="margin-top:4px;">${levelBadge(f.level, f.level_label)}</div>
                </th>
                <td class="review-field-text">${esc(f.text).replace(/\n/g, "<br />")}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    </div>

    <div class="bw-surface">
      <div class="panel-head">
        <div>
          <h2>Запросы на проработку и сверка SEO <span id="revQueriesCount">${cntText}</span></h2>
          <div class="legend"><span>${esc(qData.mode_reason || "")}</span></div>
        </div>
        <div class="panel-actions">
          <div class="seg" id="revQModeSeg">
            <button type="button" data-qmode="auto" class="${reviewQueryMode === "auto" ? "active" : ""}">Авто</button>
            <button type="button" data-qmode="losses" class="${reviewQueryMode === "losses" ? "active" : ""}">Потери (CR)</button>
            <button type="button" data-qmode="competitor_queries" class="${reviewQueryMode === "competitor_queries" ? "active" : ""}">Запросы конкурентов</button>
          </div>
          <label class="bw-check">
            <input type="checkbox" id="revShowExcluded" ${showExcludedQueries ? "checked" : ""} />
            Исключённые (${qData.excluded_count || 0})
          </label>
        </div>
      </div>
      <div class="review-queries-subbar">
        <div class="review-toolbar-group">
          <input class="bw-input" type="search" id="revQSearch" value="${esc(reviewQuerySearch)}" placeholder="Поиск по запросам…" aria-label="Поиск по запросам разбора" />
          <div class="seg" id="revQFilterSeg">
            <button type="button" data-qfilter="all" class="${activeFilter === "all" ? "active" : ""}">Все</button>
            <button type="button" data-qfilter="p1" class="${activeFilter === "p1" ? "active" : ""}">П1</button>
            <button type="button" data-qfilter="p12" class="${activeFilter === "p12" ? "active" : ""}">П1–П2</button>
            <button type="button" data-qfilter="no_seo" class="${activeFilter === "no_seo" ? "active" : ""}">Нет в SEO</button>
            ${qData.has_ads_queries ? `<button type="button" data-qfilter="ads" class="${activeFilter === "ads" ? "active" : ""}">С расходом РК</button>` : ""}
          </div>
        </div>
        <div class="review-toolbar-group">
          <button type="button" class="bw-btn sm" id="revCopyP1Btn" ${p1Relevant.length ? "" : "disabled"}>${p1Relevant.length ? `Скопировать П1 (${p1Relevant.length})` : "Скопировать П1"}</button>
        </div>
      </div>
      <div class="table-wrap review-queries-wrap">
        <table class="review-queries-table">
          <thead>
            ${isLosses
              ? `<tr><th>Запрос</th><th>SEO</th><th>Частота</th><th>Мы (кл. / CR)</th><th>Конк. CR</th><th>Разрыв</th><th>Потери</th><th>Рекомендация</th><th></th></tr>`
              : `<tr><th>Запрос</th><th>SEO</th><th>Частота</th><th>Клики Σ</th><th>Корз. Σ</th><th>Заказы Σ</th><th>Вклад конк.</th><th>Мы</th><th>Рекомендация</th><th></th></tr>`
            }
          </thead>
          <tbody id="revQueriesTbody">
            ${queryRowsHtml}
          </tbody>
        </table>
      </div>
      ${qData.irrelevant_count ? `
        <details class="review-irrelevant-box">
          <summary>Отсеяно автоматически по полу/несоответствию: ${qData.irrelevant_count}</summary>
          <ul>
            ${(qData.irrelevant_items || []).map((x) => `<li><b>${esc(x.query)}</b> — ${esc(x.relevance_reason)}</li>`).join("")}
          </ul>
        </details>` : ""}
    </div>
  `;

  document.getElementById("revRefreshWbBtn")?.addEventListener("click", () => {
    document.getElementById("refreshCardsBtn")?.click();
  });

  document.getElementById("revFillFromDailyBtn")?.addEventListener("click", () => {
    const dEl = document.getElementById("revCtxDate");
    const cEl = document.getElementById("revCtxChanges");
    if (dEl && evMeta.suggested_date) dEl.value = evMeta.suggested_date;
    if (cEl && evMeta.suggested_summary) cEl.value = evMeta.suggested_summary;
    markReviewContextDirty(true);
    setStatus("Черновик правок подставлен из автоснимков — проверьте и нажмите «Сохранить контекст».");
  });

  document.querySelectorAll("#revModeSeg button").forEach((btn) => {
    btn.onclick = () => {
      reviewAnalysisMode = btn.dataset.rmode;
      loadAndRenderReview();
    };
  });

  document.getElementById("revBaselineSel")?.addEventListener("change", (e) => {
    reviewBaselineId = e.target.value ? Number(e.target.value) : null;
    loadAndRenderReview();
  });

  document.getElementById("revBenchmarkSel")?.addEventListener("change", (e) => {
    reviewBenchmarkMode = e.target.value || "peer_avg";
    loadAndRenderReview();
  });

  document.querySelectorAll("#revRoleSeg button").forEach((btn) => {
    btn.onclick = async () => {
      reviewRoleProfile = btn.dataset.rrole;
      if (CURRENT_REPORT) {
        await apiJson(`/api/reports/${CURRENT_REPORT.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ profile_nm_id: Number(ourId), review_context: { role_profile: reviewRoleProfile } })
        }).catch(() => {});
      }
      loadAndRenderReview();
    };
  });

  document.getElementById("revCtxToggleBtn").onclick = () => {
    contextFormOpen = !contextFormOpen;
    document.getElementById("revCtxCard").hidden = !contextFormOpen;
    document.getElementById("revCtxToggleBtn").setAttribute("aria-pressed", String(contextFormOpen));
    document.getElementById("revCtxToggleBtn").textContent = contextFormOpen ? "Скрыть паспорт" : "Контекст и правки";
    window.BwEmbedBridge?.notifyHeight();
  };

  document.getElementById("revCtxCard")?.addEventListener("input", () => markReviewContextDirty(true));
  document.getElementById("revCtxCard")?.addEventListener("change", () => markReviewContextDirty(true));

  document.getElementById("revCtxSaveBtn").onclick = () => {
    void saveReviewContextFromDom();
  };

  document.getElementById("revAdsUploadBtn")?.addEventListener("click", () => {
    document.getElementById("revAdsFileInput")?.click();
  });

  document.getElementById("revAdsFileInput")?.addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || !CURRENT_REPORT) return;
    setStatus(`Загружаю статистику РК: ${file.name}…`);
    const form = new FormData();
    form.append("file", file);
    if (ourId) form.append("our_article_id", ourId);
    try {
      const res = await apiJson(`/api/reports/${CURRENT_REPORT.id}/ads/upload`, { method: "POST", body: form });
      CURRENT_REPORT.ads_stats = res.ads_stats;
      await loadAndRenderReview();
      setStatus("Статистика РК прикреплена к разбору.");
    } catch (err) {
      setStatus(err.message, true);
    }
  });

  document.getElementById("revAdsSyncBtn")?.addEventListener("click", async () => {
    if (!CURRENT_REPORT) return;
    setStatus("Подтягиваю статистику РК из wbToPostgre…");
    try {
      const res = await apiJson(`/api/reports/${CURRENT_REPORT.id}/ads/sync`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          our_article_id: ourId ? Number(ourId) : null,
          baseline_report_id: reviewBaselineId || null
        })
      });
      CURRENT_REPORT.ads_stats = res.ads_stats;
      await loadAndRenderReview();
      setStatus("Статистика РК из wbToPostgre обновлена.");
    } catch (err) {
      setStatus(err.message, true);
    }
  });

  document.getElementById("revAdsClearBtn")?.addEventListener("click", async () => {
    if (!CURRENT_REPORT) return;
    try {
      await apiJson(`/api/reports/${CURRENT_REPORT.id}/ads`, { method: "DELETE" });
      CURRENT_REPORT.ads_stats = {};
      if (reviewQueryFilter === "ads") reviewQueryFilter = "all";
      await loadAndRenderReview();
      setStatus("Прикреплённая статистика РК очищена.");
    } catch (err) {
      setStatus(err.message, true);
    }
  });

  document.querySelectorAll("#revQModeSeg button").forEach((btn) => {
    btn.onclick = () => {
      reviewQueryMode = btn.dataset.qmode;
      loadAndRenderReview();
    };
  });

  document.getElementById("revQSearch")?.addEventListener("input", (e) => {
    reviewQuerySearch = e.target.value;
    updateReviewQueriesTable(CURRENT_REVIEW);
  });

  document.querySelectorAll("#revQFilterSeg button").forEach((btn) => {
    btn.onclick = () => {
      reviewQueryFilter = btn.dataset.qfilter;
      document.querySelectorAll("#revQFilterSeg button").forEach((b) => b.classList.toggle("active", b === btn));
      updateReviewQueriesTable(CURRENT_REVIEW);
    };
  });

  document.getElementById("revShowExcluded")?.addEventListener("change", (e) => {
    showExcludedQueries = e.target.checked;
    updateReviewQueriesTable(CURRENT_REVIEW);
  });

  document.getElementById("revCopyP1Btn")?.addEventListener("click", async () => {
    const { p1Relevant: p1List } = getFilteredReviewQueries(CURRENT_REVIEW);
    if (!p1List.length) return;
    try {
      await copyTextToClipboard(p1List.map((q) => q.query).join("\n"));
      setStatus(`Скопировано ${p1List.length} приоритетных запросов П1.`);
    } catch {
      setStatus("Не удалось скопировать запросы в буфер обмена.", true);
    }
  });

  document.getElementById("revQueriesTbody")?.addEventListener("click", async (e) => {
    const btn = e.target.closest(".rev-q-toggle");
    if (!btn || !CURRENT_REPORT) return;
    const q = (btn.dataset.q || "").trim().toLowerCase();
    const act = btn.dataset.act;
    const curList = [...(CURRENT_REVIEW?.context?.excluded_queries || CURRENT_REPORT.review_context?.excluded_queries || [])];
    const nextSet = new Set(curList);
    if (act === "exclude") nextSet.add(q);
    else nextSet.delete(q);
    try {
      const res = await apiJson(`/api/reports/${CURRENT_REPORT.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ profile_nm_id: Number(ourId), review_context: { excluded_queries: [...nextSet] } })
      });
      if (res.report) CURRENT_REPORT.review_context = res.report.review_context;
      await loadAndRenderReview();
    } catch (err) {
      setStatus(err.message, true);
    }
  });

  document.getElementById("revCopyBtn").onclick = async () => {
    const ac = ads?.cur;
    const adsLine = ac
      ? `Статистика РК (${ads.source_label}): расход ${fmt(Math.round(ac.spend))} ₽, клики ${fmt(ac.clicks)}, корзины ${fmt(ac.carts)}, заказы ${fmt(ac.orders)}${ac.drr_ads != null ? `, ДРР ${fmt(ac.drr_ads)}%` : ""}`
      : "";
    const topP12 = (qData.items || [])
      .filter((q) => (q.priority === 1 || q.priority === 2) && !q.is_comp_brand_or_sku)
      .slice(0, 10)
      .map((q) => `- [П${q.priority}] ${q.query}`);
    const lines = [
      `РАЗБОР КАРТОЧКИ: ${meta.our_brand || ""} ${meta.our_article_id || ""} (${meta.period_cur?.label || ""})`,
      "",
      `Конкуренты: ${summary.competitors || ""}`,
      `Наша динамика: ${summary.our_dynamics || ""}`,
      ...(adsLine ? [adsLine] : []),
      "Задачи:",
      ...(summary.tasks || []).map((t, i) => `${i + 1}. ${t}`),
      "",
      ...(rev.fields || []).map((f) => `${f.label}: ${f.text}`),
      ...(topP12.length ? ["", "Приоритетные запросы (П1–П2):", ...topP12] : [])
    ];
    const text = lines.join("\n");
    try {
      await copyTextToClipboard(text);
      setStatus("Разбор карточки скопирован в буфер обмена.");
    } catch {
      setStatus("Не удалось скопировать в буфер обмена.", true);
    }
  };

  window.BwEmbedBridge?.notifyHeight();
}

async function loadAndRenderReview() {
  if (!CURRENT_REPORT || !DATA?.articles?.length) {
    CURRENT_REVIEW = null;
    renderReview();
    return;
  }
  const seq = ++reviewReqSeq;
  const compIds = DATA.articles.map((a) => a.id).filter((id) => visibleIds.has(id) && id !== ourId);
  const params = new URLSearchParams({
    our_article_id: ourId,
    competitors: compIds.join(","),
    analysis_mode: reviewAnalysisMode,
    benchmark_mode: reviewBenchmarkMode,
    role_profile: reviewRoleProfile,
    query_mode: reviewQueryMode
  });
  if (reviewAnalysisMode === "point_a") {
    params.set("baseline_report_id", "0");
  } else if (reviewBaselineId) {
    params.set("baseline_report_id", String(reviewBaselineId));
  } else {
    params.set("baseline_report_id", "0");
  }

  try {
    const res = await apiJson(`/api/reports/${CURRENT_REPORT.id}/analysis?${params.toString()}`);
    if (seq !== reviewReqSeq) return;
    CURRENT_REVIEW = res;
    renderReview();
  } catch (err) {
    if (seq !== reviewReqSeq) return;
    const wrap = document.getElementById("reviewContainer");
    if (wrap) wrap.innerHTML = `<div class="bw-surface bw-state"><p class="bad">${esc(err.message)}</p></div>`;
  }
}

const REPORT_TABS = ["compare", "review", "daily", "queries", "photos", "specs", "warehouses"];

function getGuideServerOrigin() {
  const conf = window.BwEmbedBridge?.conf || {};
  if (conf.appOrigin) return String(conf.appOrigin).replace(/\/+$/, "");
  if (window.location.origin && window.location.origin !== "null") {
    return window.location.origin.replace(/\/+$/, "");
  }
  return "http://127.0.0.1:8000";
}

function initGuideSection() {
  const conf = window.BwEmbedBridge?.conf || {};
  const origin = getGuideServerOrigin();
  const originEl = document.getElementById("guideServerOrigin");
  if (originEl) originEl.textContent = origin;

  const verEl = document.getElementById("guideExtVersion");
  if (verEl) verEl.textContent = `v${conf.extensionVersion || "0.2.0"}`;

  const dlBtn = document.getElementById("guideExtDownloadBtn");
  if (dlBtn && conf.extensionDownloadUrl) {
    dlBtn.href = conf.extensionDownloadUrl;
  }

  const tokEl = document.getElementById("guideTokenHint");
  if (tokEl) {
    if (conf.ingestTokenRequired) {
      tokEl.textContent = "На этом сервере токен обязателен — запросите X-Ingest-Token у администратора и вставьте в popup расширения.";
      tokEl.className = "warn";
    } else {
      tokEl.textContent = "На этом сервере токен не требуется — поле можно оставить пустым.";
      tokEl.className = "muted";
    }
  }

  const copyText = async (text, okMsg) => {
    try {
      await copyTextToClipboard(text);
      setStatus(okMsg);
    } catch {
      setStatus(`Скопируйте вручную: ${text}`);
    }
  };

  document.getElementById("guideCopyOriginBtn")?.addEventListener("click", () => {
    copyText(origin, `URL сервера скопирован: ${origin}`);
  });
  document.getElementById("guideCopyChromeExtBtn")?.addEventListener("click", () => {
    copyText("chrome://extensions", "Адрес chrome://extensions скопирован — вставьте его в адресную строку браузера.");
  });
  document.getElementById("emptyOpenGuideBtn")?.addEventListener("click", () => openTab("guide"));
  document.getElementById("emptyUploadBtn")?.addEventListener("click", () => {
    document.getElementById("reportFileInput")?.click();
  });
}

function syncTabVisibility() {
  const hasReport = Boolean(DATA && DATA.articles?.length);
  const isGuide = activeTab === "guide";
  const guideEl = document.getElementById("tab-guide");
  if (guideEl) guideEl.hidden = !isGuide;
  document.getElementById("emptyReportState").hidden = isGuide || hasReport;
  document.getElementById("workspaceContent").hidden = isGuide || !hasReport;
  const productsWrap = document.getElementById("productsBarWrap");
  if (productsWrap) {
    productsWrap.hidden = isGuide || (!REPORTS.length && !OUR_BRANDS.length && !PRODUCTS.length);
  }
  const histBar = document.querySelector(".history-bar");
  if (histBar) histBar.hidden = isGuide;
  if (!isGuide) {
    REPORT_TABS.forEach((t) => {
      document.getElementById(`tab-${t}`).hidden = activeTab !== t;
    });
  }
}

function renderAll() {
  renderHistoryBar();
  const hasReport = Boolean(DATA && DATA.articles?.length);
  if (!hasReport) {
    document.getElementById("mainTitle").textContent = "Сравнение карточек WB";
    document.getElementById("mainSub").textContent = "Загрузите CSV, XLSX или ZIP выгрузку WB, чтобы сохранить отчёт в PostgreSQL и отслеживать динамику.";
    syncTabVisibility();
    window.BwEmbedBridge?.notifyHeight();
    return;
  }

  renderHeader();
  renderKPIs();
  renderReview();
  renderCompareTable();
  renderDaily();
  renderQueries();
  renderPhotos();
  renderSpecs();
  renderWarehouses();
  syncTabVisibility();
  window.BwEmbedBridge?.notifyHeight();
}

async function loadTimelineForCurrent() {
  if (!DATA?.articles?.length) {
    HISTORY_POINTS = [];
    DAILY_POINTS = [];
    return;
  }
  const ids = DATA.articles.map((a) => a.id).join(",");
  const [histRes, dailyRes] = await Promise.all([
    apiJson(`/api/history?articles=${encodeURIComponent(ids)}`),
    apiJson(`/api/daily?articles=${encodeURIComponent(ids)}`)
  ]);
  HISTORY_POINTS = histRes.items || [];
  DAILY_POINTS = dailyRes.items || [];
}

async function openReport(reportId, autoPickBaseline = true, forcedOurId = null) {
  const rep = await apiJson(`/api/reports/${reportId}`);
  CURRENT_REPORT = rep;
  DATA = rep.payload;
  const candidateOur = forcedOurId ? String(forcedOurId) : "";
  ourId = (candidateOur && DATA.articles.some((a) => a.id === candidateOur))
    ? candidateOur
    : String(rep.our_article_id || DATA.articles?.[0]?.id || "");
  if (!DATA.articles.some((a) => a.id === ourId) && DATA.articles.length) {
    ourId = DATA.articles[0].id;
  }
  if (selectedProductId !== "__all__") {
    selectedProductId = ourId;
  }
  visibleIds = new Set(DATA.articles.map((a) => a.id));

  if (autoPickBaseline) {
    const others = getBaselineCandidates(ourId);
    BASELINE_REPORT = others.length ? await apiJson(`/api/reports/${others[0].id}`) : null;
  }
  const rctx = rep.review_context || {};
  reviewRoleProfile = rctx.role_profile || "content_ads";
  reviewAnalysisMode = rctx.analysis_mode || "auto";
  reviewBenchmarkMode = rctx.benchmark_mode || "peer_avg";
  reviewBaselineId = rctx.baseline_report_id || (BASELINE_REPORT ? BASELINE_REPORT.id : null);
  reviewQueryMode = "auto";
  reviewQueryFilter = "all";
  reviewQuerySearch = "";
  markReviewContextDirty(false);
  CURRENT_REVIEW = null;
  await loadTimelineForCurrent();
  renderAll();
  await loadAndRenderReview();
}

async function bootstrapFromServer(preferredReportId = null) {
  const [listRes, prodRes, brandRes, presetRes] = await Promise.all([
    apiJson("/api/reports?limit=200"),
    apiJson("/api/products").catch(() => ({ items: [] })),
    apiJson("/api/brands").catch(() => ({ items: [] })),
    apiJson("/api/presets").catch(() => ({ items: [] }))
  ]);
  REPORTS = listRes.items || [];
  PRODUCTS = prodRes.items || [];
  OUR_BRANDS = brandRes.items || [];
  PRESETS = presetRes.items || [];
  if (!REPORTS.length) {
    CURRENT_REPORT = null;
    BASELINE_REPORT = null;
    CURRENT_REVIEW = null;
    DATA = null;
    HISTORY_POINTS = [];
    DAILY_POINTS = [];
    selectedProductId = "";
    renderAll();
    return;
  }
  const urlReportParam = Number(new URLSearchParams(window.location.search).get("report"));
  const candidateId = preferredReportId || (Number.isInteger(urlReportParam) && urlReportParam > 0 ? urlReportParam : null);
  const targetId = candidateId && REPORTS.some((r) => r.id === candidateId)
    ? candidateId
    : REPORTS[0].id;
  await openReport(targetId);
}

async function uploadReportFile(file) {
  if (!file) return;
  setStatus(`Загружаю и сохраняю в PostgreSQL: ${file.name}…`);
  const form = new FormData();
  form.append("file", file);
  try {
    const res = await apiJson("/api/reports/upload", { method: "POST", body: form });
    const rep = res.report;
    selectedProductId = "";
    if (activeTab === "guide") openTab("compare");
    await bootstrapFromServer(rep.id);
    setStatus(
      rep.already_existed
        ? `Отчёт уже был сохранён ранее — обновлён (#${rep.id}): ${rep.title}`
        : `Отчёт сохранён в PostgreSQL (#${rep.id}): ${rep.title}`
    );
  } catch (err) {
    setStatus(err.message, true);
  }
}

function openTab(tabName) {
  activeTab = tabName;
  document.querySelectorAll("[data-tab]").forEach((b) => {
    b.setAttribute("aria-pressed", String(b.dataset.tab === tabName));
  });
  syncTabVisibility();
  window.BwEmbedBridge?.setRoutePath?.(tabName === "daily" ? "/history" : "/overview");
  window.BwEmbedBridge?.notifyHeight();
}

window.BwCompareApp = {
  openTab,
  reloadData: () => bootstrapFromServer().catch((err) => setStatus(`Ошибка загрузки данных: ${err.message}`, true)),
  flushDraft: async () => {
    if (!reviewContextDirty || !CURRENT_REPORT) return true;
    const saveBtn = document.getElementById("revCtxSaveBtn");
    if (!saveBtn) return true;
    return saveReviewContextFromDom();
  },
};

document.getElementById("uploadBtn").onclick = () => document.getElementById("reportFileInput").click();
document.getElementById("reportFileInput").onchange = async (e) => {
  const file = e.target.files?.[0];
  e.target.value = "";
  await uploadReportFile(file);
};

document.getElementById("savePresetBtn").onclick = async () => {
  if (!DATA?.articles?.length) return;
  const ourArt = DATA.articles.find((a) => a.id === ourId) || DATA.articles[0];
  const compIds = DATA.articles.filter((a) => visibleIds.has(a.id) && a.id !== ourArt.id).map((a) => Number(a.id));
  const presetName = `${ourArt.brand || ourArt.id} (${1 + compIds.length} арт.)`;
  try {
    const res = await apiJson("/api/presets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: presetName,
        our_article_id: Number(ourArt.id),
        competitor_ids: compIds,
        auto_track_daily: true
      })
    });
    const list = await apiJson("/api/presets");
    PRESETS = list.items || [];
    renderPresetSelect();
    document.getElementById("presetSelect").value = String(res.preset.id);
    setStatus(`Набор «${res.preset.name}» сохранён — доступен в Chrome-расширении и ежедневных снимках.`);
  } catch (err) {
    setStatus(err.message, true);
  }
};

document.getElementById("presetSelect").onchange = async (e) => {
  const pid = Number(e.target.value);
  const preset = PRESETS.find((p) => p.id === pid);
  if (!preset || !DATA?.articles?.length) return;
  const idsInReport = new Set(DATA.articles.map((a) => a.id));
  const targetOur = String(preset.our_article_id);
  const matched = preset.all_article_ids.map(String).filter((id) => idsInReport.has(id));
  if (matched.length && idsInReport.has(targetOur)) {
    ourId = targetOur;
    visibleIds = new Set(matched);
    renderAll();
    loadAndRenderReview();
    setStatus(`Применён набор «${preset.name}» (${matched.length} арт. в текущем отчёте).`);
  } else {
    setStatus(`Набор «${preset.name}» содержит артикулы: ${preset.all_article_ids.join(", ")}. Выберите их в расширении в ЛК WB.`);
  }
};

document.getElementById("reportSelect").onchange = async (e) => {
  const id = Number(e.target.value);
  if (!id) return;
  try {
    const keepProduct = selectedProductId && selectedProductId !== "__all__" ? selectedProductId : null;
    await openReport(id, true, keepProduct);
    setStatus("");
  } catch (err) {
    setStatus(err.message, true);
  }
};

document.getElementById("baselineSelect").onchange = ensureBaselineLoaded;

document.getElementById("refreshCardsBtn").onclick = async () => {
  if (!CURRENT_REPORT) return;
  setStatus("Обновляю фото, описание и характеристики карточек с WB CDN…");
  try {
    await apiJson(`/api/reports/${CURRENT_REPORT.id}/refresh-cards`, { method: "POST" });
    await openReport(CURRENT_REPORT.id, false);
    setStatus("Данные карточек WB обновлены и сохранены в PostgreSQL.");
  } catch (err) {
    setStatus(err.message, true);
  }
};

document.getElementById("deleteReportBtn").onclick = async () => {
  if (!CURRENT_REPORT) return;
  const targetId = CURRENT_REPORT.id;
  const targetTitle = CURRENT_REPORT.title;
  try {
    await apiJson(`/api/reports/${targetId}`, { method: "DELETE" });
    await bootstrapFromServer();
    setStatus(`Отчёт «${targetTitle}» удалён из PostgreSQL.`);
  } catch (err) {
    setStatus(err.message, true);
  }
};

window.addEventListener("dragover", (e) => {
  e.preventDefault();
  document.getElementById("dropOverlay").hidden = false;
});
window.addEventListener("dragleave", (e) => {
  if (!e.relatedTarget) document.getElementById("dropOverlay").hidden = true;
});
window.addEventListener("drop", async (e) => {
  e.preventDefault();
  document.getElementById("dropOverlay").hidden = true;
  await uploadReportFile(e.dataTransfer?.files?.[0]);
});

document.querySelectorAll("[data-tab]").forEach((btn) => {
  btn.onclick = () => openTab(btn.dataset.tab);
});

document.querySelectorAll("#modeSeg button").forEach((btn) => {
  btn.onclick = async () => {
    document.querySelectorAll("#modeSeg button").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    mode = btn.dataset.mode;
    renderBaselineSelect();
    await ensureBaselineLoaded();
    renderCompareTable();
    window.BwEmbedBridge?.notifyHeight();
  };
});

document.getElementById("qSearch").oninput = renderQueries;
document.getElementById("qMissedOnly").onchange = renderQueries;
document.getElementById("qArtFilter").onchange = renderQueries;
document.getElementById("sSearch").oninput = renderSpecs;
document.getElementById("sGapsOnly").onchange = renderSpecs;
document.getElementById("wArtFilter").onchange = renderWarehouses;
document.getElementById("wRiskOnly").onchange = renderWarehouses;

document.getElementById("photoClose").onclick = () => document.getElementById("photoModal").close();
document.getElementById("photoPrev").onclick = () => {
  modalState.slot = modalState.slot > 1 ? modalState.slot - 1 : modalState.max;
  updatePhotoModal();
};
document.getElementById("photoNext").onclick = () => {
  modalState.slot = modalState.slot < modalState.max ? modalState.slot + 1 : 1;
  updatePhotoModal();
};
window.addEventListener("keydown", (e) => {
  const dlg = document.getElementById("photoModal");
  if (!dlg.open) return;
  if (e.key === "ArrowLeft") document.getElementById("photoPrev").click();
  if (e.key === "ArrowRight") document.getElementById("photoNext").click();
});

document.getElementById("themeLight").onclick = () => window.BwEmbedBridge.applyTheme("light");
document.getElementById("themeDark").onclick = () => window.BwEmbedBridge.applyTheme("dark");

initGuideSection();
const initParams = new URLSearchParams(window.location.search);
const initPath = window.BwEmbedBridge?.conf?.path || window.location.pathname;
if (initPath === "/guide" || initParams.get("tab") === "guide") {
  openTab("guide");
} else if (initPath === "/history") {
  openTab("daily");
}

if (!window.BwEmbedBridge?.needsAuthWait?.()) {
  bootstrapFromServer().catch((err) => setStatus(`Ошибка загрузки данных: ${err.message}`, true));
}
