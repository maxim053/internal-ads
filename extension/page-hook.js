/* Перехват создаваемых и загружаемых в ЛК WB отчётов Excel/CSV в контексте MAIN. */
(function () {
  if (window.__bwCompareHookInstalled) return;
  window.__bwCompareHookInstalled = true;

  const MAX_BYTES = 25 * 1024 * 1024;
  const DEDUP_WINDOW_MS = 8000;
  const blobRegistry = new Map();
  const recentFingerprints = new Map();
  const origCreateObjectURL = URL.createObjectURL.bind(URL);
  const origRevokeObjectURL = URL.revokeObjectURL.bind(URL);
  const origAnchorClick = HTMLAnchorElement.prototype.click;

  function isSpreadsheetCandidate(blob, filename) {
    const name = String(filename || "").toLowerCase();
    const mime = String(blob?.type || "").toLowerCase();
    if (name.endsWith(".xlsx") || name.endsWith(".csv") || name.endsWith(".zip")) return true;
    if (
      mime.includes("spreadsheet") ||
      mime.includes("excel") ||
      mime.includes("csv") ||
      mime.includes("zip") ||
      mime.includes("octet-stream")
    ) {
      return true;
    }
    return false;
  }

  function bufferToBase64(buf) {
    const bytes = new Uint8Array(buf);
    const chunkSize = 0x8000;
    const parts = [];
    for (let i = 0; i < bytes.length; i += chunkSize) {
      parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize)));
    }
    return btoa(parts.join(""));
  }

  function hasZipSignature(buf) {
    const bytes = new Uint8Array(buf, 0, Math.min(4, buf.byteLength));
    return bytes.length >= 4 && bytes[0] === 0x50 && bytes[1] === 0x4b && bytes[2] === 0x03 && bytes[3] === 0x04;
  }

  function bytesHex(u8) {
    let out = "";
    for (let i = 0; i < u8.length; i++) {
      out += u8[i].toString(16).padStart(2, "0");
    }
    return out;
  }

  function buildFingerprint(buf) {
    const u8 = new Uint8Array(buf);
    const head = bytesHex(u8.subarray(0, Math.min(32, u8.length)));
    const tail = bytesHex(u8.subarray(Math.max(0, u8.length - 32)));
    return `${buf.byteLength}:${head}:${tail}`;
  }

  function isDuplicateFingerprint(fp) {
    const now = Date.now();
    for (const [key, ts] of recentFingerprints) {
      if (now - ts > DEDUP_WINDOW_MS) {
        recentFingerprints.delete(key);
      }
    }
    const prev = recentFingerprints.get(fp);
    if (prev !== undefined && now - prev <= DEDUP_WINDOW_MS) {
      return true;
    }
    recentFingerprints.set(fp, now);
    return false;
  }

  function filenameFromUrl(rawUrl) {
    try {
      const parsed = new URL(String(rawUrl || ""), window.location.href);
      const parts = parsed.pathname.split("/");
      return decodeURIComponent(parts[parts.length - 1] || "");
    } catch (_) {
      return "";
    }
  }

  function parseContentDispositionFilename(header) {
    const raw = String(header || "");
    if (!raw) return "";
    const extMatch = raw.match(/filename\*\s*=\s*(?:UTF-8''|utf-8'')?([^;\r\n]+)/i);
    if (extMatch && extMatch[1]) {
      const cleaned = extMatch[1].trim().replace(/^["']|["']$/g, "");
      try {
        return decodeURIComponent(cleaned);
      } catch (_) {
        return cleaned;
      }
    }
    const basicMatch = raw.match(/filename\s*=\s*(?:"([^"]+)"|'([^']+)'|([^;\r\n]+))/i);
    if (basicMatch) {
      return (basicMatch[1] || basicMatch[2] || basicMatch[3] || "").trim();
    }
    return "";
  }

  function isAttachmentSpreadsheetHeaders(contentType, contentDisposition, url) {
    const ct = String(contentType || "").toLowerCase();
    const cd = String(contentDisposition || "").toLowerCase();
    if (ct.includes("application/json") || ct.includes("text/html")) {
      return false;
    }
    const dispName = parseContentDispositionFilename(contentDisposition).toLowerCase();
    const urlName = filenameFromUrl(url).toLowerCase();
    if (
      cd.includes("attachment") &&
      (dispName.endsWith(".xlsx") ||
        dispName.endsWith(".csv") ||
        dispName.endsWith(".zip") ||
        ct.includes("spreadsheet") ||
        ct.includes("excel") ||
        ct.includes("csv") ||
        ct.includes("zip") ||
        ct.includes("octet-stream"))
    ) {
      return true;
    }
    if (
      ct.includes("openxmlformats-officedocument.spreadsheetml.sheet") ||
      ct.includes("vnd.ms-excel") ||
      ct.includes("zip")
    ) {
      return true;
    }
    return urlName.endsWith(".xlsx") || urlName.endsWith(".csv") || urlName.endsWith(".zip");
  }

  function pickFilename(contentDisposition, url) {
    const fromCd = parseContentDispositionFilename(contentDisposition);
    if (fromCd && /\.(xlsx|csv|zip)$/i.test(fromCd)) return fromCd;
    const fromUrl = filenameFromUrl(url);
    if (fromUrl && /\.(xlsx|csv|zip)$/i.test(fromUrl)) return fromUrl;
    return fromCd || fromUrl || "";
  }

  async function forwardBlobIfReport(blob, filename) {
    if (!blob || blob.size === 0 || blob.size > MAX_BYTES) return;
    if (!isSpreadsheetCandidate(blob, filename)) return;
    try {
      const buf = await blob.arrayBuffer();
      const lowerName = String(filename || "").toLowerCase();
      const isZipXlsx = hasZipSignature(buf);
      if (!isZipXlsx && !lowerName.endsWith(".csv") && !String(blob.type || "").toLowerCase().includes("csv")) {
        return;
      }
      // Исключаем дубль, если один файл прошёл через fetch/XHR и затем через createObjectURL.
      if (isDuplicateFingerprint(buildFingerprint(buf))) {
        return;
      }
      const cleanName = filename && /\.(xlsx|csv|zip)$/i.test(filename)
        ? filename
        : isZipXlsx ? "wb_compare.xlsx" : "wb_compare.csv";

      window.postMessage(
        {
          source: "bw-wb-compare-hook",
          filename: cleanName,
          mimeType: blob.type || (isZipXlsx ? "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" : "text/csv"),
          dataBase64: bufferToBase64(buf),
        },
        window.origin
      );
    } catch (_) {}
  }

  URL.createObjectURL = function (obj) {
    const url = origCreateObjectURL(obj);
    if (obj instanceof Blob && obj.size > 0 && obj.size <= MAX_BYTES) {
      blobRegistry.set(url, obj);
      if (blobRegistry.size > 32) {
        const oldestKey = blobRegistry.keys().next().value;
        blobRegistry.delete(oldestKey);
      }
    }
    return url;
  };

  URL.revokeObjectURL = function (url) {
    if (blobRegistry.has(url)) {
      // Оставляем ссылку на Blob на пару секунд, если приложение делает click() прямо перед revoke().
      setTimeout(() => blobRegistry.delete(url), 4000);
    }
    return origRevokeObjectURL(url);
  };

  function handleAnchorDownload(anchor) {
    if (!anchor || !anchor.href) return;
    const href = anchor.href;
    if (!href.startsWith("blob:")) return;
    const blob = blobRegistry.get(href);
    if (!blob) return;
    const filename = anchor.getAttribute("download") || "";
    forwardBlobIfReport(blob, filename);
  }

  HTMLAnchorElement.prototype.click = function (...args) {
    handleAnchorDownload(this);
    return origAnchorClick.apply(this, args);
  };

  document.addEventListener(
    "click",
    (event) => {
      const anchor = event.target?.closest?.("a[download]");
      if (anchor) handleAnchorDownload(anchor);
    },
    true
  );

  if (typeof window.fetch === "function") {
    const origFetch = window.fetch.bind(window);
    window.fetch = async function (...args) {
      const resp = await origFetch(...args);
      try {
        if (resp && resp.ok) {
          const reqUrl = typeof args[0] === "string" ? args[0] : args[0]?.url || "";
          const finalUrl = resp.url || reqUrl;
          const ct = resp.headers?.get?.("content-type") || "";
          const cd = resp.headers?.get?.("content-disposition") || "";
          if (isAttachmentSpreadsheetHeaders(ct, cd, finalUrl)) {
            const filename = pickFilename(cd, finalUrl);
            resp
              .clone()
              .blob()
              .then((blob) => forwardBlobIfReport(blob, filename))
              .catch(() => {});
          }
        }
      } catch (_) {}
      return resp;
    };
  }

  if (typeof XMLHttpRequest !== "undefined") {
    const origXhrOpen = XMLHttpRequest.prototype.open;
    const origXhrSend = XMLHttpRequest.prototype.send;

    XMLHttpRequest.prototype.open = function (method, url, ...rest) {
      this._bwUrl = typeof url === "string" ? url : String(url || "");
      return origXhrOpen.call(this, method, url, ...rest);
    };

    XMLHttpRequest.prototype.send = function (...args) {
      const onLoad = () => {
        try {
          if (this.status < 200 || this.status >= 300) return;
          const ct = this.getResponseHeader("content-type") || "";
          const cd = this.getResponseHeader("content-disposition") || "";
          const finalUrl = this.responseURL || this._bwUrl || "";
          if (!isAttachmentSpreadsheetHeaders(ct, cd, finalUrl)) return;
          const filename = pickFilename(cd, finalUrl);
          let blob = null;
          if (this.response instanceof Blob) {
            blob = this.response;
          } else if (this.response instanceof ArrayBuffer) {
            blob = new Blob([this.response], { type: ct || "application/octet-stream" });
          } else if (
            (!this.responseType || this.responseType === "text") &&
            typeof this.responseText === "string" &&
            (ct.toLowerCase().includes("csv") || filename.toLowerCase().endsWith(".csv"))
          ) {
            blob = new Blob([this.responseText], { type: ct || "text/csv" });
          }
          if (blob) {
            forwardBlobIfReport(blob, filename);
          }
        } catch (_) {}
      };
      this.addEventListener("load", onLoad, { once: true });
      return origXhrSend.apply(this, args);
    };
  }
})();
