/**
 * Koinohrista v2 — Common Charges Renderers & Manual Adjustment Dialog (Vanilla ES6+).
 * Pure DOM builders: Table-to-Card (<768px), adjustment delta banner,
 * native `<dialog>` manual +/- adjustment (`inputmode="decimal"`, `parseDecimalInput`),
 * and zero `data-guide-id` inside `<dialog>`.
 */

import { ApiError, manualCommonChargesAdjustment, withButtonLock } from "../core/api.js";
import { t } from "../core/i18n.js";
import {
  canWebShare,
  closeDialog,
  createEl,
  openDialog,
  setChildren,
  setupDialog,
  showToast,
} from "../core/ui_primitives.js";
import { formatCurrency, parseDecimalInput } from "../utils.js";

export const STATUS_FILTER_KEYS = ["all", "unpaid", "paid"];

export function filterApartmentsByStatus(apartments, activeFilter) {
  const rows = Array.isArray(apartments) ? apartments : [];
  if (activeFilter === "unpaid") {
    return rows.filter((row) => row.settlement_status !== "paid" || Number(row.balance ?? 0) > 0);
  }
  if (activeFilter === "paid") {
    return rows.filter((row) => row.settlement_status === "paid" && Number(row.balance ?? 0) <= 0);
  }
  return rows;
}

export function filterAssessmentsByStatus(assessments, activeFilter) {
  const rows = Array.isArray(assessments) ? assessments : [];
  if (activeFilter === "unpaid") {
    return rows.filter((item) => item.status !== "paid" || Number(item.balance ?? 0) > 0);
  }
  if (activeFilter === "paid") {
    return rows.filter((item) => item.status === "paid" && Number(item.balance ?? 0) <= 0);
  }
  return rows;
}

function statementStatusBadgeClass(status) {
  switch (status) {
    case "paid":
      return "status-badge is-paid";
    case "issued":
      return "status-badge is-issued";
    case "partially_paid":
      return "status-badge is-partial";
    case "draft":
    case "preview":
      return "status-badge is-draft";
    default:
      return "status-badge";
  }
}

function statementStatusLabel(status) {
  switch (status) {
    case "paid":
      return t("common_charges.status_paid");
    case "issued":
      return t("common_charges.status_issued");
    case "partially_paid":
      return t("common_charges.status_partial");
    case "unpaid":
      return t("common_charges.status_unpaid");
    default:
      return t("common_charges.status_draft");
  }
}

function settlementBadgeClass(status) {
  if (status === "paid") {
    return "status-badge is-paid";
  }
  if (status === "partially_paid") {
    return "status-badge is-partial";
  }
  return "status-badge is-overdue";
}

function settlementStatusLabel(status) {
  if (status === "paid") {
    return t("common_charges.status_paid");
  }
  if (status === "partially_paid") {
    return t("common_charges.status_partial");
  }
  return t("common_charges.status_unpaid");
}

export function buildSummaryCards(vm, lang) {
  const currency = vm.base_currency || "EUR";
  const kpis = [
    {
      label: t("common_charges.col_total"),
      value: formatCurrency(vm.total_amount ?? 0, currency, lang),
      badge: createEl("span", {
        className: statementStatusBadgeClass(vm.statement_status),
        "aria-label": t("finance_v2.aria_status_badge", { status: statementStatusLabel(vm.statement_status) }),
        text: statementStatusLabel(vm.statement_status),
      }),
    },
    {
      label: t("common_charges.col_tenant_share"),
      value: formatCurrency(vm.total_tenant_charge ?? 0, currency, lang),
    },
    {
      label: t("common_charges.col_owner_share"),
      value: formatCurrency(vm.total_owner_charge ?? 0, currency, lang),
    },
    {
      label: t("reports.kpi_balance"),
      value: formatCurrency(vm.total_balance ?? 0, currency, lang),
    },
  ];

  return createEl(
    "div",
    { className: "bento-grid" },
    kpis.map((kpi) =>
      createEl("article", { className: "card kpi-card" }, [
        createEl("div", { className: "cluster-between" }, [
          createEl("span", { className: "text-sm text-muted", text: kpi.label }),
          kpi.badge || null,
        ]),
        createEl("div", { className: "kpi-value", text: kpi.value }),
      ]),
    ),
  );
}

