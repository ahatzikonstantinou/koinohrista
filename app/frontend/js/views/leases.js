/**
 * Koinohrista v2 — Leases & Roommates/Payers View (Vanilla ES6+).
 * Displays active and past leases with Table-to-Card (<768px), apartment filter,
 * stable `data-guide-id` hooks, and native `<dialog>` modals for lease lifecycle & payers.
 */

import { ApiError, fetchLeases } from "../core/api.js";
import { formatLocalizedDate, getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createEl, renderSkeleton, setChildren } from "../core/ui_primitives.js";
import { formatCurrency } from "../utils.js";
import {
  createLeaseFormDialog,
  createLeasePayersDialog,
  createLeaseRenewDialog,
  createLeaseTerminateDialog,
} from "./_lease_modals.js";

const STATUS_BADGE_MAP = {
  active: "badge badge-success",
  upcoming: "badge badge-info",
  expired: "badge badge-warning",
  terminated: "badge badge-neutral",
};

function buildLeaseTable(leases, lang, { onEdit, onRenew, onTerminate, onPayers, isPast = false }) {
  const rows = leases.map((ls) => {
    const cur = ls.currency || "EUR";
    const periodText = `${formatLocalizedDate(ls.start_date, lang)} — ${
      ls.end_date ? formatLocalizedDate(ls.end_date, lang) : t("leases.open_ended")
    }`;
    const payersCount = Array.isArray(ls.payers) ? ls.payers.length : 0;

    const actionBtns = [];
    if (ls.can_write) {
      actionBtns.push(
        createEl("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          text: t("actions.edit"),
          onClick: () => onEdit(ls),
        }),
        createEl("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          text: t("leases.payers_btn", { count: payersCount }),
          onClick: () => onPayers(ls),
        }),
      );
      if (!isPast && ls.is_active) {
        actionBtns.push(
          createEl("button", {
            type: "button",
            className: "btn btn-secondary btn-sm",
            text: t("leases.renew_btn"),
            onClick: () => onRenew(ls),
          }),
          createEl("button", {
            type: "button",
            className: "btn btn-danger btn-sm",
            text: t("leases.terminate_btn"),
            onClick: () => onTerminate(ls),
          }),
        );
      }
    }

    return createEl("tr", { "data-lease-uuid": ls.public_uuid }, [
      createEl("td", { "data-label": t("leases.apartment_label"), text: ls.apartment_name }),
      createEl("td", { "data-label": t("leases.tenant_label"), text: ls.tenant_name || "—" }),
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

/**
 * Mount the Leases & Lease Payers view inside `root`.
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
  let selectedApartmentUuid = "";
  let lastVm = null;

  const formDialog = createLeaseFormDialog({ hostContainer: dialogHost, onSaved: loadLeases });
  const renewDialog = createLeaseRenewDialog({ hostContainer: dialogHost, onSaved: loadLeases });
  const terminateDialog = createLeaseTerminateDialog({ hostContainer: dialogHost, onSaved: loadLeases });
  const payersDialog = createLeasePayersDialog({ hostContainer: dialogHost, onSaved: loadLeases });

  function renderView(vm) {
    if (unmounted || !vm) return;
    const lang = getLanguage();
    const writableApts = (vm.apartments || []).filter((a) => a.can_write);
    const canCreate = Boolean(vm.can_write && writableApts.length > 0);

    const aptSelect = createEl(
      "select",
      {
        id: "leases-apt-filter",
        "aria-label": t("leases.filter_apartment"),
        onChange: () => {
          selectedApartmentUuid = aptSelect.value;
          loadLeases();
        },
      },
      [
        createEl("option", { value: "", selected: !selectedApartmentUuid, text: t("leases.all_apartments") }),
        ...(vm.apartments || []).map((a) =>
          createEl("option", {
            value: a.public_uuid,
            selected: selectedApartmentUuid === a.public_uuid,
            text: a.floor ? `${a.name} (${a.floor})` : a.name,
          }),
        ),
      ],
    );

    const toolbar = createEl("section", { className: "view-toolbar", "data-guide-id": "leases-header" }, [
      createEl("div", {}, [
        createEl("h1", { text: t("nav.leases") }),
        createEl("p", { className: "text-sm text-secondary", style: { marginBlockEnd: "0" }, text: vm.building_name }),
      ]),
      createEl("div", { className: "cluster" }, [
        aptSelect,
        canCreate
          ? createEl("button", {
              type: "button",
              className: "btn btn-primary",
              "data-guide-id": "leases-add-btn",
              text: t("leases.add_btn"),
              onClick: () =>
                formDialog.open({
                  lease: null,
                  apartments: vm.apartments || [],
                  defaultCurrency: vm.base_currency || "EUR",
                }),
            })
          : null,
      ]),
    ]);

    const handlers = {
      onEdit: (ls) => formDialog.open({ lease: ls, apartments: vm.apartments || [], defaultCurrency: vm.base_currency || "EUR" }),
      onRenew: (ls) => renewDialog.open(ls),
      onTerminate: (ls) => terminateDialog.open(ls),
      onPayers: (ls) => payersDialog.open(ls),
    };

    const activeSection = createEl("section", { className: "card stack", "data-guide-id": "leases-active-section" }, [
      createEl("div", { className: "card-header", style: { marginBlockEnd: "0" } }, [
        createEl("h2", { style: { marginBlockEnd: "0" }, text: t("leases.active_title") }),
        createEl("span", { className: "badge badge-neutral num", text: String(vm.active_leases.length) }),
      ]),
      vm.active_leases.length > 0
        ? buildLeaseTable(vm.active_leases, lang, handlers)
        : createEl("p", { className: "text-secondary", style: { marginBlockEnd: "0" }, text: t("leases.no_active_leases") }),
    ]);

    const pastSection = createEl(
      "details",
      { className: "disclosure", "data-guide-id": "leases-past-section" },
      [
        createEl("summary", {}, [
          createEl("span", { text: t("leases.past_title") }),
          createEl("span", { className: "badge badge-neutral num", text: String(vm.past_leases.length) }),
        ]),
        vm.past_leases.length > 0
          ? buildLeaseTable(vm.past_leases, lang, { ...handlers, isPast: true })
          : createEl("p", { className: "text-secondary", style: { marginBlockEnd: "0" }, text: t("leases.no_past_leases") }),
      ],
    );

    setChildren(mainArea, [toolbar, activeSection, pastSection]);
  }

  async function loadLeases() {
    if (unmounted) return;
    const state = store.getState();
    if (!state.buildingUuid) return;

    if (activeController) {
      activeController.abort();
    }
    const controller = new AbortController();
    activeController = controller;
    renderSkeleton(mainArea, 2, "card");

    try {
      const vm = await fetchLeases(
        { buildingUuid: state.buildingUuid, apartmentUuid: selectedApartmentUuid || null },
        { signal: controller.signal },
      );
      if (unmounted || controller.signal.aborted) return;
      lastVm = vm;
      renderView(vm);
    } catch (err) {
      if (err instanceof ApiError && err.isAborted) return;
      if (unmounted) return;
      setChildren(mainArea, [
        createEl("section", { className: "card stack" }, [
          createEl("h1", { text: t("nav.leases") }),
          createEl("p", {
            className: "text-secondary",
            text: err instanceof ApiError ? err.userMessage : t("errors.unknown_error"),
          }),
          createEl("div", { className: "cluster" }, [
            createEl("button", { type: "button", className: "btn btn-primary", text: t("actions.retry"), onClick: loadLeases }),
          ]),
        ]),
      ]);
    }
  }

  const offBuilding = store.on("buildingChanged", () => {
    selectedApartmentUuid = "";
    loadLeases();
  });
  const offRole = store.on("roleChanged", loadLeases);
  const offLang = onLanguageChange(() => {
    if (lastVm) renderView(lastVm);
  });

  await loadLeases();

  return () => {
    unmounted = true;
    activeController?.abort();
    offBuilding();
    offRole();
    offLang();
    formDialog.destroy();
    renewDialog.destroy();
    terminateDialog.destroy();
    payersDialog.destroy();
  };
}
