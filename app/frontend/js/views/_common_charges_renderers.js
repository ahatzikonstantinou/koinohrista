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
    "dl",
    { className: "summary-metrics" },
    kpis.map((kpi) =>
      createEl("div", { className: "summary-metric" }, [
        createEl("dt", { className: "cluster-between text-sm text-muted" }, [
          createEl("span", { text: kpi.label }),
          kpi.badge || null,
        ]),
        createEl("dd", { className: "num", text: kpi.value }),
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

export function buildApartmentsTable(vm, lang, { apartments = null, onShareNotice }) {
  const currency = vm.base_currency || "EUR";
  const byApartment = new Map();
  for (const assessment of vm.assessments ?? []) {
    const group = byApartment.get(assessment.apartment_uuid) ?? [];
    group.push(assessment);
    byApartment.set(assessment.apartment_uuid, group);
  }
  const hasNotices = vm.assessments?.some((item) => item.notice_pdf_url);
  const headers = [
    [t("common_charges.col_apartment"), t("common_charges.col_payer")].join(" / "),
    t("common_charges.charge"),
    t("common_charges.balance"),
    t("common_charges.col_status"),
    ...(hasNotices ? [t("common_charges.col_actions")] : []),
  ];
  const money = (amount) => formatCurrency(amount, currency, lang);
  const rows = (apartments ?? vm.apartments ?? []).flatMap((row) => {
    const assessments = byApartment.get(row.apartment_uuid) ?? [];
    const unit = row.apartment_name || row.display_name;
    const occupancy = t(row.occupancy_code === "Κ" ? "common_charges.occupancy_closed" : "common_charges.occupancy_open");
    const apartmentInfo = [
      createEl("div", { className: "cluster" }, [
        createEl("strong", { text: unit }),
        createEl("span", { className: "badge", text: occupancy }),
      ]),
      assessments.length > 1 ? createEl("strong", { text: t("common_charges.apartment_total") }) : null,
      Number(row.previous_balance) ? createEl("span", {
        className: "text-sm text-secondary",
        text: t("common_charges.previous_balance_amount_label", {
          name: t("common_charges.col_previous_balance"), amount: money(row.previous_balance),
        }),
      }) : null,
    ];
    function buildRow(assessment, parent) {
      const status = assessment?.status ?? row.settlement_status;
      const statusLabel = settlementStatusLabel(status);
      const identity = parent ? [...apartmentInfo] : [createEl("strong", { text: unit })];
      if (assessment) {
        const role = t(assessment.payer_responsibility === "owner"
          ? "unit_card.responsibility_owner" : "unit_card.responsibility_tenant");
        identity.splice(1, 0, createEl("span", { text: [assessment.payer_name, role].filter(Boolean).join(" · ") }));
      }
      return createEl("tr", {
        "data-apartment-uuid": parent ? row.apartment_uuid : null,
        "data-assessment-uuid": assessment?.assessment_uuid,
        "data-settlement-status": status,
      }, [
        createEl("td", { "data-label": headers[0] }, [createEl("div", { className: "stack-xs" }, identity)]),
        createEl("td", { "data-label": headers[1], className: "numeric" }, [
          createEl(parent ? "strong" : "span", { text: money(assessment?.amount_due ?? row.total_charge) }),
        ]),
        createEl("td", {
          "data-label": headers[2], className: "numeric", text: money(assessment?.balance ?? row.balance),
        }),
        createEl("td", { "data-label": headers[3] }, [
          createEl("span", {
            className: settlementBadgeClass(status),
            "aria-label": t("finance_v2.aria_status_badge", { status: statusLabel }),
            text: statusLabel,
          }),
        ]),
        hasNotices ? createEl("td", { "data-label": headers[4] }, [
          assessment?.notice_pdf_url ? buildNoticeActions(assessment, lang, onShareNotice) : null,
        ]) : null,
      ]);
    }
    return assessments.length > 1
      ? [buildRow(null, true), ...assessments.map((assessment) => buildRow(assessment, false))]
      : [buildRow(assessments[0], true)];
  });

  return createEl("div", { className: "card table-wrap" }, [
    createEl("table", { className: "table table-responsive-cards", tabindex: "-1", "data-guide-id": "common-charges-apartments-table" }, [
      createEl(
        "thead",
        {},
        [createEl("tr", {}, headers.map((label) => createEl("th", { text: label })))],
      ),
      createEl("tbody", {}, rows),
    ]),
  ]);
}

function buildNoticeActions(item, lang, onShareNotice) {
  return createEl("div", { className: "cluster" }, [
    createEl("a", {
      className: "btn btn-secondary btn-sm",
      href: `${item.notice_pdf_url}&lang=${encodeURIComponent(lang)}`,
      target: "_blank",
      rel: "noopener",
      text: t("common_charges.notice_pdf_btn"),
    }),
    canWebShare() && onShareNotice ? createEl("button", {
      type: "button", className: "btn btn-ghost btn-sm",
      text: t("common_charges.share_notice_btn"),
      onClick: (event) => onShareNotice(item, event.currentTarget),
    }) : null,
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
