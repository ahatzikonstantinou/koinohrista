/**
 * Koinohrista v2 — Expenses & Receipts View (Vanilla ES6+).
 * Responds to `periodChanged` & `buildingChanged`, supports Silo-scoped filters
 * (all / common_charge / specific_bill / future / unpaid_provider), Table-to-Card
 * (<768px), OCR queue CTA (#ingestion), receipt upload/download, 1-to-N Split,
 * and stable `data-guide-id` hooks outside `<dialog>`.
 */

import {
  ApiError,
  deleteExpense,
  fetchExpenses,
  uploadExpenseReceipt,
} from "../core/api.js";
import { formatLocalizedDate, getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createEl, renderSkeleton, setChildren, showToast } from "../core/ui_primitives.js";
import { formatCurrency } from "../utils.js";
import { openExpenseFormDialog, openExpenseSplitDialog } from "./_expenses_modals.js";
import { PENDING_EXPENSE_CREATE_KEY } from "../_shell_controls.js";

const FILTER_KEYS = ["all", "common", "specific", "future", "unpaid_provider"];

function filterItems(items, activeFilter) {
  if (!Array.isArray(items)) {
    return [];
  }
  switch (activeFilter) {
    case "common":
      return items.filter((item) => item.bill_type === "common_charge");
    case "specific":
      return items.filter((item) => item.bill_type === "specific_bill");
    case "future":
      return items.filter((item) => Boolean(item.is_future));
    case "unpaid_provider":
      return items.filter((item) => !item.is_provider_paid);
    default:
      return items;
  }
}

function buildFilterCountLabel(vm, key) {
  const baseLabel = t(`expenses.filter_${key}`);
  if (key === "future" && Number(vm.future_count) > 0) {
    return `${baseLabel} (${vm.future_count})`;
  }
  if (key === "unpaid_provider" && Number(vm.unpaid_provider_count) > 0) {
    return `${baseLabel} (${vm.unpaid_provider_count})`;
  }
  return baseLabel;
}

function buildStatusBadges(item) {
  const badges = [];
  if (item.is_future) {
    badges.push(createEl("span", { className: "badge badge-info", text: t("expenses.status_future") }));
  }
  if (item.is_provider_paid) {
    badges.push(
      createEl("span", { className: "badge badge-success", text: t("expenses.status_provider_paid") }),
    );
  } else {
    badges.push(
      createEl("span", { className: "badge badge-warning", text: t("expenses.status_provider_unpaid") }),
    );
  }
  return createEl("div", { className: "cluster" }, badges);
}

function buildExpensesTable(
  items,
  lang,
  { onEdit, onSplit, onUploadReceipt, onDelete },
) {
  const rows = items.map((item) => {
    const currency = item.base_currency || "EUR";
    const metaParts = [];
    if (item.apartment_name) {
      metaParts.push(item.apartment_name);
    }
    if (item.allocation_profile_name) {
      metaParts.push(item.allocation_profile_name);
    }

    const titleCellChildren = [createEl("strong", { text: item.title })];
    if (metaParts.length > 0) {
      titleCellChildren.push(
        createEl("div", { className: "text-xs text-muted", text: metaParts.join(" · ") }),
      );
    }

    const categoryKey = `ingestion.category_${item.category}`;
    const categoryLabel = t(categoryKey) === categoryKey ? item.category : t(categoryKey);

    const dateLabel = item.is_future
      ? t("expenses.status_future")
      : formatLocalizedDate(item.bill_date, lang);

    const payerKey = `ingestion.payer_${item.payer_responsibility}`;
    const payerLabel = t(payerKey) === payerKey ? item.payer_responsibility : t(payerKey);

    const actionBtns = [];
    if (item.has_receipt && item.receipt_download_url) {
      actionBtns.push(
        createEl("a", {
          className: "btn btn-secondary btn-sm",
          href: item.receipt_download_url,
          target: "_blank",
          rel: "noopener",
          text: t("expenses.action_view_receipt"),
        }),
      );
    }
    if (item.can_write) {
      actionBtns.push(
        createEl("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          text: t("expenses.action_edit"),
          onClick: () => onEdit(item),
        }),
        createEl("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          text: t("expenses.action_split"),
          onClick: () => onSplit(item),
        }),
        createEl("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          text: t("expenses.action_upload_receipt"),
          onClick: () => onUploadReceipt(item),
        }),
        createEl("button", {
          type: "button",
          className: "btn btn-danger btn-sm",
          text: t("expenses.action_delete"),
          onClick: () => onDelete(item),
        }),
      );
    }

    return createEl("tr", { "data-expense-uuid": item.public_uuid }, [
      createEl("td", { "data-label": t("expenses.col_title") }, titleCellChildren),
      createEl("td", { "data-label": t("expenses.col_category"), text: categoryLabel }),
      createEl("td", { "data-label": t("expenses.col_amount") }, [
        createEl("strong", { className: "num", text: formatCurrency(item.amount_base, currency, lang) }),
      ]),
      createEl("td", { "data-label": t("expenses.col_date"), text: dateLabel }),
      createEl("td", { "data-label": t("expenses.col_payer"), text: payerLabel }),
      createEl("td", { "data-label": t("expenses.col_status") }, [buildStatusBadges(item)]),
      createEl("td", { "data-label": t("expenses.col_actions") }, [
        actionBtns.length > 0
          ? createEl("div", { className: "cluster" }, actionBtns)
          : createEl("span", { className: "text-xs text-muted", text: "—" }),
      ]),
    ]);
  });

  return createEl("div", { className: "data-table-wrap" }, [
    createEl("table", { className: "data-table", "data-guide-id": "expenses-table" }, [
      createEl("thead", {}, [
        createEl("tr", {}, [
          createEl("th", { text: t("expenses.col_title") }),
          createEl("th", { text: t("expenses.col_category") }),
          createEl("th", { text: t("expenses.col_amount") }),
          createEl("th", { text: t("expenses.col_date") }),
          createEl("th", { text: t("expenses.col_payer") }),
          createEl("th", { text: t("expenses.col_status") }),
          createEl("th", { text: t("expenses.col_actions") }),
        ]),
      ]),
      createEl("tbody", {}, rows),
    ]),
  ]);
}

