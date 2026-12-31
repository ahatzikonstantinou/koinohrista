import { ApiError, generateIdempotencyKey, recordQuickPayment, withButtonLock } from "../core/api.js";
import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { createEl, setChildren, showToast } from "../core/ui_primitives.js";
import { createTableWithViewToggle } from "../core/view_mode_toggle.js";
import { formatCurrency, parseDecimalInput } from "../utils.js";

export const UNCOLLECTED_KINDS = [
  { key: "all", labelKey: "finance_v2.uncollected_filter_all" },
  { key: "common_charges", labelKey: "finance_v2.filter_common_charges" },
  { key: "standalone", labelKey: "finance_v2.filter_standalone" },
  { key: "advances", labelKey: "finance_v2.filter_advances" },
];

const PAYMENT_METHODS = ["bank_transfer", "cash", "card", "standing_order", "check", "sepa", "other"];

function formatPeriodCode(year, month) {
  if (!year || !month) return "";
  return `${String(month).padStart(2, "0")}/${year}`;
}

function roleLabel(responsibility) {
  return responsibility === "owner" ? t("payments.payer_type_owner") : t("payments.payer_type_tenant");
}

function methodLabel(method) {
  const key = `quick_payment.method_${method}`;
  return t(key) === key ? method : t(key);
}

function normalizeUncollectedRows(vm) {
  const rows = [];
  for (const rec of vm.open_receivables || []) {
    const kind = rec.collection_mode === "standalone" ? "standalone" : "common_charges";
    rows.push({
      kind,
      targetType: rec.target_type,
      targetUuid: rec.target_uuid,
      advanceRequestUuid: null,
      title: kind === "standalone"
        ? (rec.title || t("finance_v2.filter_standalone"))
        : t("finance_v2.filter_common_charges"),
      apartmentUuid: rec.apartment_uuid,
      apartmentName: rec.apartment_name,
      payerResponsibility: rec.payer_responsibility,
      leasePayerUuid: rec.lease_payer_uuid || null,
      unitOwnerUuid: rec.unit_owner_uuid || null,
      payerName: rec.payer_name || roleLabel(rec.payer_responsibility),
      billingYear: rec.billing_year || null,
      billingMonth: rec.billing_month || null,
      dueDate: rec.due_date || null,
      currency: rec.currency || vm.base_currency || "EUR",
      totalAmount: rec.amount_due,
      paidAmount: rec.amount_paid,
      openAmount: rec.balance_due,
      canCollect: Boolean(rec.can_record_payment),
    });
  }
  for (const adv of vm.earmarked_advances || []) {
    if (adv.status !== "issued" || Number(adv.remaining_requested || 0) <= 0) continue;
    rows.push({
      kind: "advances",
      targetType: "advance_commitment",
      targetUuid: adv.advance_commitment_uuid,
      advanceRequestUuid: adv.advance_request_uuid,
      title: adv.title || t("finance_v2.filter_advances"),
      apartmentUuid: adv.apartment_uuid,
      apartmentName: adv.apartment_name,
      payerResponsibility: adv.payer_responsibility,
      leasePayerUuid: adv.lease_payer_uuid || null,
      unitOwnerUuid: adv.unit_owner_uuid || null,
      payerName: adv.payer_name || roleLabel(adv.payer_responsibility),
      billingYear: null,
      billingMonth: null,
      dueDate: null,
      currency: adv.currency || vm.base_currency || "EUR",
      totalAmount: adv.requested_amount,
      paidAmount: adv.collected_amount,
      openAmount: adv.remaining_requested,
      canCollect: Boolean(adv.can_collect),
    });
  }
  return rows;
}

function collectionTarget(row, period) {
  return {
    apartment_uuid: row.apartmentUuid,
    target_type: row.targetType,
    target_uuid: row.targetUuid,
    advance_request_uuid: row.advanceRequestUuid,
    year: row.billingYear || period.year || null,
    month: row.billingMonth || period.month || null,
    payer_type: row.payerResponsibility === "owner" ? "owner" : "tenant",
    lease_payer_uuid: row.leasePayerUuid,
    unit_owner_uuid: row.unitOwnerUuid,
  };
}