export function buildAdjustmentBanner(vm, { onRecalculateAdjustment, busy = false }) {
  if (!vm.has_adjustment_deltas || !vm.can_write) {
    return null;
  }
  const count = Array.isArray(vm.adjustment_preview) ? vm.adjustment_preview.length : 0;
  return createEl("div", { className: "adjustment-banner", role: "region" }, [
    createEl("div", { className: "stack-xs" }, [
      createEl("strong", {
        text: t("common_charges.adjustment_banner_title", { count }),
      }),
      createEl("p", {
        className: "text-sm text-muted",
        text: t("common_charges.adjustment_banner_desc"),
      }),
    ]),
    createEl("button", {
      type: "button",
      className: "btn btn-warning",
      disabled: busy,
      "data-guide-id": "common-charges-recalculate-adjustment-btn",
      text: t("common_charges.recalculate_adjustment_btn"),
      onClick: (ev) => onRecalculateAdjustment(ev.currentTarget),
    }),
  ]);
}

export function buildApartmentsTable(vm, lang, { onShareNotice, apartments = null }) {
  const currency = vm.base_currency || "EUR";
  const rows = (apartments ?? vm.apartments ?? []).map((row) => {
    const heatingSum = Number(row.heating_tenant_charge || 0) + Number(row.heating_owner_charge || 0);
    const aptMeta = [row.occupancy_code];
    if (row.is_closed_owner_30pct) {
      aptMeta.push("30%/70%");
    }

    const actionChildren = [];
    if (row.notice_pdf_url) {
      actionChildren.push(
        createEl("a", {
          className: "btn btn-secondary btn-sm",
          href: row.notice_pdf_url,
          target: "_blank",
          rel: "noopener",
          text: t("common_charges.notice_pdf_btn"),
        }),
      );
      if (canWebShare()) {
        actionChildren.push(
          createEl("button", {
            type: "button",
            className: "btn btn-ghost btn-sm",
            text: t("common_charges.share_btn"),
            onClick: () => onShareNotice(row),
          }),
        );
      }
    }

    const statusLabel = settlementStatusLabel(row.settlement_status);
    return createEl("tr", { "data-apartment-uuid": row.apartment_uuid, "data-settlement-status": row.settlement_status }, [
      createEl("td", { "data-label": t("common_charges.col_apartment") }, [
        createEl("strong", { text: row.display_name || row.apartment_name }),
        createEl("span", { className: "badge", text: aptMeta.join(" · ") }),
      ]),
      createEl("td", {
        "data-label": t("common_charges.col_owner_share"),
        className: "numeric",
        text: formatCurrency(row.total_owner_charge ?? 0, currency, lang),
      }),
      createEl("td", {
        "data-label": t("common_charges.col_tenant_share"),
        className: "numeric",
        text: formatCurrency(row.total_tenant_charge ?? 0, currency, lang),
      }),
      createEl("td", {
        "data-label": t("common_charges.col_heating"),
        className: "numeric",
        text: formatCurrency(heatingSum, currency, lang),
      }),
      createEl("td", {
        "data-label": t("common_charges.col_reserve"),
        className: "numeric",
        text: formatCurrency(row.reserve_fund_charge ?? 0, currency, lang),
      }),
      createEl("td", {
        "data-label": t("common_charges.col_previous_balance"),
        className: "numeric",
        text: formatCurrency(row.previous_balance ?? 0, currency, lang),
      }),
      createEl("td", {
        "data-label": t("common_charges.col_total"),
        className: "numeric",
      }, [
        createEl("strong", { text: formatCurrency(row.total_charge ?? 0, currency, lang) }),
        createEl("div", {
          className: "text-xs text-muted",
          text: `${t("reports.kpi_balance")}: ${formatCurrency(row.balance ?? 0, currency, lang)}`,
        }),
      ]),
      createEl("td", { "data-label": t("common_charges.col_status") }, [
        createEl("span", {
          className: settlementBadgeClass(row.settlement_status),
          "aria-label": t("finance_v2.aria_status_badge", { status: statusLabel }),
          text: statusLabel,
        }),
      ]),
      createEl("td", { "data-label": t("common_charges.col_actions") }, [
        createEl("div", { className: "cluster" }, actionChildren),
      ]),
    ]);
  });

  const headers = [
    t("common_charges.col_apartment"),
    t("common_charges.col_owner_share"),
    t("common_charges.col_tenant_share"),
    t("common_charges.col_heating"),
    t("common_charges.col_reserve"),
    t("common_charges.col_previous_balance"),
    t("common_charges.col_total"),
    t("common_charges.col_status"),
    t("common_charges.col_actions"),
  ];

  return createEl("div", { className: "card table-wrap" }, [
    createEl("table", { className: "table table-responsive-cards", "data-guide-id": "common-charges-apartments-table" }, [
      createEl(
        "thead",
        {},
        [createEl("tr", {}, headers.map((label) => createEl("th", { text: label })))],
      ),
      createEl("tbody", {}, rows),
    ]),
  ]);
}

