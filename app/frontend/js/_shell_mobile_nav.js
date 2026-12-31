/**
 * Koinohrista v2 — Mobile Topbar Summary & Hamburger Slide-Over Drawer Helpers.
 */
import { formatLocalizedMonth, getLanguage, t } from "./core/i18n.js";
import { store } from "./core/store.js";
import { createEl, setChildren } from "./core/ui_primitives.js";

export function syncTopbarHeightVar(refs) {
  const topbar = refs.topbarControls?.closest(".topbar");
  const docEl = globalThis.document?.documentElement;
  if (!topbar || !docEl) return;

  const update = () => {
    const height = Math.ceil(topbar.getBoundingClientRect().height);
    if (height > 0) {
      docEl.style.setProperty("--topbar-height", `${height}px`);
    }
  };
  update();

  if (!topbar.dataset.heightObserverBound) {
    topbar.dataset.heightObserverBound = "true";
    if (typeof globalThis.ResizeObserver === "function") {
      const ro = new globalThis.ResizeObserver(update);
      ro.observe(topbar);
    } else {
      globalThis.window?.addEventListener("resize", update);
    }
  }
}

export function syncMobileTopbarSummary(refs) {
  syncTopbarHeightVar(refs);
  const topbar = refs.topbarControls?.closest(".topbar");
  if (!topbar) return;

  let toggleBtn = topbar.querySelector("#topbar-mobile-toggle");
  if (!toggleBtn) {
    const caretEl = createEl("span", {
      className: "topbar-mobile-caret",
      "aria-hidden": "true",
      text: "▾",
    });
    const summaryEl = createEl("span", {
      className: "topbar-mobile-summary",
      text: "",
    });
    toggleBtn = createEl(
      "button",
      {
        type: "button",
        id: "topbar-mobile-toggle",
        className: "topbar-mobile-toggle",
        "aria-expanded": "false",
        onClick: () => {
          const expanded = topbar.getAttribute("data-mobile-expanded") === "true";
          const next = !expanded;
          topbar.setAttribute("data-mobile-expanded", String(next));
          toggleBtn.setAttribute("aria-expanded", String(next));
          caretEl.textContent = next ? "▴" : "▾";
          syncTopbarHeightVar(refs);
        },
      },
      [caretEl, summaryEl],
    );
    topbar.insertBefore(toggleBtn, topbar.firstChild);
  }

  const summaryNode = toggleBtn.querySelector(".topbar-mobile-summary");
  if (!summaryNode) return;

  const state = store.getState();
  const ctx = state.context;
  const buildingName =
    refs.buildingSelect?.selectedOptions?.[0]?.textContent?.trim() ||
    ctx?.building_name ||
    t("topbar.select_building");
  const { year, month } = store.getPeriod();
  const monthLabel = formatLocalizedMonth(month, getLanguage());
  summaryNode.textContent = buildingName + " · " + monthLabel + " " + year;
}