/**
 * Mount the Expenses & Receipts view inside `root`.
 *
 * @param {{ root: HTMLElement, store: any }} ctx
 * @returns {Promise<() => void>}
 */
export async function mount({ root, store }) {
  const mainArea = createEl("div", { className: "stack" });
  const dialogHost = createEl("div", {});
  const receiptInput = createEl("input", {
    type: "file",
    accept: "application/pdf,image/jpeg,image/png,image/webp",
    hidden: true,
  });
  setChildren(root, [mainArea, dialogHost, receiptInput]);

    let unmounted = false;
  let activeFilter = "all";
  let activeScope = "period";
  let dateFrom = "";
  let dateTo = "";
  let lastVm = null;
  let pendingUploadUuid = null;

  receiptInput.addEventListener("change", async () => {
    const file = receiptInput.files?.[0];
    const targetUuid = pendingUploadUuid;
    receiptInput.value = "";
    pendingUploadUuid = null;
    if (!file || !targetUuid) {
      return;
    }
    const formData = new FormData();
    formData.append("file", file);
    try {
      await uploadExpenseReceipt(targetUuid, formData);
      showToast(t("expenses.receipt_uploaded_toast"), { variant: "success" });
      await loadAndRender();
    } catch (err) {
      showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
        variant: "danger",
      });
    }
  });

  function renderView() {
    if (unmounted || !lastVm) {
      return;
    }
    const vm = lastVm;
    const lang = getLanguage();
    const state = store.getState();

    const headerActions = [
      createEl("button", {
        type: "button",
        className: Number(vm.pending_ocr_jobs_count) > 0 ? "btn btn-warning" : "btn btn-secondary",
        "data-guide-id": "expenses-ocr-cta",
        text: t("expenses.ocr_queue_cta", { count: vm.pending_ocr_jobs_count || 0 }),
        onClick: () => {
          globalThis.window.location.hash = "#ingestion";
        },
      }),
    ];

    if (vm.can_write) {
      headerActions.push(
        createEl("button", {
          type: "button",
          className: "btn btn-primary",
          "data-guide-id": "expenses-add-btn",
          text: t("expenses.add_btn"),
          onClick: () =>
            openExpenseFormDialog({
              dialogHost,
              buildingUuid: vm.building_uuid,
              year: state.year,
              month: state.month,
              allocationProfiles: vm.allocation_profiles || [],
              apartments: vm.apartments || [],
              canWriteBuilding: vm.can_write_building,
              canWriteOwnership: vm.can_write_ownership,
              onSaved: () => loadAndRender(),
            }),
        }),
      );
    }

    const header = createEl("section", { className: "section-header" }, [
      createEl("div", { className: "stack" }, [
        createEl("h1", { className: "section-title", text: t("expenses.title") }),
        createEl("p", { className: "section-subtitle", text: t("expenses.subtitle") }),
      ]),
      createEl("div", { className: "cluster" }, headerActions),
    ]);

    const filterBtns = FILTER_KEYS.map((key) =>
      createEl("button", {
        type: "button",
        className: activeFilter === key ? "btn btn-primary btn-sm" : "btn btn-secondary btn-sm",
        text: buildFilterCountLabel(vm, key),
        onClick: () => {
          activeFilter = key;
          renderView();
        },
      }),
    );

    const scopeControls = ["period", "range", "all"].map((sc) =>
      createEl("button", {
        type: "button",
        className: activeScope === sc ? "btn btn-primary btn-sm" : "btn btn-ghost btn-sm",
        text: t(`period_filter.${sc}`),
        onClick: () => {
          if (activeScope !== sc) {
            activeScope = sc;
            loadAndRender();
          }
        },
      }),
    );

    if (activeScope === "range") {
      scopeControls.push(
        createEl("input", {
          type: "date",
          className: "input-sm",
          "aria-label": t("period_filter.from"),
          title: t("period_filter.from"),
          value: dateFrom,
          onChange: (ev) => {
            dateFrom = ev.target.value || "";
            loadAndRender();
          },
        }),
        createEl("input", {
          type: "date",
          className: "input-sm",
          "aria-label": t("period_filter.to"),
          title: t("period_filter.to"),
          value: dateTo,
          onChange: (ev) => {
            dateTo = ev.target.value || "";
            loadAndRender();
          },
        }),
      );
    }

    const toolbar = createEl(
      "section",
      { className: "card cluster-between", "data-guide-id": "expenses-filters" },
      [
        createEl("div", { className: "cluster" }, filterBtns),
        createEl("div", { className: "cluster" }, scopeControls),
      ],
    );

    const filtered = filterItems(vm.items, activeFilter);
    const content =
      filtered.length > 0
        ? buildExpensesTable(filtered, lang, {
            onEdit: (item) =>
              openExpenseFormDialog({
                dialogHost,
                buildingUuid: vm.building_uuid,
                year: item.billing_year,
                month: item.billing_month,
                item,
                allocationProfiles: vm.allocation_profiles || [],
                apartments: vm.apartments || [],
                canWriteBuilding: vm.can_write_building,
                canWriteOwnership: vm.can_write_ownership,
                onSaved: () => loadAndRender(),
              }),
            onSplit: (item) =>
              openExpenseSplitDialog({
                dialogHost,
                item,
                allocationProfiles: vm.allocation_profiles || [],
                apartments: vm.apartments || [],
                onSaved: () => loadAndRender(),
              }),
            onUploadReceipt: (item) => {
              pendingUploadUuid = item.public_uuid;
              receiptInput.click();
            },
            onDelete: async (item) => {
              try {
                await deleteExpense(item.public_uuid);
                showToast(t("expenses.deleted_toast"), { variant: "success" });
                await loadAndRender();
              } catch (err) {
                showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
                  variant: "danger",
                });
              }
            },
          })
        : createEl("div", { className: "card empty-state" }, [
            createEl("p", { className: "text-muted", text: t("expenses.empty_state") }),
          ]);

    setChildren(mainArea, [header, toolbar, content]);
  }

  async function loadAndRender() {
    if (unmounted) {
      return;
    }
    const state = store.getState();
    if (!state.buildingUuid) {
      return;
    }
    renderSkeleton(mainArea, 4, "card");
    try {
      const vm = await fetchExpenses({
        buildingUuid: state.buildingUuid,
        year: state.year,
        month: activeScope === "period" ? state.month : null,
        scope: activeScope,
        dateFrom: activeScope === "range" && dateFrom ? dateFrom : null,
        dateTo: activeScope === "range" && dateTo ? dateTo : null,
      });
      if (unmounted) {
        return;
      }
      lastVm = vm;
      renderView();
    } catch (err) {
      if (unmounted) {
        return;
      }
      setChildren(mainArea, [
        createEl("div", { className: "alert alert-danger" }, [
          createEl("span", {
            text: err instanceof ApiError ? err.userMessage : t("errors.unknown_error"),
          }),
        ]),
      ]);
    }
  }

  const unsubPeriod = store.on("periodChanged", () => loadAndRender());
  const unsubBuilding = store.on("buildingChanged", () => loadAndRender());
  const unsubLang = onLanguageChange(() => renderView());

  await loadAndRender();

  const openCreateFromFab = () => {
    if (unmounted || !lastVm?.can_write) {
      return;
    }
    const state = store.getState();
    openExpenseFormDialog({
      dialogHost,
      buildingUuid: lastVm.building_uuid,
      year: state.year,
      month: state.month,
      allocationProfiles: lastVm.allocation_profiles || [],
      apartments: lastVm.apartments || [],
      canWriteBuilding: lastVm.can_write_building,
      onSaved: () => loadAndRender(),
    });
  };
  const onExpenseCreateRequested = () => openCreateFromFab();
  globalThis.window?.addEventListener("expenseCreateRequested", onExpenseCreateRequested);
  try {
    if (globalThis.sessionStorage?.getItem(PENDING_EXPENSE_CREATE_KEY) === "1") {
      globalThis.sessionStorage.removeItem(PENDING_EXPENSE_CREATE_KEY);
      openCreateFromFab();
    }
  } catch {
    // Ignore sessionStorage restrictions.
  }

  return () => {
    unmounted = true;
    unsubPeriod();
    unsubBuilding();
    unsubLang();
    globalThis.window?.removeEventListener("expenseCreateRequested", onExpenseCreateRequested);
  };
}
