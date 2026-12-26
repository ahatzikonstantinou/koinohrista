/**
 * Koinohrista v2 — Lazy Adaptive Units View (Vanilla ES6+).
 * Switches seamlessly between Bento Cards (1-4 units) and Compact Data Grid +
 * Side Drawer (5+ units, Table-to-Card < 768px), persists density overrides via
 * `PATCH /api/v2/ui/preferences`, and provides 1-tap Smart Pre-filled Quick Payment.
 */

import { ApiError, fetchUnits, patchUiPreferences } from "../core/api.js";
import { formatLocalizedMonth, getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createEl, renderSkeleton, setChildren, showToast } from "../core/ui_primitives.js";
import { formatCurrency } from "../utils.js";
import { createQuickPaymentController } from "./_quick_payment_dialog.js";
import { createApartmentCrudDialog } from "./_unit_crud_modals.js";
import { createUnitDrawerController } from "./_unit_drawer.js";
import { buildUnitBentoCard, buildUnitsCompactGrid } from "./_units_renderers.js";

const PENDING_QUICK_PAYMENT_KEY = "koinohrista.v2.pending_quick_payment";
const PENDING_QUICK_PAYMENT_PREFILL_KEY = "koinohrista.v2.pending_quick_payment_prefill";
const PENDING_UNIT_DRAWER_KEY = "koinohrista.v2.pending_unit_drawer";

function consumeSessionKey(key, parseJson = false) {
  try {
    const raw = globalThis.sessionStorage?.getItem(key);
    if (!raw) return null;
    globalThis.sessionStorage.removeItem(key);
    return parseJson ? JSON.parse(raw) : raw;
  } catch {
    return null;
  }
}

function canCreateApartmentForData(data) {
  if (!data || data.is_magic_link) return false;
  const role = data.effective_role || data.active_role;
  return (data.visible_silos || []).includes("BUILDING_SILO") && !["field_staff", "accountant", "agent", "tenant", "co_tenant", "magic_link"].includes(role);
}

/**
 * Mount the lazy Adaptive Units View inside `root`.
 *
 * @param {{ root: HTMLElement, store: any }} ctx
 * @returns {Promise<() => void>}
 */