export function buildAssessmentsTable(vm, assessments, lang, { onShareNotice }) {
  const currency = vm.base_currency || "EUR";
  const rows = (assessments || []).map((item) => {
    const respLabel = item.payer_responsibility === "owner"
      ? t("unit_card.responsibility_owner")
      : t("unit_card.responsibility_tenant");
    const statusLabel = settlementStatusLabel(item.status);
    const actionChildren = [];
    if (item.notice_pdf_url) {
      actionChildren.push(
        createEl("a", {
          className: "btn btn-secondary btn-sm",
          href: item.notice_pdf_url,
          target: "_blank",
          rel: "noopener",
          text: t("common_charges.notice_pdf_btn"),
        }),
      );
      if (canWebShare()) {
        actionChildren.push(
          createEl("button", {
            type: "button",
            className: "btn btn-ghost btn-sm",
            text: t("common_charges.share_btn"),
            onClick: () => onShareNotice(item),
          }),
        );
      }
    }
    return createEl("tr", {
      "data-assessment-uuid": item.assessment_uuid || "",
      "data-apartment-uuid": item.apartment_uuid,
      "data-settlement-status": item.status,
    }, [
      createEl("td", { "data-label": t("common_charges.col_apartment"), text: item.apartment_name }),
      createEl("td", { "data-label": t("common_charges.col_payer") }, [
        createEl("strong", { text: item.payer_name || respLabel }),
        createEl("div", { className: "text-xs text-muted", text: respLabel }),
      ]),
      createEl("td", { "data-label": t("common_charges.col_previous_balance"), className: "numeric", text: formatCurrency(item.previous_balance ?? 0, currency, lang) }),
      createEl("td", { "data-label": t("common_charges.col_total"), className: "numeric", text: formatCurrency(item.amount_due ?? 0, currency, lang) }),
      createEl("td", { "data-label": t("reports.kpi_balance"), className: "numeric" }, [
        createEl("strong", { text: formatCurrency(item.balance ?? 0, currency, lang) }),
      ]),
      createEl("td", { "data-label": t("common_charges.col_status") }, [
        createEl("span", {
          className: settlementBadgeClass(item.status),
          "aria-label": t("finance_v2.aria_status_badge", { status: statusLabel }),
          text: statusLabel,
        }),
      ]),
      createEl("td", { "data-label": t("common_charges.col_actions") }, [createEl("div", { className: "cluster" }, actionChildren)]),
    ]);
  });

  const headers = [
    t("common_charges.col_apartment"),
    t("common_charges.col_payer"),
    t("common_charges.col_previous_balance"),
    t("common_charges.col_total"),
    t("reports.kpi_balance"),
    t("common_charges.col_status"),
    t("common_charges.col_actions"),
  ];

  return createEl("div", { className: "card table-wrap" }, [
    createEl("table", { className: "table table-responsive-cards", "data-guide-id": "common-charges-assessments-table" }, [
      createEl("thead", {}, [createEl("tr", {}, headers.map((label) => createEl("th", { text: label })))]),
      createEl("tbody", {}, rows),
    ]),
  ]);
}

