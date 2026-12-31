// Koinohrista v2 — Leases & Roommates/Payers View (Vanilla ES6+).
import { ApiError, fetchLeases } from "../core/api.js";
import { formatLocalizedDate, getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { closeDialog, createEl, renderSkeleton, setChildren } from "../core/ui_primitives.js";
import { createTableWithViewToggle } from "../core/view_mode_toggle.js";
import { formatCurrency } from "../utils.js";
import {
  createLeaseFormDialog,
} from "./_lease_modals.js";
import { createLeaseSettlementDialog } from "./_lease_settlement_dialog.js";
import { createOilSettlementDialog } from "./_oil_settlement_dialog.js";
import { fetchRentTab, formatRentCoverage, renderRentSummary, renderRentTab } from "./_lease_rent_tab.js";
import { createLeaseBackfillDialog } from "./_lease_backfill_dialog.js";
import { createRentPaymentDialog } from "./_rent_payment_dialog.js";
import { createPaymentProfilesDialog } from "./_payment_profiles.js";
import { leaseTenantHistory } from "./_lease_tenant_fields.js";
const TABS = {
  leases: "rent_ledger.leases",
  rent: "rent_ledger.rent",
  history: "rent_ledger.history",
};

const STATUS_BADGE_MAP = {
  active: "badge badge-success",
  upcoming: "badge badge-info",
  expired: "badge badge-warning",
  terminated: "badge badge-neutral",
};

function buildLeaseTable(leases, lang, {
  onEdit, onTerminate, onBackfill, onMoveIn, onMoveOut, propertyToday, isPast,
}) {
  const rows = leases.map((ls) => {
    const cur = ls.currency || "EUR";
    const periodText = `${formatLocalizedDate(ls.start_date, lang)} — ${
      ls.end_date ? formatLocalizedDate(ls.end_date, lang) : t("leases.open_ended")
    }`;
    const actionBtns = [];
    if (ls.write_capabilities.can_update) {
      actionBtns.push(
        createEl("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          text: t("actions.edit"),
          onClick: () => onEdit(ls),
        }),
      );
    }
    if (ls.can_write && !ls.is_owner_occupied && ls.start_date < propertyToday) {
      actionBtns.push(createEl("button", {
        type: "button", className: "btn btn-secondary btn-sm", text: t("rent_ledger.backfill"),
        "aria-haspopup": "dialog", "aria-controls": "rent-backfill",
        onClick: (event) => onBackfill(ls, event.currentTarget),
      }));
    }
    if (ls.can_write) {
      actionBtns.push(
        createEl("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          text: t("oil_settlement.lease_move_in_btn"),
          onClick: () => onMoveIn(ls),
        }),
        createEl("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          text: t("oil_settlement.lease_move_out_btn"),
          onClick: () => onMoveOut(ls),
        }),
      );
    }
    if (ls.write_capabilities.can_terminate) {
      actionBtns.push(createEl("button", {
        type: "button",
        className: "btn btn-danger btn-sm",
        text: t("lease_settlement.title"),
        "aria-haspopup": "dialog",
        "aria-controls": "lease-terminate-modal",
        onClick: () => onTerminate(ls),
      }));
    }

    return createEl("tr", { "data-lease-uuid": ls.public_uuid }, [
      createEl("td", { "data-label": t("leases.apartment_label"), text: ls.apartment_name }),
      createEl("td", { "data-label": t("leases.tenant_label") }, [
        ls.tenant_name || "—",
        isPast && leaseTenantHistory((ls.payers || []).filter((payer) =>
          ["primary_tenant", "roommate"].includes(payer.payer_role)
          && ["rent", "all"].includes(payer.charge_category)
        ), ls.start_date),
      ]),
      createEl("td", { "data-label": t("leases.period_label"), text: periodText }),
      createEl("td", { "data-label": t("leases.monthly_rent_label") }, [
        createEl("strong", { className: "num", text: formatCurrency(ls.monthly_rent, cur, lang) }),
      ]),
      createEl("td", { "data-label": t("leases.deposit_label") }, [
        createEl("span", { className: "num", text: formatCurrency(ls.deposit_amount, cur, lang) }),
      ]),
      createEl("td", { "data-label": t("leases.status_label") }, [
        createEl("span", {
          className: STATUS_BADGE_MAP[ls.status] || "badge badge-neutral",
          text: t(`leases.status_${ls.status}`),
        }),
      ]),
      createEl("td", { "data-label": t("leases.actions_label") }, [
        actionBtns.length > 0
          ? createEl("div", { className: "cluster" }, actionBtns)
          : createEl("span", { className: "text-xs text-muted", text: "—" }),
      ]),
    ]);
  });
  return createEl("div", { className: "data-table-wrap" }, [
    createEl("table", { className: "data-table" }, [
      createEl("thead", {}, [
        createEl("tr", {}, [
          createEl("th", { text: t("leases.apartment_label") }),
          createEl("th", { text: t("leases.tenant_label") }),
          createEl("th", { text: t("leases.period_label") }),
          createEl("th", { text: t("leases.monthly_rent_label") }),
          createEl("th", { text: t("leases.deposit_label") }),
          createEl("th", { text: t("leases.status_label") }),
          createEl("th", { text: t("leases.actions_label") }),
        ]),
      ]),
      createEl("tbody", {}, rows),
    ]),
  ]);
}
function readRoute() {
  const params = new URLSearchParams(location.hash.split("?")[1]);
  const tab = params.get("tab");
  const apartment = params.get("apartment") ?? new URLSearchParams(location.search).get("apartment") ?? "";
  return {
    tab: Object.hasOwn(TABS, tab) ? tab : "leases",
    apartment: apartment.trim().toLowerCase(),
    filingLease: params.get("lease"),
    filingChange: params.get("filing"),
  };
}