async function collectInFull({ button, row, period, pendingCollections, onCommitted, onFilterChange }) {
  const target = collectionTarget(row, period);
  const payload = { ...target, amount: row.openAmount, payment_method: "other" };
  const id = row.targetUuid;
  const previous = pendingCollections.get(id);
  if (previous?.inFlight) return;
  if (!globalThis.confirm(t("payments.settle_full_confirm", {
    payer: row.payerName, apartment: row.apartmentName,
    amount: formatCurrency(row.openAmount, row.currency, getLanguage()),
  }))) return;
  const attempt = previous?.payload.amount === payload.amount
    ? previous
    : { payload, key: generateIdempotencyKey() };
  await withButtonLock(button, async () => {
    attempt.inFlight = true;
    pendingCollections.set(id, attempt);
    const partialButton = button.nextElementSibling;
    if (partialButton) partialButton.disabled = true;
    try {
      await recordQuickPayment(attempt.payload, { idempotencyKey: attempt.key });
      pendingCollections.delete(id);
      showToast(t("payments.created_toast"), { variant: "success" });
      await onCommitted?.();
    } catch (err) {
      showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
      // A stale balance must be refreshed before a different amount is collected.
      if (err instanceof ApiError && [400, 404, 409, 422].includes(err.status)) {
        pendingCollections.delete(id);
        await onCommitted?.();
      }
    } finally {
      attempt.inFlight = false;
      if (partialButton) partialButton.disabled = false;
      if (!button.isConnected) onFilterChange({});
    }
  });
}

function buildPartyFilterOptions(vm, allRows) {
  const options = [
    { value: "", label: t("finance_v2.filter_party_all") },
    { value: "role:tenant", label: t("finance_v2.filter_role_tenants") },
    { value: "role:owner", label: t("finance_v2.filter_role_owners") },
  ];
  const seen = new Set();
  const addParty = (lpUuid, ownUuid, name, resp) => {
    const key = lpUuid ? `lp:${lpUuid}` : (ownUuid ? `uo:${ownUuid}` : "");
    if (!key || seen.has(key)) return;
    seen.add(key);
    options.push({ value: key, label: `${name} (${roleLabel(resp)})` });
  };
  for (const apt of vm.apartments || []) {
    for (const p of apt.payers || []) {
      addParty(p.lease_payer_uuid, p.unit_owner_uuid, p.payer_name, p.payer_type === "owner" ? "owner" : "tenant");
    }
  }
  for (const r of allRows) {
    addParty(r.leasePayerUuid, r.unitOwnerUuid, r.payerName, r.payerResponsibility);
  }
  return options;
}

