/**
 * Koinohrista v2 — Expenses, Provider Payments & Earmarked Advances View (Vanilla ES6+).
 */

import {
  ApiError,
  deleteExpense,
  fetchAdvanceRequests,
  fetchExpenses,
  issueExpense,
  uploadExpenseReceipt,
} from "../core/api.js";
import { getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createEl, createInfoIconSvg, renderSkeleton, setChildren, showToast } from "../core/ui_primitives.js";
import { createTableWithViewToggle } from "../core/view_mode_toggle.js";
import { openExpenseFormDialog, openExpenseSplitDialog } from "./_expenses_modals.js";
import { createOilSettlementDialog } from "./_oil_settlement_dialog.js";
import { openAdvanceDraftDialog, renderAdvancesSection } from "./_expenses_advances.js";
import { openProviderPaymentsDialog } from "./_expenses_provider_dialog.js";
import { FILTER_KEYS, buildExpensesTable, buildFilterCountLabel, filterItems, openExpensePaymentDialog } from "./_expenses_renderers.js";
import { PENDING_EXPENSE_CREATE_KEY } from "../_shell_controls.js";

function buildSplitHelpPopover() {
  const popoverId = "expenses-split-help-popover";
  const titleId = `${popoverId}-title`;
  const helpBtn = createEl("button", {
    type: "button",
    className: "field-help-btn",
    popovertarget: popoverId,
    "aria-label": t("expenses.split_help_aria"),
    title: t("expenses.split_help_aria"),
  }, [createInfoIconSvg()]);
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    popovertarget: popoverId,
    popovertargetaction: "hide",
    "aria-label": t("actions.close"),
    text: "×",
  });
  const popoverEl = createEl("div", {
    id: popoverId,
    className: "field-help-popover",
    popover: "auto",
    role: "dialog",
    "aria-labelledby": titleId,
  }, [
    createEl("div", { className: "stack" }, [
      createEl("div", { className: "field-help-header" }, [
        createEl("h3", { id: titleId, text: t("expenses.split_help_title") }),
        closeBtn,
      ]),
      createEl("p", { className: "text-secondary", text: t("expenses.split_help_summary") }),
      createEl("ul", { className: "field-help-list" }, [
        createEl("li", {}, [createEl("strong", { text: `${t("expenses.split_help_item_mixed_title")}: ` }), t("expenses.split_help_item_mixed_desc")]),
        createEl("li", {}, [createEl("strong", { text: `${t("expenses.split_help_item_payer_title")}: ` }), t("expenses.split_help_item_payer_desc")]),
      ]),
      createEl("p", { className: "field-help-note", text: t("expenses.split_help_note") }),
    ]),
  ]);
  return { helpBtn, popoverEl };
}

