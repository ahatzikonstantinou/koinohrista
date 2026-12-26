import { createEl } from "./ui_primitives.js";
import { t } from "./i18n.js";
import { enhanceTableActions } from "./_table_actions.js";

const STORAGE_PREFIX = "koinohrista_view_mode_";
const VALID_MODES = new Set(["bento_cards", "compact_grid"]);

export function getStoredViewMode(pageKey, defaultMode = "compact_grid") {
  try {
    const saved = window.localStorage.getItem(`${STORAGE_PREFIX}${pageKey}`);
    if (saved && VALID_MODES.has(saved)) {
      return saved;
    }
  } catch {
    // Ignore storage access errors (e.g. private browsing restrictions)
  }
  return defaultMode;
}

export function setStoredViewMode(pageKey, mode) {
  if (!VALID_MODES.has(mode)) return;
  try {
    window.localStorage.setItem(`${STORAGE_PREFIX}${pageKey}`, mode);
  } catch {
    // Ignore storage access errors
  }
}

export function createViewModeToggle({ pageKey, mode, onChange, guideId }) {
  const activeMode = VALID_MODES.has(mode) ? mode : getStoredViewMode(pageKey);
  const attrs = {
    className: "density-toggle",
    role: "group",
    "aria-label": t("density.toggle_label"),
  };
  if (guideId) {
    attrs["data-guide-id"] = guideId;
  }

  const handleSelect = (nextMode) => {
    if (nextMode === activeMode) return;
    setStoredViewMode(pageKey, nextMode);
    if (typeof onChange === "function") {
      onChange(nextMode);
    }
  };

  return createEl("div", attrs, [
    createEl("button", {
      type: "button",
      "aria-pressed": String(activeMode === "bento_cards"),
      text: `⊞ ${t("density.bento_cards")}`,
      onClick: () => handleSelect("bento_cards"),
    }),
    createEl("button", {
      type: "button",
      "aria-pressed": String(activeMode === "compact_grid"),
      text: `☰ ${t("density.compact_grid")}`,
      onClick: () => handleSelect("compact_grid"),
    }),
  ]);
}

export function applyTableCardsMode(container, isCards) {
  if (!container) return;
  enhanceTableActions(container);
  container.classList.toggle("table-cards-mode", Boolean(isCards));
  if (!isCards) return;

  const tables = container.querySelectorAll("table");
  tables.forEach((table) => {
    const headers = Array.from(table.querySelectorAll("thead th")).map((th) =>
      th.textContent.trim(),
    );
    if (!headers.length) return;

    table.querySelectorAll("tbody tr").forEach((tr) => {
      const cells = tr.querySelectorAll("td");
      cells.forEach((td, idx) => {
        if (!td.hasAttribute("data-label") && headers[idx]) {
          td.setAttribute("data-label", headers[idx]);
        }
      });
    });
  });
}

export function createTableWithViewToggle({ tableKey, leftContent = null, tableEl, guideId }) {
  const toggleHost = createEl("div");
  const tableHost = createEl("div", { className: "stack-sm" }, tableEl ? [tableEl] : []);
  const toolbar = createEl("div", { className: "view-toolbar" }, [
    leftContent || createEl("div"),
    toggleHost,
  ]);

  const sync = () => {
    const mode = getStoredViewMode(tableKey);
    const toggle = createViewModeToggle({
      pageKey: tableKey,
      mode,
      guideId,
      onChange: () => sync(),
    });
    toggleHost.replaceChildren(toggle);
    applyTableCardsMode(tableHost, mode === "bento_cards");
  };

  sync();
  return createEl("div", { className: "stack-sm" }, [toolbar, tableHost]);
}
