import { getLanguage, normalizeLanguage, t } from "./i18n.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const ISO_DATE_RE = /^(\d{4})-(\d{2})-(\d{2})(?:[T\s](\d{2}):(\d{2})(?::(\d{2}))?)?/;
const SLASH_DOT_DATE_RE = /^(\d{1,2})([./])(\d{1,2})\2(\d{4})(?:[,\s]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$/;
const RANGE_SPLIT_RE = /\s+(?:–|—|-)\s+/;
const BASE_PLACEHOLDERS = new Set(["", "—", "-", "–", "N/A", "Μ/Δ"]);

function buildUtcTimestamp(year, month, day, hour = 0, minute = 0, second = 0) {
  if (month < 1 || month > 12 || day < 1 || day > 31) return null;
  if (hour < 0 || hour > 23 || minute < 0 || minute > 59 || second < 0 || second > 59) return null;
  const ts = Date.UTC(year, month - 1, day, hour, minute, second);
  const check = new Date(ts);
  if (
    check.getUTCFullYear() !== year
    || check.getUTCMonth() !== month - 1
    || check.getUTCDate() !== day
  ) {
    return null;
  }
  return ts;
}

/**
 * Parse a cell's visible date text (ISO, localized DD/MM/YYYY or MM/DD/YYYY,
 * DD.MM.YYYY, or a date range) into a UTC epoch millisecond timestamp.
 * Returns `null` when the text is empty, a placeholder, or not a valid date.
 *
 * @param {string | null | undefined} rawText
 * @param {string} [lang]
 * @returns {number | null}
 */
export function parseDateSortValue(rawText, lang = getLanguage()) {
  if (typeof rawText !== "string") return null;
  let text = rawText.trim();
  if (!text || BASE_PLACEHOLDERS.has(text)) return null;

  if (RANGE_SPLIT_RE.test(text)) {
    text = text.split(RANGE_SPLIT_RE, 1)[0].trim();
  }

  const isoMatch = text.match(ISO_DATE_RE);
  if (isoMatch) {
    return buildUtcTimestamp(
      Number(isoMatch[1]),
      Number(isoMatch[2]),
      Number(isoMatch[3]),
      Number(isoMatch[4] || 0),
      Number(isoMatch[5] || 0),
      Number(isoMatch[6] || 0),
    );
  }

  const localMatch = text.match(SLASH_DOT_DATE_RE);
  if (localMatch) {
    const p1 = Number(localMatch[1]);
    const sep = localMatch[2];
    const p2 = Number(localMatch[3]);
    const year = Number(localMatch[4]);
    let day;
    let month;
    if (p1 > 12) {
      day = p1;
      month = p2;
    } else if (p2 > 12) {
      month = p1;
      day = p2;
    } else if (sep === "." || normalizeLanguage(lang) !== "en") {
      day = p1;
      month = p2;
    } else {
      month = p1;
      day = p2;
    }
    return buildUtcTimestamp(
      year,
      month,
      day,
      Number(localMatch[5] || 0),
      Number(localMatch[6] || 0),
      Number(localMatch[7] || 0),
    );
  }

  return null;
}

function getKnownPlaceholders() {
  const placeholders = new Set(BASE_PLACEHOLDERS);
  for (const key of [
    "expenses.status_future",
    "reserve_fund.not_available",
    "leases.open_ended",
  ]) {
    const label = t(key);
    if (label && label !== key) placeholders.add(label.trim());
  }
  return placeholders;
}

function isDateColumn(headerRow, rows, colIdx, lang, placeholders) {
  const th = headerRow.cells[colIdx];
  if (!th || th.colSpan > 1) return false;
  if (th.dataset.sortType === "date") return true;

  let dateCount = 0;
  for (const tr of rows) {
    if (tr.cells.length !== headerRow.cells.length) continue;
    const cell = tr.cells[colIdx];
    if (!cell || cell.colSpan > 1) continue;
    const text = cell.textContent.trim();
    if (!text || placeholders.has(text)) continue;
    if (parseDateSortValue(text, lang) === null) return false;
    dateCount += 1;
  }
  return dateCount > 0;
}

function createSortArrowsSvg(doc) {
  const svg = doc.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", "table-sort-icon");
  svg.setAttribute("width", "14");
  svg.setAttribute("height", "14");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.6");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");

  const upArrow = doc.createElementNS(SVG_NS, "path");
  upArrow.setAttribute("class", "table-sort-arrow-up");
  upArrow.setAttribute("d", "M4.5 12.5V3.5M4.5 3.5L2 6M4.5 3.5L7 6");

  const downArrow = doc.createElementNS(SVG_NS, "path");
  downArrow.setAttribute("class", "table-sort-arrow-down");
  downArrow.setAttribute("d", "M11.5 3.5V12.5M11.5 12.5L9 10M11.5 12.5L14 10");

  svg.appendChild(upArrow);
  svg.appendChild(downArrow);
  return svg;
}