export async function mount({ root, store }) {
  const mainArea = createEl("div", { className: "stack" });
  const dialogHost = createEl("div", {});
  setChildren(root, [mainArea, dialogHost]);

  let unmounted = false;
  let activeController = null;
  let lastData = null;
  let activeSort = "default";
  let overdueOnly = false;
  let searchQuery = "";
  let densityOverride = null;
  let pendingConsumed = false;

  const quickPaymentCtrl = createQuickPaymentController({
    hostContainer: dialogHost,
    store,
    onPaymentCommitted: (apartmentUuid) => {
      loadUnits();
      drawerCtrl.refreshIfOpen(apartmentUuid);
    },
  });

  const apartmentCrudCtrl = createApartmentCrudDialog({
    hostContainer: dialogHost,
    onSaved: ({ deleted } = {}) => {
      if (deleted) {
        drawerCtrl.close();
      }
      loadUnits();
      drawerCtrl.refreshIfOpen();
    },
  });

  const drawerCtrl = createUnitDrawerController({
    hostContainer: dialogHost,
    store,
    getPaymentTargetTypes: quickPaymentCtrl.getTargetTypes,
    onRecordPayment: (prefill, triggerBtn) => {
      quickPaymentCtrl.open(prefill, triggerBtn);
    },
    onEditApartment: (card, perms, triggerBtn) => {
      apartmentCrudCtrl.openEdit(
        {
          buildingUuid: card.building_uuid,
          countryCode: card.country_code || "GR",
          apartment: card,
          canEditBuildingFields: perms.canEditBuildingFields,
          canEditOwnershipFields: perms.canEditOwnershipFields,
        },
        triggerBtn,
      );
    },
    onUnitsChanged: () => loadUnits(),
  });

  const rendererActions = {
    onOpenDrawer: (apartmentUuid, triggerBtn) => drawerCtrl.open(apartmentUuid, triggerBtn),
    onQuickPayment: (prefill, triggerBtn) => quickPaymentCtrl.open(prefill, triggerBtn),
  };

  async function handleDensityChange(nextDensity) {
    if (!lastData || (densityOverride || lastData.density) === nextDensity) {
      return;
    }
    densityOverride = nextDensity;
    store.setDensity(nextDensity);
    renderView();

    const state = store.getState();
    if (!state.authenticated || state.isMagicLink) {
      return;
    }
    try {
      const updatedCtx = await patchUiPreferences({
        density: { screen: "units", building_uuid: lastData.building_uuid, density: nextDensity },
        building_uuid: lastData.building_uuid,
        screen: "units",
      });
      store.applyUiContext(updatedCtx);
    } catch (err) {
      if (!(err instanceof ApiError && err.isAuthError)) {
        showToast(err instanceof ApiError ? err.userMessage : t("errors.server_error"), { variant: "danger" });
      }
    }
  }

  function filterItemsBySearch(items) {
    const q = searchQuery.trim().toLowerCase();
    if (!q) {
      return items;
    }
    return items.filter((it) => {
      const haystack = [it.apartment_name, it.floor, it.display_payer_name].filter(Boolean).join(" ").toLowerCase();
      return haystack.includes(q);
    });
  }

  function makeAddApartmentButton(data, primary = false) {
    return createEl("button", {
      type: "button",
      className: primary ? "btn btn-primary" : "btn btn-secondary",
      text: t("unit_crud.add_apartment"),
      onClick: (ev) =>
        apartmentCrudCtrl.openCreate({ buildingUuid: data.building_uuid, countryCode: data.country_code || "GR" }, ev.currentTarget),
    });
  }

  function renderContentInto(host, items, data, activeDensity, lang) {
    if (data.apartment_count === 0) {
      const emptyChildren = [
        createEl("h2", { text: t("units.empty_title") }),
        createEl("p", { className: "text-secondary", text: t("units.empty_desc") }),
        canCreateApartmentForData(data)
          ? createEl("div", { className: "cluster", style: { justifyContent: "center" } }, [makeAddApartmentButton(data, true)])
          : null,
      ].filter(Boolean);
      setChildren(host, [createEl("section", { className: "card stack empty-state-card" }, emptyChildren)]);
      return;
    }
    if (items.length === 0) {
      setChildren(host, [
        createEl("section", { className: "card stack empty-state-card" }, [
          createEl("p", { className: "text-secondary", text: t("units.no_matches") }),
          createEl("div", { className: "cluster", style: { justifyContent: "center" } }, [
            createEl("button", {
              type: "button",
              className: "btn btn-secondary",
              text: t("units.clear_filters"),
              onClick: () => {
                searchQuery = "";
                if (overdueOnly) {
                  overdueOnly = false;
                  loadUnits();
                } else {
                  renderView();
                }
              },
            }),
          ]),
        ]),
      ]);
      return;
    }
    if (activeDensity === "compact_grid") {
      setChildren(host, [buildUnitsCompactGrid(items, data, lang, rendererActions)]);
      return;
    }
    setChildren(host, [
      createEl(
        "section",
        { className: "bento-grid", "data-guide-id": "units-bento-grid" },
        items.map((item, idx) => buildUnitBentoCard(item, idx, data, lang, rendererActions)),
      ),
    ]);
  }

  function renderContentOnly() {
    if (!lastData || unmounted) {
      return;
    }
    const contentHost = mainArea.querySelector("#units-content-host");
    if (!contentHost) {
      renderView();
      return;
    }
    const activeDensity = densityOverride || lastData.density || "bento_cards";
    renderContentInto(contentHost, filterItemsBySearch(lastData.items || []), lastData, activeDensity, getLanguage());
  }

  function renderView() {
    if (!lastData || unmounted) {
      return;
    }
    const data = lastData;
    const lang = getLanguage();
    const activeDensity = densityOverride || data.density || "bento_cards";
    const items = filterItemsBySearch(data.items || []);
    const hasWritableUnit = (data.items || []).some((it) => !it.is_read_only && it.show_financials);
    const periodLabel = `${formatLocalizedMonth(data.month, lang)} ${data.year}`;

    const headerActions = [];
    if (canCreateApartmentForData(data)) {
      headerActions.push(makeAddApartmentButton(data, true));
    }
    if (hasWritableUnit) {
      headerActions.push(
        createEl("button", {
          type: "button",
          className: "btn btn-secondary",
          "data-guide-id": "units-quick-payment-btn",
          text: t("actions.record_payment"),
          onClick: (ev) => quickPaymentCtrl.open({}, ev.currentTarget),
        }),
      );
    }

    const searchInput = createEl("input", {
      type: "search",
      id: "units-search-input",
      value: searchQuery,
      "data-guide-id": "units-search-input",
      "aria-label": t("units.search_label"),
      placeholder: t("units.search_placeholder"),
      onInput: (ev) => {
        searchQuery = ev.target.value;
        renderContentOnly();
      },
    });

    const sortSelect = /** @type {HTMLSelectElement} */ (
      createEl(
        "select",
        {
          id: "units-sort-select",
          "data-guide-id": "units-sort-select",
          "aria-label": t("units.sort_label"),
          onChange: (ev) => {
            activeSort = ev.target.value;
            loadUnits();
          },
        },
        [
          createEl("option", { value: "default", text: t("units.sort_default") }),
          createEl("option", { value: "overdue_first", text: t("units.sort_overdue_first") }),
          createEl("option", { value: "balance_desc", text: t("units.sort_balance_desc") }),
          createEl("option", { value: "name", text: t("units.sort_name") }),
        ],
      )
    );
    sortSelect.value = activeSort;

    const overdueLabel = createEl("label", { className: "checkbox-field", "data-guide-id": "units-overdue-filter" }, [
      createEl("input", {
        type: "checkbox",
        id: "units-overdue-only",
        checked: overdueOnly,
        onChange: (ev) => {
          overdueOnly = Boolean(ev.target.checked);
          loadUnits();
        },
      }),
      createEl("span", { text: t("units.overdue_only") }),
      data.overdue_units_count > 0 ? createEl("span", { className: "badge badge-danger num", text: String(data.overdue_units_count) }) : null,
    ]);

    const densityToggle = createEl(
      "div",
      { className: "density-toggle", role: "group", "aria-label": t("density.toggle_label"), "data-guide-id": "units-density-toggle" },
      [
        createEl("button", {
          type: "button",
          "aria-pressed": String(activeDensity === "bento_cards"),
          text: `⊞ ${t("density.bento_cards")}`,
          onClick: () => handleDensityChange("bento_cards"),
        }),
        createEl("button", {
          type: "button",
          "aria-pressed": String(activeDensity === "compact_grid"),
          text: `☰ ${t("density.compact_grid")}`,
          onClick: () => handleDensityChange("compact_grid"),
        }),
      ],
    );

    const subtitleChips = [
      createEl("span", { text: `${data.building_name} · ${periodLabel}` }),
      createEl("span", {
        className: "badge badge-neutral",
        text: t("dashboard.units_summary", { occupied: data.occupied_apartment_count, total: data.apartment_count }),
      }),
    ];
    if (data.show_financials && data.total_balance_due !== null && data.total_balance_due !== undefined) {
      subtitleChips.push(
        createEl("span", {
          className: "badge badge-info num",
          text: `${t("units.col_total_balance")}: ${formatCurrency(data.total_balance_due, data.base_currency, lang)}`,
        }),
      );
    }

    const headerBar = createEl("section", { className: "page-header", "data-guide-id": "units-header" }, [
      createEl("div", { className: "page-header-main" }, [
        createEl("h1", { text: t("units.list_title") }),
        createEl("div", { className: "cluster text-sm text-secondary" }, subtitleChips),
      ]),
      headerActions.length > 0 ? createEl("div", { className: "page-header-actions" }, headerActions) : null,
    ]);

    const controlsBar = createEl("section", { className: "view-toolbar", "data-guide-id": "units-toolbar" }, [
      createEl("div", { className: "toolbar-filters" }, [searchInput, sortSelect, overdueLabel]),
      densityToggle,
    ]);

    const contentHost = createEl("div", { id: "units-content-host" });
    setChildren(mainArea, [headerBar, controlsBar, contentHost]);
    renderContentInto(contentHost, items, data, activeDensity, lang);
  }

  function consumePendingNavigationIntents() {
    if (pendingConsumed || !lastData) {
      return;
    }
    pendingConsumed = true;
    const prefill = consumeSessionKey(PENDING_QUICK_PAYMENT_PREFILL_KEY, true);
    if (prefill && typeof prefill === "object") {
      consumeSessionKey(PENDING_QUICK_PAYMENT_KEY, false);
      quickPaymentCtrl.open(prefill);
      return;
    }
    if (consumeSessionKey(PENDING_QUICK_PAYMENT_KEY, false)) {
      quickPaymentCtrl.open({});
      return;
    }
    const drawerReq = consumeSessionKey(PENDING_UNIT_DRAWER_KEY, true);
    if (drawerReq?.apartment_uuid) {
      drawerCtrl.open(drawerReq.apartment_uuid);
    }
  }

  async function loadUnits() {
    if (unmounted) {
      return;
    }
    const { buildingUuid } = store.getState();
    if (!buildingUuid) {
      return;
    }
    const { year, month } = store.getPeriod();

    activeController?.abort();
    const controller = new AbortController();
    activeController = controller;
    if (!lastData) {
      renderSkeleton(mainArea, 4, "card");
    }

    try {
      const data = await fetchUnits({ buildingUuid, year, month, sort: activeSort, overdueOnly }, { signal: controller.signal });
      if (unmounted || controller.signal.aborted) {
        return;
      }
      lastData = data;
      quickPaymentCtrl.setContext(data);
      renderView();
      consumePendingNavigationIntents();
    } catch (err) {
      if (unmounted || (err instanceof ApiError && (err.isAborted || err.isAuthError))) {
        return;
      }
      setChildren(mainArea, [
        createEl("section", { className: "card stack empty-state-card" }, [
          createEl("div", { className: "alert alert-danger", role: "alert", text: err instanceof ApiError ? err.userMessage : t("errors.unknown_error") }),
          createEl("div", { className: "cluster", style: { justifyContent: "center" } }, [
            createEl("button", { type: "button", className: "btn btn-primary", text: t("actions.retry"), onClick: () => loadUnits() }),
          ]),
        ]),
      ]);
    }
  }

  const onQuickPaymentRequested = (ev) => {
    if (unmounted) {
      return;
    }
    ev.preventDefault();
    quickPaymentCtrl.open({});
  };

  const unsubPeriod = store.on("periodChanged", () => {
    loadUnits();
    drawerCtrl.refreshIfOpen();
  });
  const unsubLanguage = onLanguageChange(() => {
    if (!unmounted) {
      quickPaymentCtrl.rerenderLocale();
      drawerCtrl.rerenderLocale();
      renderView();
    }
  });
  globalThis.window?.addEventListener("quickPaymentRequested", onQuickPaymentRequested);

  await loadUnits();

  return () => {
    unmounted = true;
    activeController?.abort();
    unsubPeriod();
    unsubLanguage();
    globalThis.window?.removeEventListener("quickPaymentRequested", onQuickPaymentRequested);
    drawerCtrl.destroy();
    apartmentCrudCtrl.destroy();
    quickPaymentCtrl.destroy();
  };
}

export default mount;