function buildSelect(options, selectedValue) {
  const select = createEl("select", { className: "input" });
  for (const opt of options) {
    const optionEl = createEl("option", { value: opt.value, text: opt.label });
    if (String(opt.value) === String(selectedValue ?? "")) {
      optionEl.selected = true;
    }
    select.appendChild(optionEl);
  }
  return select;
}

function fieldGroup(labelText, control) {
  return createEl("label", { className: "field" }, [
    createEl("span", { className: "field-label", text: labelText }),
    control,
  ]);
}

export function openManualAdjustmentDialog({ dialogHost, vm, onSaved }) {
  const apartments = vm.apartments || [];
  if (apartments.length === 0) {
    showToast(t("common_charges.empty_state"), { variant: "warning" });
    return;
  }

  const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const aptSelect = buildSelect(
    apartments.map((apt) => ({
      value: apt.apartment_uuid,
      label: apt.display_name || apt.apartment_name,
    })),
    apartments[0]?.apartment_uuid,
  );
  const payerSelect = buildSelect(
    [
      { value: "tenant", label: t("unit_card.responsibility_tenant") },
      { value: "owner", label: t("unit_card.responsibility_owner") },
    ],
    "tenant",
  );
  const amountInput = createEl("input", {
    type: "text",
    inputmode: "decimal",
    className: "input",
    required: true,
    autocomplete: "off",
    placeholder: "0,00",
  });
  const reasonInput = createEl("input", {
    type: "text",
    className: "input",
    required: true,
    maxlength: "500",
  });
  const submitBtn = createEl("button", {
    type: "submit",
    className: "btn btn-primary",
    text: t("actions.save"),
  });

  const form = createEl(
    "form",
    { className: "stack" },
    [
      errorEl,
      fieldGroup(t("common_charges.field_apartment"), aptSelect),
      fieldGroup(t("common_charges.field_payer_responsibility"), payerSelect),
      fieldGroup(t("common_charges.field_amount"), amountInput),
      fieldGroup(t("common_charges.field_reason"), reasonInput),
      createEl("div", { className: "dialog-footer" }, [
        createEl("button", {
          type: "button",
          className: "btn btn-secondary",
          "data-dialog-close": true,
          text: t("actions.cancel"),
        }),
        submitBtn,
      ]),
    ],
  );

  const dialog = createEl("dialog", { className: "dialog" }, [
    createEl("div", { className: "dialog-header" }, [
      createEl("h2", { className: "dialog-title", text: t("common_charges.manual_modal_title") }),
      createEl("button", {
        type: "button",
        className: "btn btn-ghost",
        "data-dialog-close": true,
        "aria-label": t("actions.close"),
        text: "×",
      }),
    ]),
    form,
  ]);

  setChildren(dialogHost, [dialog]);
  setupDialog(dialog);

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    errorEl.hidden = true;
    const parsedAmount = parseDecimalInput(amountInput.value);
    const reason = reasonInput.value.trim();
    if (parsedAmount === null || !Number.isFinite(parsedAmount) || Math.abs(parsedAmount) < 0.01 || !reason) {
      errorEl.textContent = t("errors.validation_error");
      errorEl.hidden = false;
      return;
    }

    await withButtonLock(submitBtn, async () => {
      try {
        await manualCommonChargesAdjustment({
          building_uuid: vm.building_uuid,
          apartment_uuid: aptSelect.value,
          year: vm.billing_year,
          month: vm.billing_month,
          payer_responsibility: payerSelect.value,
          amount: parsedAmount.toFixed(2),
          reason,
        });
        closeDialog(dialog);
        showToast(t("common_charges.manual_adjustment_toast"), { variant: "success" });
        await onSaved();
      } catch (err) {
        errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errorEl.hidden = false;
      }
    });
  });

  openDialog(dialog);
}