function openQuickCollectDialog({ dialogHost, row, statePeriod, onCommitted }) {
  const lang = getLanguage();
  const now = new Date();
  const today = [now.getFullYear(), now.getMonth() + 1, now.getDate()]
    .map((part) => String(part).padStart(2, "0")).join("-");
  let lastAttempt;
  const dialog = createEl("dialog", {
    className: "modal",
    "aria-label": t("finance_v2.quick_collect_dialog_title"),
  });
  const close = () => {
    if (dialog.open) dialog.close();
    dialog.remove();
  };
  dialog.addEventListener("close", () => dialog.remove());
  dialog.addEventListener("cancel", () => dialog.remove());

  const errorBox = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const amountInput = createEl("input", {
    type: "text",
    inputmode: "decimal",
    className: "input",
    required: true,
    "data-currency": row.currency,
    autocomplete: "off",
    "data-field": "quick-collect-amount",
  });
  const dateInput = createEl("input", {
    type: "date",
    className: "input",
    required: true,
    "data-field": "quick-collect-date",
    value: today,
  });
  const methodSelect = createEl(
    "select",
    { className: "input", "data-field": "quick-collect-method" },
    PAYMENT_METHODS.map((m) => createEl("option", { value: m, text: methodLabel(m) })),
  );
  const refInput = createEl("input", {
    type: "text",
    className: "input",
    maxlength: "120",
    "data-field": "quick-collect-reference",
  });
  const notesInput = createEl("input", {
    type: "text",
    className: "input",
    maxlength: "500",
    "data-field": "quick-collect-notes",
  });
  const submitBtn = createEl("button", {
    type: "submit",
    className: "btn btn-primary",
    text: t("finance_v2.receipt_confirm_action"),
  });

  const form = createEl(
    "form",
    {
      className: "stack",
      "data-form": "uncollected-quick-collect",
      onSubmit: async (ev) => {
        ev.preventDefault();
        errorBox.hidden = true;
        const parsed = parseDecimalInput(amountInput.value);
        if (!parsed || Number(parsed) <= 0) {
          errorBox.hidden = false;
          errorBox.textContent = t("finance_v2.validation_positive_amount");
          return;
        }
        if (Number(parsed) > Number(row.openAmount)) {
          errorBox.hidden = false;
          errorBox.textContent = t("finance_v2.error_amount_exceeds_balance", {
            balance: formatCurrency(row.openAmount, row.currency, lang),
          });
          return;
        }
        await withButtonLock(submitBtn, async () => {
          try {
            const payload = {
              ...collectionTarget(row, statePeriod),
              amount: parsed,
              payment_date: dateInput.value || today,
              payment_method: methodSelect.value || "bank_transfer",
              reference_code: refInput.value.trim() || null,
              notes: notesInput.value.trim() || null,
            };
            const fingerprint = JSON.stringify(payload);
            if (lastAttempt?.fingerprint !== fingerprint) {
              lastAttempt = { fingerprint, key: generateIdempotencyKey() };
            }
            await recordQuickPayment(payload, { idempotencyKey: lastAttempt.key });
            showToast(t("payments.created_toast"), { variant: "success" });
            close();
            await onCommitted?.();
          } catch (err) {
            errorBox.hidden = false;
            errorBox.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
          }
        });
      },
    },
    [
      createEl("div", { className: "cluster-between" }, [
        createEl("h2", { className: "section-title", text: t("finance_v2.quick_collect_dialog_title") }),
        createEl("button", { type: "button", className: "btn btn-ghost btn-sm", "aria-label": t("actions.close"), text: "×", onClick: close }),
      ]),
      createEl("div", { className: "cluster" }, [
        createEl("span", { className: "badge badge-neutral", text: `${row.apartmentName} · ${row.payerName}` }),
        createEl("span", { className: "badge badge-warning", text: `${row.title} · ${formatCurrency(row.openAmount, row.currency, lang)}` }),
      ]),
      errorBox,
      createEl("div", { className: "grid-2" }, [
        createEl("label", { className: "stack" }, [
          createEl("span", { className: "text-sm", text: t("payments.field_amount") }),
          amountInput,
        ]),
        createEl("label", { className: "stack" }, [
          createEl("span", { className: "text-sm", text: t("payments.field_payment_date") }),
          dateInput,
        ]),
      ]),
      ...[
        ["payments.field_payment_method", methodSelect],
        ["payments.field_reference", refInput],
        ["payments.field_notes", notesInput],
      ].map(([label, input]) => createEl("label", { className: "stack" }, [
        createEl("span", { className: "text-sm", text: t(label) }), input,
      ])),
      createEl("div", { className: "cluster" }, [
        submitBtn,
        createEl("button", { type: "button", className: "btn btn-secondary", text: t("actions.cancel"), onClick: close }),
      ]),
    ],
  );

  setChildren(dialog, [form]);
  setChildren(dialogHost, [dialog]);
  dialog.showModal();
}