function sortTableByDateColumn(table, headerRow, colIdx, direction) {
  const tbody = table.tBodies?.[0];
  if (!tbody) return;
  const lang = getLanguage();
  const indexedRows = Array.from(tbody.rows).map((tr, index) => {
    const cell = tr.cells.length === headerRow.cells.length ? tr.cells[colIdx] : null;
    const value = cell ? parseDateSortValue(cell.textContent, lang) : null;
    return { tr, index, value };
  });

  const multiplier = direction === "asc" ? 1 : -1;
  indexedRows.sort((a, b) => {
    if (a.value === null && b.value === null) return a.index - b.index;
    if (a.value === null) return 1;
    if (b.value === null) return -1;
    if (a.value !== b.value) return (a.value - b.value) * multiplier;
    return a.index - b.index;
  });

  for (const { tr } of indexedRows) {
    tbody.appendChild(tr);
  }
}

/**
 * Detect date columns in any table under `root` and attach an interactive
 * two-arrow sort button that alternates ascending/descending order.
 *
 * @param {ParentNode | null | undefined} [root]
 */
export function enhanceSortableDateColumns(root = globalThis.document) {
  if (!root || typeof root.querySelectorAll !== "function") return;
  const doc = root.ownerDocument || (root.nodeType === 9 ? root : globalThis.document);
  if (!doc) return;

  const tables = Array.from(root.querySelectorAll("table"));
  if (root.nodeName === "TABLE" && !tables.includes(root)) {
    tables.unshift(root);
  }
  if (!tables.length) return;

  const lang = getLanguage();
  const placeholders = getKnownPlaceholders();

  for (const table of tables) {
    const headerRow = table.tHead?.rows?.[0];
    const tbody = table.tBodies?.[0];
    if (!headerRow || !tbody) continue;
    const rows = Array.from(tbody.rows);
    if (!rows.length) continue;

    for (let colIdx = 0; colIdx < headerRow.cells.length; colIdx += 1) {
      const th = headerRow.cells[colIdx];
      if (!th || th.dataset.dateSortBound === "1") continue;
      if (!isDateColumn(headerRow, rows, colIdx, lang, placeholders)) continue;

      th.dataset.dateSortBound = "1";
      th.setAttribute("aria-sort", "none");

      const sortLabel = t("actions.sort_by_date");
      const btn = doc.createElement("button");
      btn.type = "button";
      btn.className = "table-sort-btn";
      btn.dataset.sortDir = "";
      btn.setAttribute("aria-label", sortLabel);
      btn.setAttribute("title", sortLabel);
      btn.appendChild(createSortArrowsSvg(doc));

      btn.addEventListener("click", (event) => {
        event.stopPropagation();
        const nextDir = btn.dataset.sortDir === "asc" ? "desc" : "asc";
        for (const otherTh of headerRow.cells) {
          if (otherTh === th || otherTh.dataset.dateSortBound !== "1") continue;
          otherTh.setAttribute("aria-sort", "none");
          const otherBtn = otherTh.querySelector(".table-sort-btn");
          if (otherBtn) otherBtn.dataset.sortDir = "";
        }
        th.setAttribute("aria-sort", nextDir === "asc" ? "ascending" : "descending");
        btn.dataset.sortDir = nextDir;
        sortTableByDateColumn(table, headerRow, colIdx, nextDir);
      });

      th.appendChild(btn);
    }
  }
}