export function mountExpensesTab({ root, store }) {
  const mainArea = createEl("div", { className: "stack" });
  const dialogHost = createEl("div", {});
  const receiptInput = createEl("input", {
    type: "file",
    accept: "application/pdf,image/jpeg,image/png,image/webp",
    hidden: true,
  });
  setChildren(root, [mainArea, dialogHost, receiptInput]);

  let unmounted = false;
  let requestId = 0;
  let createRequested = false;
  let activeTab = "expenses";
  const filterKeys = FILTER_KEYS.filter((key) => key !== "all");
  const activeFilters = new Set(filterKeys);
  let activeStatus = "";
  let advanceStatusFilter = "";
  let advanceScope = "all";
  let advanceFrom = "";
  let advanceTo = "";
  let advanceError = "";
  let advanceRespFilter = "";
  let activeScope = "period";
  let dateFrom = "";
  let dateTo = "";
  let lastVm = null;
  let lastAdvances = [];
  let pendingUploadUuid = null;
  const oilSettlementDialog = createOilSettlementDialog({
    hostContainer: root,
    onSaved: () => loadAndRender(),
  });

  receiptInput.addEventListener("change", async () => {
    const file = receiptInput.files?.[0];
    const targetUuid = pendingUploadUuid;
    receiptInput.value = "";
    pendingUploadUuid = null;
    if (!file || !targetUuid) return;
    const formData = new FormData();
    formData.append("file", file);
    try {
      await uploadExpenseReceipt(targetUuid, formData);
      showToast(t("expenses.receipt_uploaded_toast"), { variant: "success" });
      await loadAndRender();
    } catch (err) {
      showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
    }
  });

  function buildScopeControls() {
    const forAdvances = activeTab === "advances";
    const selected = forAdvances ? advanceScope : activeScope;
    const scopeBtns = ["period", "range", "all"].map((sc) =>
      createEl("button", {
        type: "button",
        className: "scope-pill",
        "aria-pressed": String(selected === sc),
        text: t(`period_filter.${sc}`),
        onClick: () => {
          if (selected === sc) return;
          if (forAdvances) { advanceScope = sc; renderView(); }
          else { activeScope = sc; loadAndRender(); }
        },
      }),
    );
    const controls = [createEl("div", { className: "scope-segmented" }, scopeBtns)];
    if (selected === "range") {
      controls.push(
        createEl("input", {
          type: "date", className: "input-sm", "aria-label": t("period_filter.from"),
          title: t("period_filter.from"), value: forAdvances ? advanceFrom : dateFrom,
          onChange: (ev) => {
            if (forAdvances) { advanceFrom = ev.target.value || ""; renderView(); }
            else { dateFrom = ev.target.value || ""; loadAndRender(); }
          },
        }),
        createEl("input", {
          type: "date", className: "input-sm", "aria-label": t("period_filter.to"),
          title: t("period_filter.to"), value: forAdvances ? advanceTo : dateTo,
          onChange: (ev) => {
            if (forAdvances) { advanceTo = ev.target.value || ""; renderView(); }
            else { dateTo = ev.target.value || ""; loadAndRender(); }
          },
        }),
      );
    }
    return controls;
  }

  function filterAdvancesByScope(advances, state) {
    return advances.filter((req) => {
      if (advanceStatusFilter && req.status !== advanceStatusFilter) return false;
      if (advanceRespFilter && req.payer_responsibility !== advanceRespFilter) return false;
      if (advanceScope === "all") return true;
      const rawDate = (req.due_date || req.issued_at || req.settled_at || req.created_at || "").slice(0, 10);
      if (!rawDate) return true;
      if (advanceScope === "period") {
        const prefix = `${state.year}-${String(state.month).padStart(2, "0")}`;
        return rawDate.startsWith(prefix);
      }
      if (advanceScope === "range") {
        if (advanceFrom && rawDate < advanceFrom) return false;
        if (advanceTo && rawDate > advanceTo) return false;
      }
      return true;
    });
  }

  function renderExpensesBody(vm, lang) {
    const filterBtns = FILTER_KEYS.map((key) =>
      createEl("button", {
        type: "button",
        className: "filter-pill",
        "aria-pressed": String(key === "all" ? activeFilters.size === filterKeys.length : activeFilters.has(key)),
        text: buildFilterCountLabel(vm, key),
        onClick: () => {
          if (key === "all") {
            if (activeFilters.size === filterKeys.length) activeFilters.clear();
            else filterKeys.forEach((filter) => activeFilters.add(filter));
          } else if (activeFilters.has(key)) {
            activeFilters.delete(key);
          } else {
            activeFilters.add(key);
          }
          renderView();
          mainArea.querySelector(`[data-expense-filter="${key}"]`)?.focus();
        },
        "data-expense-filter": key,
      }),
    );

    const statusSelect = createEl("select", {
      className: "input-sm",
      "aria-label": t("expenses.col_status"),
      "data-filter": "status",
      onChange: (ev) => { activeStatus = ev.target.value || ""; loadAndRender(); },
    }, [
      createEl("option", { value: "", selected: activeStatus === "", text: t("finance_v2.filter_all") }),
      createEl("option", { value: "draft", selected: activeStatus === "draft", text: t("finance_v2.advance_status_draft") }),
      createEl("option", { value: "issued", selected: activeStatus === "issued", text: t("finance_v2.advance_status_issued") }),
    ]);

    const toolbar = createEl("section", { className: "card filter-toolbar", "data-guide-id": "expenses-filters" }, [
      createEl("div", { className: "filter-pills expense-filters" }, filterBtns),
      createEl("div", { className: "cluster" }, [
        createEl("label", { className: "filter-select-group" }, [
          createEl("span", { text: t("expenses.col_status") }),
          statusSelect,
        ]),
        ...buildScopeControls(),
      ]),
    ]);

    const filtered = filterItems(vm.items, activeFilters);
    const showActions = !["unit_owner", "co_owner"].includes(vm.active_role);
    const content = filtered.length > 0
      ? buildExpensesTable(filtered, lang, {
          showActions, dialogHost,
          onEdit: (item) =>
            openExpenseFormDialog({
              dialogHost, buildingUuid: vm.building_uuid, year: item.billing_year, month: item.billing_month,
              item, allocationProfiles: vm.allocation_profiles || [], apartments: vm.apartments || [],
              canWriteBuilding: vm.can_write_building, canWriteOwnership: vm.can_write_ownership,
              onSaved: () => loadAndRender(),
            }),
          onSplit: (item) =>
            openExpenseSplitDialog({
              dialogHost, item, allocationProfiles: vm.allocation_profiles || [],
              apartments: vm.apartments || [], onSaved: () => loadAndRender(),
            }),
          onEditOil: (item) => oilSettlementDialog.open({
            buildingUuid: vm.building_uuid, leaseUuid: item.lease_uuid || null,
            settlementUuid: item.oil_settlement_uuid, originType: item.origin_type,
            allocationProfiles: vm.allocation_profiles || [],
            currency: item.base_currency || vm.base_currency,
          }),
          onRecordPayment: (item) => openExpensePaymentDialog({
            dialogHost, buildingUuid: vm.building_uuid, item, onSaved: () => loadAndRender(),
          }),
          onUploadReceipt: (item) => {
            pendingUploadUuid = item.public_uuid;
            receiptInput.click();
          },
          onDelete: async (item) => {
            if (!window.confirm(t("expenses.delete_confirm"))) return;
            try {
              await deleteExpense(item.public_uuid);
              showToast(t("expenses.deleted_toast"), { variant: "success" });
              await loadAndRender();
            } catch (err) {
              showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
            }
          },
        })
      : createEl("div", { className: "card empty-state" }, [
          createEl("p", { className: "text-muted", text: t("expenses.empty_state") }),
        ]);

    if (filtered.length > 0) {
      for (const item of filtered) {
        const actionsWrap = content.querySelector(`tr[data-expense-uuid="${item.public_uuid}"] td[data-label="${t("expenses.col_actions")}"] .cluster`);
        if (!actionsWrap) continue;
        if (item.can_write && item.status === "draft" && item.bill_date) {
          actionsWrap.prepend(createEl("button", {
            type: "button", className: "btn btn-primary btn-sm", "data-action": "issue-expense",
            text: t("expenses.issue_draft"),
            onClick: async () => {
              try {
                await issueExpense(item.public_uuid);
                showToast(t("expenses.saved_toast"), { variant: "success" });
                await loadAndRender();
              } catch (err) {
                showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
              }
            },
          }));
        }
        if (item.status !== "void" && (item.can_write || actionsWrap.childElementCount > 0)) {
          actionsWrap.append(createEl("button", {
            type: "button", className: "btn btn-secondary btn-sm", "data-action": "provider-payment",
            text: t("finance_v2.record_provider_payment"),
            onClick: () => openProviderPaymentsDialog({ dialogHost, item, onSaved: () => loadAndRender() }),
          }));
        }
      }
    }

    return createEl("div", { className: "stack" }, [
      toolbar,
      filtered.length > 0
        ? createTableWithViewToggle({
          tableKey: "expenses_list",
          tableEl: content,
          guideId: "expenses-list-density-toggle",
        })
        : content,
    ]);
  }

  function renderView() {
    if (unmounted || !lastVm) return;
    const vm = lastVm;
    const lang = getLanguage();
    const state = store.getState();

    const headerActions = [
      createEl("button", {
        type: "button",
        className: Number(vm.pending_ocr_jobs_count) > 0 ? "btn btn-warning" : "btn btn-secondary",
        "data-guide-id": "expenses-ocr-cta",
        text: t("expenses.ocr_queue_cta", { count: vm.pending_ocr_jobs_count || 0 }),
        onClick: () => { globalThis.window.location.hash = "#ingestion"; },
      }),
    ];
    if (vm.can_write_building) {
      headerActions.push(createEl("button", {
        type: "button", className: "btn btn-secondary", "data-action": "header-add-advance",
        text: t("finance_v2.advance_add_btn"),
        onClick: () => openAdvanceDraftDialog({
          dialogHost, buildingUuid: vm.building_uuid,
          allAdvances: lastAdvances,
          onSaved: () => {
            activeTab = "advances";
            advanceScope = "all";
            advanceStatusFilter = "";
            advanceRespFilter = "";
            return loadAndRender();
          },
        }),
      }));
    }
    if (vm.can_write) {
      headerActions.push(createEl("button", {
        type: "button", className: "btn btn-primary", "data-guide-id": "expenses-add-btn",
        text: t("expenses.add_btn"),
        onClick: () => openExpenseFormDialog({
          dialogHost, buildingUuid: vm.building_uuid, year: state.year, month: state.month, currency: vm.base_currency,
          allocationProfiles: vm.allocation_profiles || [], apartments: vm.apartments || [],
          canWriteBuilding: vm.can_write_building, canWriteOwnership: vm.can_write_ownership,
          onSaved: () => loadAndRender(),
        }),
      }));
    }

    const splitHelp = buildSplitHelpPopover();
    const header = createEl("section", { className: "page-header" }, [
      createEl("div", { className: "page-header-main" }, [
        createEl("p", { className: "section-subtitle" }, [
          t("expenses.subtitle_prefix"),
          createEl("span", { className: "field-label-row", style: "display:inline-flex;vertical-align:baseline;gap:0.25rem;" }, [
            createEl("strong", { text: t("expenses.subtitle_split_term") }),
            splitHelp.helpBtn,
          ]),
          t("expenses.subtitle_suffix"),
          splitHelp.popoverEl,
        ]),
      ]),
      createEl("div", { className: "page-header-actions" }, headerActions),
    ]);

    const tabBar = createEl("div", { className: "oil-subtabs", role: "tablist" }, [
      createEl("button", {
        type: "button", role: "tab", "aria-selected": String(activeTab === "expenses"),
        "data-tab": "expenses",
        className: activeTab === "expenses" ? "oil-subtab-btn is-active" : "oil-subtab-btn",
        text: `${t("finance_v2.tab_expenses_list")} (${vm.items?.length || 0})`,
        onClick: () => { activeTab = "expenses"; renderView(); },
      }),
      createEl("button", {
        type: "button", role: "tab", "aria-selected": String(activeTab === "advances"),
        "data-tab": "advances",
        className: activeTab === "advances" ? "oil-subtab-btn is-active" : "oil-subtab-btn",
        text: advanceError ? t("finance_v2.tab_advances_list") : `${t("finance_v2.tab_advances_list")} (${lastAdvances.length})`,
        onClick: () => { activeTab = "advances"; renderView(); },
      }),
    ]);

    const body = activeTab === "advances"
      ? advanceError ? createEl("div", { className: "alert alert-danger", role: "alert", text: advanceError }) : renderAdvancesSection({
          advances: filterAdvancesByScope(lastAdvances, state),
          statusFilter: advanceStatusFilter,
          onStatusFilter: (st) => { advanceStatusFilter = st; renderView(); },
          allAdvances: lastAdvances,
          respFilter: advanceRespFilter,
          onRespFilter: (r) => { advanceRespFilter = r; renderView(); },
          scopeControls: buildScopeControls(),
          canWriteBuilding: Boolean(vm.can_write_building),
          buildingUuid: vm.building_uuid,
          dialogHost,
          onSaved: () => loadAndRender(),
        })
      : renderExpensesBody(vm, lang);

    setChildren(mainArea, [header, tabBar, body]);
  }

  async function loadAndRender() {
    if (unmounted) return;
    const loadId = ++requestId;
    const state = store.getState();
    lastVm = null;
    if (!state.buildingUuid) return;
    renderSkeleton(mainArea, 4, "card");
    try {
      const [vm, advances] = await Promise.all([
        fetchExpenses({
          buildingUuid: state.buildingUuid,
          year: state.year,
          month: activeScope === "period" ? state.month : null,
          scope: activeScope,
          dateFrom: activeScope === "range" && dateFrom ? dateFrom : null,
          dateTo: activeScope === "range" && dateTo ? dateTo : null,
          status: activeStatus || null,
        }),
        fetchAdvanceRequests({ buildingUuid: state.buildingUuid }).catch((error) => ({ error })),
      ]);
      if (unmounted || loadId !== requestId) return;
      lastVm = vm;
      advanceError = Array.isArray(advances) ? "" : advances?.error?.userMessage || t("errors.unknown_error");
      lastAdvances = Array.isArray(advances) ? advances : [];
      renderView();
      if (createRequested) openCreateFromFab();
    } catch (err) {
      if (unmounted || loadId !== requestId) return;
      setChildren(mainArea, [
        createEl("div", { className: "alert alert-danger" }, [
          createEl("span", { text: err instanceof ApiError ? err.userMessage : t("errors.unknown_error") }),
        ]),
      ]);
    }
  }

  const unsubPeriod = store.on("periodChanged", () => loadAndRender());
  const unsubBuilding = store.on("buildingChanged", () => loadAndRender());
  const unsubLang = onLanguageChange(() => renderView());

  const openCreateFromFab = () => {
    if (unmounted || !lastVm) return;
    createRequested = false;
    try {
      globalThis.sessionStorage?.removeItem(PENDING_EXPENSE_CREATE_KEY);
    } catch {
      // Ignore sessionStorage restrictions.
    }
    if (!lastVm.can_write) return;
    const state = store.getState();
    openExpenseFormDialog({
      dialogHost, buildingUuid: lastVm.building_uuid, year: state.year, month: state.month, currency: lastVm.base_currency,
      allocationProfiles: lastVm.allocation_profiles || [], apartments: lastVm.apartments || [],
      canWriteBuilding: lastVm.can_write_building, canWriteOwnership: lastVm.can_write_ownership,
      onSaved: () => loadAndRender(),
    });
  };
  const onExpenseCreateRequested = () => {
    createRequested = true;
    openCreateFromFab();
  };
  globalThis.window?.addEventListener("expenseCreateRequested", onExpenseCreateRequested);
  try {
    createRequested = globalThis.sessionStorage?.getItem(PENDING_EXPENSE_CREATE_KEY) === "1";
  } catch {
    // Ignore sessionStorage restrictions.
  }

  void loadAndRender();
  return () => {
    unmounted = true;
    unsubPeriod();
    unsubBuilding();
    unsubLang();
    oilSettlementDialog.destroy();
    globalThis.window?.removeEventListener("expenseCreateRequested", onExpenseCreateRequested);
  };
}