function writeRoute({ tab, apartment }) {
  const url = new URL(location.href);
  const params = new URLSearchParams(url.hash.split("?")[1]);
  url.searchParams.delete("apartment");
  if (apartment) params.set("apartment", apartment);
  else params.delete("apartment");
  if (tab !== "leases") params.set("tab", tab);
  else params.delete("tab");
  url.hash = params.size ? `leases?${params}` : "leases";
  history.replaceState(history.state, "", url);
}

export function mount({ root, store }) {
  const toolbar = createEl("header", { className: "page-header leases-header", "data-guide-id": "leases-header" });
  const tablist = createEl("div", { className: "page-tabs", role: "tablist" });
  const panel = createEl("div", { id: "lease-tab-panel", role: "tabpanel", className: "stack", tabindex: "0" });
  const dialogHost = createEl("div");
  setChildren(root, [createEl("div", { className: "stack" }, [
    createEl("div", { className: "stack-sm" }, [toolbar, tablist]),
    panel,
  ]), dialogHost]);
  const route = readRoute();
  let activeController = null;
  let disposed = false;
  let vm = null;
  let rent = null;
  let loadError = null;
  let currency = "";
  const backfill = createLeaseBackfillDialog({
    hostContainer: dialogHost,
    onCommitted: () => {
      panel.focus();
      refresh();
    },
  });
  const form = createLeaseFormDialog({
    hostContainer: dialogHost,
    onSaved: refresh,
    onBackdatedCreated: (lease, propertyToday) => {
      backfill.open(lease, propertyToday, panel);
      return refresh();
    },
    onAlternate: (intent, lease, changes) => {
      if (intent === "termination") {
        terminate.open(lease, vm.property_today, changes.end_date, vm.filing_actions?.termination);
      } else {
        form.open({
          lease: null, apartments: vm.apartments, defaultCurrency: vm.base_currency || "EUR",
          propertyToday: vm.property_today, allowedStrategies: vm.allowed_strategies,
          filingAction: vm.filing_actions?.new_lease,
          prefill: {
            apartmentUuid: lease.apartment_uuid, monthlyRent: changes.monthly_rent ?? lease.monthly_rent,
            currency: changes.currency ?? lease.currency,
          },
        });
      }
    },
  });
  const oilSettlement = createOilSettlementDialog({ hostContainer: dialogHost, onSaved: refresh });
  const terminate = createLeaseSettlementDialog({
    hostContainer: dialogHost,
    onSaved: refresh,
  });
  const rentPayment = createRentPaymentDialog({
    hostContainer: dialogHost, formatCoverage: formatRentCoverage,
    onCommitted: () => refresh({ reuseLeases: true }),
  });

  function openLeaseEditor(lease, filingChange) {
    form.open({
      lease, apartments: vm.apartments, defaultCurrency: vm.base_currency || "EUR",
      propertyToday: vm.property_today, countryCode: vm.country_code, filingChange,
    });
  }
  const paymentProfiles = createPaymentProfilesDialog({ hostContainer: dialogHost });
  const tabs = Object.keys(TABS);
  const buttons = tabs.map((tab, index) => createEl("button", {
    id: `lease-tab-${tab}`, role: "tab", type: "button", className: "page-tab", "aria-controls": panel.id,
    onClick: () => selectTab(tab),
    onKeydown: (event) => {
      const positions = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: tabs.length - 1 };
      if (!Object.hasOwn(positions, event.key)) return;
      event.preventDefault();
      const next = (positions[event.key] + tabs.length) % tabs.length;
      selectTab(tabs[next]);
      buttons[next].focus();
    },
  }));
  setChildren(tablist, buttons);

  function selectTab(tab) {
    if (tab === route.tab) return;
    route.tab = tab;
    writeRoute(route);
    renderTabs();
    renderToolbar();
    refresh({ reuseLeases: true });
  }

  function renderTabs() {
    tablist.setAttribute("aria-label", t("nav.leases"));
    buttons.forEach((button, index) => {
      const selected = tabs[index] === route.tab;
      button.textContent = t(TABS[tabs[index]]);
      button.setAttribute("aria-pressed", String(selected));
      button.setAttribute("aria-selected", String(selected));
      button.tabIndex = selected ? 0 : -1;
    });
    panel.setAttribute("aria-labelledby", `lease-tab-${route.tab}`);
  }

  function missingApartment() {
    return route.apartment && !vm.apartments.some((apt) => apt.public_uuid === route.apartment);
  }

  function filterLeases(isPast) {
    const { year, month } = store.getState();
    const period = `${year}-${String(month).padStart(2, "0")}`;
    const candidates = isPast ? vm.past_leases : [...vm.active_leases, ...vm.past_leases];
    return candidates.filter((lease) => {
      if (route.apartment && lease.apartment_uuid !== route.apartment) return false;
      // Contract dates are inclusive, including a lease that ends on the first day.
      return isPast || (lease.start_date.slice(0, 7) <= period
        && (!lease.end_date || lease.end_date.slice(0, 7) >= period));
    });
  }

  function renderToolbar() {
    const aptSelect = vm && createEl("select", {
      id: "leases-apt-filter", className: "form-control", "aria-label": t("leases.filter_apartment"),
      onChange: (event) => {
        route.apartment = event.target.value;
        writeRoute(route);
        event.target.querySelector("option:disabled")?.remove();
        refresh({ reuseLeases: true });
      },
    }, [
      createEl("option", { value: "", selected: !route.apartment, text: t("leases.all_apartments") }),
      missingApartment() ? createEl("option", {
        value: route.apartment, selected: true, disabled: true, text: t("rent_ledger.apartment_unavailable"),
      }) : null,
      ...vm.apartments.map((apt) => createEl("option", {
        value: apt.public_uuid, selected: route.apartment === apt.public_uuid,
        text: apt.floor ? `${apt.name} (${apt.floor})` : apt.name,
      })),
    ]);
    const canCreate = route.tab === "leases" && vm?.can_write && vm.apartments.some((apt) => apt.can_write);
    setChildren(toolbar, [
      createEl("div", { className: "page-header-main" }, [
        createEl("h1", { text: t("nav.leases") }),
        vm ? createEl("p", { className: "text-sm text-secondary", text: vm.building_name }) : null,
      ]),
      createEl("div", { className: "page-header-actions" }, [
        aptSelect,
        canCreate ? createEl("button", {
          type: "button", className: "btn btn-primary", "data-guide-id": "leases-add-btn",
          text: t("leases.add_btn"),
          onClick: () => form.open({
            lease: null, apartments: vm.apartments, defaultCurrency: vm.base_currency || "EUR",
            propertyToday: vm.property_today, allowedStrategies: vm.allowed_strategies,
            filingAction: vm.filing_actions?.new_lease,
          }),
        }) : null,
      ]),
    ]);
  }

  function renderLeaseList() {
    const isPast = route.tab === "history";
    const leases = filterLeases(isPast);
    const handlers = {
      isPast,
      propertyToday: vm.property_today,
      onEdit: openLeaseEditor,
      onTerminate: (lease) => terminate.open(lease, vm.property_today, undefined, vm.filing_actions?.termination),
      onMoveIn: (lease) => oilSettlement.open({ lease, buildingUuid: vm.building_uuid, settlementType: "move_in" }),
      onMoveOut: (lease) => oilSettlement.open({ lease, buildingUuid: vm.building_uuid, settlementType: "move_out" }),
      onBackfill: (lease, trigger) => backfill.open(lease, vm.property_today, trigger),
    };
    const heading = createEl("div", { className: "cluster" }, [
      createEl("h2", { text: t(isPast ? "leases.past_title" : "leases.active_title") }),
      createEl("span", { className: "badge badge-neutral num", text: String(leases.length) }),
    ]);
    return createEl("section", {
      className: "card stack-sm lease-list-section",
      "data-guide-id": isPast ? "leases-past-section" : "leases-active-section",
    }, leases.length
        ? [createTableWithViewToggle({
          tableKey: isPast ? "leases_history" : "leases_active",
          leftContent: heading,
          tableEl: buildLeaseTable(leases, getLanguage(), handlers),
          guideId: isPast ? "leases-history-density-toggle" : "leases-active-density-toggle",
        })]
        : [heading, createEl("p", { className: "text-secondary", text: t(isPast ? "leases.no_past_leases" : "leases.no_active_leases") })]);
  }

  function rentSummaryOptions() {
    return {
      currency, baseCurrency: vm.base_currency, lang: getLanguage(),
      onCurrencyChange: (value) => {
        currency = value;
        renderPanel();
        panel.querySelector("[data-rent-summary] select")?.focus();
      },
    };
  }

  function renderPanel() {
    const pending = !loadError && Boolean(store.getState().buildingUuid)
      && (!vm || (route.tab === "rent" && !missingApartment() && !rent));
    panel.setAttribute("aria-busy", String(pending));
    if (loadError) {
      setChildren(panel, [createEl("section", { className: "card stack" }, [
        createEl("p", { className: "text-secondary", role: "alert", text: loadError.userMessage || t("errors.unknown_error") }),
        createEl("button", { type: "button", className: "btn btn-primary", text: t("actions.retry"), onClick: refresh }),
      ])]);
    } else if (!store.getState().buildingUuid || (vm && missingApartment())) {
      setChildren(panel, [createEl("p", {
        className: "card text-secondary",
        text: t(vm ? "rent_ledger.apartment_unavailable" : "topbar.select_building_hint"),
      })]);
    } else if (pending) {
      renderSkeleton(panel, 2, "card");
    } else if (route.tab === "rent") {
      setChildren(panel, renderRentTab(rent, {
        ...rentSummaryOptions(),
        onReviewChanged: refresh,
        onPayment: (options) => rentPayment.open({
          ...options, propertyToday: vm.property_today, fallbackFocus: panel,
        }),
        onPaymentProfiles: (targetUuid, trigger) => paymentProfiles.open(targetUuid, trigger, { rentOnly: true }),
      }));
    } else {
      setChildren(panel, [renderLeaseList()]);
    }
  }

  async function refresh({ reuseLeases = false } = {}) {
    if (disposed) return;
    activeController?.abort();
    const state = store.getState();
    const controller = new AbortController();
    activeController = controller;
    const { signal } = controller;
    const isCurrent = () => !disposed && activeController === controller && !signal.aborted;
    if (!reuseLeases) vm = null;
    rent = null;
    loadError = null;
    if (!vm) renderToolbar();
    renderPanel();
    if (!state.buildingUuid) return;

    try {
      const needsRent = route.tab === "rent" && (!vm || !missingApartment());
      const [leaseResult, rentResult] = await Promise.allSettled([
        vm ? Promise.resolve(vm) : fetchLeases({ buildingUuid: state.buildingUuid }, { signal }),
        needsRent ? fetchRentTab({ state, apartmentUuid: route.apartment, signal }) : null,
      ]);
      if (!isCurrent()) return;
      if (leaseResult.status === "rejected") throw leaseResult.reason;
      if (!vm) {
        vm = leaseResult.value;
        renderToolbar();
        if (route.filingLease) {
          const lease = [...vm.active_leases, ...vm.past_leases].find(
            (item) => item.can_write && item.public_uuid === route.filingLease,
          );
          const filingChange = route.filingChange;
          route.filingLease = route.filingChange = null;
          const url = new URL(location.href);
          const params = new URLSearchParams(url.hash.split("?")[1]);
          params.delete("lease");
          params.delete("filing");
          url.hash = params.size ? `leases?${params}` : "leases";
          history.replaceState(history.state, "", url);
          if (lease) openLeaseEditor(lease, filingChange);
        }
      }
      if (rentResult.status === "rejected" && !missingApartment()) throw rentResult.reason;
      const data = rentResult.value;
      if (data) {
        rent = data;
        if (currency && !data.totals.has(currency)) currency = "";
        void data.receipts.then((result) => {
          if (!isCurrent() || rent !== data) return;
          Object.assign(data, result);
          const summary = panel.querySelector("[data-rent-summary]");
          if (!summary) return;
          const restoreFocus = summary.contains(document.activeElement);
          setChildren(summary, renderRentSummary(data, rentSummaryOptions()));
          if (restoreFocus) summary.querySelector("select")?.focus();
        });
      }
    } catch (error) {
      if (!isCurrent() || (error instanceof ApiError && error.isAborted)) return;
      loadError = error instanceof ApiError ? error : {};
    }
    renderPanel();
  }

  function reloadScope() {
    for (const dialog of dialogHost.querySelectorAll("dialog[open]")) closeDialog(dialog);
    refresh();
  }

  const offBuilding = store.on("buildingChanged", reloadScope);
  const offRole = store.on("roleChanged", reloadScope);
  const offPeriod = store.on("periodChanged", () => {
    rentPayment.close();
    refresh({ reuseLeases: true });
  });
  const offLang = onLanguageChange(() => {
    renderTabs();
    renderToolbar();
    renderPanel();
  });

  renderTabs();
  refresh();

  return () => {
    disposed = true;
    activeController?.abort();
    offBuilding();
    offRole();
    offPeriod();
    offLang();
    form.destroy();
    terminate.destroy();
    oilSettlement.destroy();
    backfill.destroy();
    rentPayment.destroy();
    paymentProfiles.destroy();
  };
}