export function renderUncollectedSection({ vm, state, filters, onFilterChange, dialogHost, pendingCollections, onCommitted }) {
  const lang = getLanguage();
  const allRows = normalizeUncollectedRows(vm);
  const currentPeriodCode = formatPeriodCode(state.year || vm.billing_year, state.month || vm.billing_month);
  const distinctPeriods = Array.from(
    new Set(allRows.map((r) => formatPeriodCode(r.billingYear, r.billingMonth)).filter(Boolean)),
  ).sort();

  const filtered = allRows.filter((r) => {
    if (filters.kind !== "all" && r.kind !== filters.kind) return false;
    if (filters.apartmentUuid && r.apartmentUuid !== filters.apartmentUuid) return false;
    if (filters.party === "role:tenant" && r.payerResponsibility !== "tenant") return false;
    if (filters.party === "role:owner" && r.payerResponsibility !== "owner") return false;
    if (filters.party.startsWith("lp:") && r.leasePayerUuid !== filters.party.slice(3)) return false;
    if (filters.party.startsWith("uo:") && r.unitOwnerUuid !== filters.party.slice(3)) return false;
    if (filters.period === "current") {
      if (r.billingYear && r.billingMonth && formatPeriodCode(r.billingYear, r.billingMonth) !== currentPeriodCode) {
        return false;
      }
    } else if (filters.period && filters.period !== "all_open") {
      if (formatPeriodCode(r.billingYear, r.billingMonth) !== filters.period) return false;
    }
    return true;
  });

  const recTotals = new Map();
  const advTotals = new Map();
  for (const r of filtered) {
    const map = r.kind === "advances" ? advTotals : recTotals;
    map.set(r.currency, (map.get(r.currency) || 0) + Number(r.openAmount || 0));
  }

  const kindBtns = UNCOLLECTED_KINDS.map((spec) =>
    createEl("button", {
      type: "button",
      className: "filter-pill",
      "aria-pressed": String(filters.kind === spec.key),
      "data-uncollected-filter": spec.key,
      text: t(spec.labelKey),
      onClick: () => onFilterChange({ kind: spec.key }),
    }),
  );

  const apartmentOptions = [
    { value: "", label: t("finance_v2.filter_apartment_all") },
    ...(vm.apartments || []).map((a) => ({ value: a.public_uuid, label: a.name })),
  ];
  const periodOptions = [
    { value: "all_open", label: t("finance_v2.filter_periods_all_open") },
    ...(currentPeriodCode
      ? [{ value: "current", label: t("finance_v2.filter_periods_current", { period: currentPeriodCode }) }]
      : []),
    ...distinctPeriods.map((p) => ({ value: p, label: p })),
  ];
  const selectors = [
    ["apartmentUuid", "uncollected-apartment", "payments.col_apartment", apartmentOptions],
    ["party", "uncollected-party", "finance_v2.col_party_role", buildPartyFilterOptions(vm, allRows)],
    ["period", "uncollected-period", "finance_v2.col_open_period", periodOptions],
  ].map(([key, id, label, options]) => createEl("select", {
    className: "input-sm",
    "aria-label": t(label),
    "data-filter": id,
    onChange: (ev) => onFilterChange({ [key]: ev.target.value }),
  }, options.map(({ value, label }) => createEl("option", {
    value, selected: filters[key] === value, text: label,
  }))));

  const kpiBadges = [];
  for (const [cur, sum] of recTotals.entries()) {
    kpiBadges.push(createEl("span", {
      className: "badge badge-warning",
      text: `${t("finance_v2.kpi_open_receivables")}: ${formatCurrency(sum, cur, lang)}`,
    }));
  }
  for (const [cur, sum] of advTotals.entries()) {
    kpiBadges.push(createEl("span", {
      className: "badge badge-neutral",
      text: `${t("finance_v2.kpi_open_advances")}: ${formatCurrency(sum, cur, lang)}`,
    }));
  }

  const filterCard = createEl("div", { className: "card stack-sm", "data-guide-id": "payments-uncollected-filters" }, [
    createEl("div", { className: "filter-toolbar" }, [
      createEl("div", { className: "filter-pills" }, kindBtns),
      createEl("div", { className: "cluster" }, kpiBadges),
    ]),
    createEl("div", { className: "cluster" }, selectors),
  ]);

  if (!filtered.length) {
    return createEl("div", { className: "stack" }, [
      filterCard,
      createEl("div", { className: "card empty-state" }, [
        createEl("p", { className: "text-muted", text: t("finance_v2.uncollected_empty") }),
      ]),
    ]);
  }

  const headers = [
    "finance_v2.col_kind_title", "payments.col_apartment", "finance_v2.col_party_role",
    "finance_v2.col_open_period", "finance_v2.col_assessed_requested",
    "finance_v2.col_paid_collected", "finance_v2.col_open_balance", "payments.col_actions",
  ].map((key) => t(key));

  const trs = filtered.map((r) => {
    const periodText = formatPeriodCode(r.billingYear, r.billingMonth);
    const isEarlier = Boolean(
      r.billingYear && r.billingMonth && state.year && state.month
      && (r.billingYear < state.year || (r.billingYear === state.year && r.billingMonth < state.month)),
    );
    const periodChildren = [];
    if (periodText) periodChildren.push(createEl("span", { text: periodText }));
    if (r.dueDate) {
      periodChildren.push(createEl("div", { className: "text-xs text-muted", text: formatLocalizedDate(r.dueDate, lang) }));
    }
    if (isEarlier) {
      periodChildren.push(createEl("span", { className: "badge badge-warning", text: t("finance_v2.earlier_period_badge") }));
    }
    if (!periodChildren.length) {
      periodChildren.push(createEl("span", { className: "text-muted", text: t("reserve_fund.not_available") }));
    }

    const kindLabel = UNCOLLECTED_KINDS.find(({ key }) => key === r.kind).labelKey;

    const actions = [];
    if (r.canCollect) {
      const period = { year: state.year || vm.billing_year, month: state.month || vm.billing_month };
      const isBusy = Boolean(pendingCollections.get(r.targetUuid)?.inFlight);
      actions.push(createEl("button", {
        type: "button",
        className: "btn btn-primary collection-action",
        "data-action": "collect-in-full",
        "data-target-uuid": r.targetUuid,
        disabled: isBusy,
        text: t("payments.settle_full"),
        title: t("payments.settle_full_hint"),
        onClick: (event) => void collectInFull({
          button: event.currentTarget, row: r, period, pendingCollections, onCommitted, onFilterChange,
        }),
      }));
      actions.push(createEl("button", {
        type: "button",
        className: "btn btn-secondary collection-action",
        "data-action": "quick-collect",
        "data-target-uuid": r.targetUuid,
        disabled: isBusy,
        text: t("payments.collect_partial"),
        onClick: () => openQuickCollectDialog({ dialogHost, row: r, statePeriod: period, onCommitted }),
      }));
    }

    return createEl("tr", { "data-uncollected-uuid": r.targetUuid, "data-uncollected-kind": r.kind }, [
      createEl("td", { "data-label": headers[0] }, [
        createEl("div", { className: "stack-2xs" }, [
          createEl("span", { className: "badge badge-neutral", text: t(kindLabel) }),
          createEl("span", { text: r.title }),
        ]),
      ]),
      createEl("td", { "data-label": headers[1], text: r.apartmentName }),
      createEl("td", { "data-label": headers[2] }, [
        createEl("div", { className: "stack-2xs" }, [
          createEl("span", { text: r.payerName }),
          createEl("span", { className: "text-xs text-muted", text: roleLabel(r.payerResponsibility) }),
        ]),
      ]),
      createEl("td", { "data-label": headers[3] }, periodChildren),
      ...[r.totalAmount, r.paidAmount, r.openAmount].map((amount, index) =>
        createEl("td", { "data-label": headers[4 + index], className: "numeric", text: formatCurrency(amount, r.currency, lang) }),
      ),
      createEl("td", { "data-label": headers[7] }, actions.length ? [createEl("div", { className: "cluster" }, actions)] : []),
    ]);
  });

  const tableCard = createEl("div", { className: "card table-wrap" }, [
    createEl("table", { className: "table table-responsive-cards" }, [
      createEl("thead", {}, [createEl("tr", {}, headers.map((h) => createEl("th", { text: h })))]),
      createEl("tbody", {}, trs),
    ]),
  ]);

  return createEl("div", { className: "stack" }, [
    filterCard,
    createTableWithViewToggle({
      tableKey: "payments_uncollected",
      tableEl: tableCard,
      guideId: "payments-uncollected-density-toggle",
    }),
  ]);
}