export function ensureMobileHamburgerDrawer(refs) {
  const doc = globalThis.document;
  const topbar = refs.topbarControls?.closest(".topbar");
  if (!doc || !topbar) return { drawerEl: null, drawerNavEl: null };

  let drawerEl = /** @type {HTMLDialogElement | null} */ (doc.getElementById("mobile-nav-drawer"));
  let drawerNavEl = doc.getElementById("mobile-drawer-nav");
  if (!drawerEl) {
    drawerNavEl = createEl("nav", {
      id: "mobile-drawer-nav",
      className: "mobile-drawer-nav",
      "aria-label": t("shells.main_workspace"),
    });
    const closeBtn = createEl("button", {
      type: "button",
      className: "btn btn-ghost btn-icon",
      "aria-label": t("actions.close"),
      text: "×",
      onClick: () => drawerEl?.close(),
    });
    drawerEl = /** @type {HTMLDialogElement} */ (
      createEl(
        "dialog",
        {
          id: "mobile-nav-drawer",
          className: "dialog-drawer mobile-nav-drawer",
          "aria-labelledby": "mobile-nav-drawer-title",
        },
        [
          createEl("div", { className: "dialog-header" }, [
            createEl("h2", { id: "mobile-nav-drawer-title", text: t("shells.main_workspace") }),
            closeBtn,
          ]),
          createEl("div", { className: "dialog-body" }, [drawerNavEl]),
        ],
      )
    );
    drawerEl.addEventListener("click", (ev) => {
      if (ev.target === drawerEl) {
        drawerEl.close();
      }
    });
    doc.body.appendChild(drawerEl);
  }

  if (!topbar.querySelector("#hamburger-menu-btn")) {
    const burgerBtn = createEl("button", {
      type: "button",
      id: "hamburger-menu-btn",
      className: "btn btn-ghost btn-icon hamburger-menu-btn",
      "aria-label": t("nav.more", {}, "Μενού"),
      title: t("nav.more", {}, "Μενού"),
      text: "☰",
      onClick: () => {
        if (drawerEl?.open) {
          drawerEl.close();
        } else {
          drawerEl?.showModal();
        }
      },
    });
    topbar.insertBefore(burgerBtn, topbar.firstChild);
  }

  return { drawerEl, drawerNavEl };
}

export function populatePeriodControls(refs) {
  const lang = getLanguage();
  const { year, month } = store.getPeriod();
  if (refs.monthSelect) {
    const monthOptions = [];
    for (let m = 1; m <= 12; m += 1) {
      monthOptions.push(
        createEl("option", {
          value: String(m),
          selected: m === month,
          text: formatLocalizedMonth(m, lang),
        }),
      );
    }
    setChildren(refs.monthSelect, monthOptions);
    refs.monthSelect.value = String(month);
  }
  if (refs.yearSelect) {
    const currentYear = new Date().getFullYear();
    const minYear = Math.min(2020, year - 2);
    const maxYear = Math.max(currentYear + 2, year + 2);
    const yearOptions = [];
    for (let y = minYear; y <= maxYear; y += 1) {
      yearOptions.push(
        createEl("option", {
          value: String(y),
          selected: y === year,
          text: String(y),
        }),
      );
    }
    setChildren(refs.yearSelect, yearOptions);
    refs.yearSelect.value = String(year);
  }
  ensurePeriodStepButtons(refs);
  syncMobileTopbarSummary(refs);
}

function stepPeriodMonth(refs, delta) {
  const { year, month } = store.getPeriod();
  let nextMonth = month + delta;
  let nextYear = year;
  if (nextMonth > 12) {
    nextMonth = 1;
    nextYear += 1;
  } else if (nextMonth < 1) {
    nextMonth = 12;
    nextYear -= 1;
  }
  store.setPeriod(nextYear, nextMonth);
  populatePeriodControls(refs);
}

export function ensurePeriodStepButtons(refs) {
  const monthSelect = refs.monthSelect;
  const parent = monthSelect?.parentNode;
  if (!monthSelect || !parent || parent.querySelector("#period-prev-month-btn")) {
    return;
  }
  const prevBtn = createEl("button", {
    type: "button",
    id: "period-prev-month-btn",
    className: "btn btn-secondary btn-icon period-step-btn",
    "aria-label": t("topbar.prev_month", {}, "Προηγούμενος μήνας"),
    title: t("topbar.prev_month", {}, "Προηγούμενος μήνας"),
    text: "‹",
    onClick: () => stepPeriodMonth(refs, -1),
  });
  const nextBtn = createEl("button", {
    type: "button",
    id: "period-next-month-btn",
    className: "btn btn-secondary btn-icon period-step-btn",
    "aria-label": t("topbar.next_month", {}, "Επόμενος μήνας"),
    title: t("topbar.next_month", {}, "Επόμενος μήνας"),
    text: "›",
    onClick: () => stepPeriodMonth(refs, 1),
  });
  parent.insertBefore(prevBtn, monthSelect);
  parent.insertBefore(nextBtn, monthSelect.nextSibling);
}
