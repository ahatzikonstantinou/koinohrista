import { ApiError, generateIdempotencyKey, previewTenantPaymentInstructions, recordQuickPayment, withButtonLock } from "../core/api.js";
import { t } from "../core/i18n.js";
import { bindCopyHelper, closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { currencyNumberFormat, formatCurrency, formatDecimalDisplay } from "../utils.js";
import { buildMetric, STATUS_BADGE_MAP } from "./_tenant_portal_renderers.js";

const TARGET_TYPES = { common_charges: "common_charge_assessment", private_bill: "specific_bill", rent: "rent" };
const DIALOG_ID = "tenant-payment-dialog";

export function closeTenantPaymentDialog() {
  const dialog = document.getElementById(DIALOG_ID);
  if (dialog?.open) closeDialog(dialog, "context-changed");
}

function hasVisibleIssuedShare(vm, instruction) {
  const { payment_domain, target_uuid, payer_uuid } = instruction;
  if (!target_uuid || !payer_uuid) return false;
  if (payment_domain === "common_charges") {
    return (vm.unpaid_period_assessments || []).some(
      (row) => row.assessment_uuid === target_uuid
        && row.lease_payer_uuid === payer_uuid
        && Number(row.balance_due || 0) > 0
        && !["draft", "void"].includes(row.statement_status),
    );
  }
  if (payment_domain === "private_bill") {
    return (vm.specific_bills || []).some(
      (bill) => bill.bill_uuid === target_uuid
        && bill.entry_direction !== "refund"
        && (bill.payer_settlements || []).some(
          (ps) => ps.lease_payer_uuid === payer_uuid && Number(ps.balance_due || 0) > 0,
        ),
    );
  }
  if (payment_domain === "rent") {
    return Boolean((vm.rent_summary?.cycles || []).some(
      (cyc) => cyc.charge_uuid === target_uuid
        && cyc.lease_payer_uuid === payer_uuid
        && Number(cyc.balance_due || 0) > 0,
    ));
  }
  return false;
}

export function tenantPaymentAction(vm, lang, onDeclared) {
  const shares = new Map();
  for (const instruction of vm.payment_instructions) {
    const key = shareKey(instruction);
    if (!shares.has(key)) shares.set(key, []);
    shares.get(key).push(instruction);
  }
  return (instruction) => {
    const rows = shares.get(shareKey(instruction));
    if (rows[0] !== instruction || !instruction.payer_uuid || !TARGET_TYPES[instruction.payment_domain]) return null;
    const canDeclare = vm.writable_payer_uuids.includes(instruction.payer_uuid)
      && instruction.currency === vm.base_currency
      && hasVisibleIssuedShare(vm, instruction);
    if (!canDeclare && !rows.some((row) => row.status === "ready")) return null;
    return createEl("div", { className: "cluster" }, [createEl("button", {
      type: "button", className: "btn btn-secondary", text: t("tenant_portal.payment_options"),
      onClick: (event) => openTenantPaymentDialog(vm, rows, lang, canDeclare, event.currentTarget, onDeclared),
    })]);
  };
}

function shareKey(row) {
  return `${row.payment_domain}/${row.target_uuid}/${row.payer_uuid}`;
}

function openTenantPaymentDialog(vm, rows, lang, canDeclare, opener, onDeclared) {
  if (document.getElementById(DIALOG_ID)) return;
  const { currency, payment_domain, target_uuid, payer_uuid } = rows[0];
  const { maximumFractionDigits: decimals } = currencyNumberFormat(currency, lang).resolvedOptions();
  const balance = rows.reduce((sum, row) => sum + Number(row.amount_due), 0);
  const amountInput = createEl("input", {
    id: "tenant-payment-amount", type: "text", inputmode: "decimal", required: true, maxlength: "24",
    value: formatDecimalDisplay(balance, lang, { decimals, useGrouping: false }),
  });
  const alert = createEl("p", { className: "alert alert-danger", role: "alert", hidden: true });
  const preview = createEl("div", { className: "stack", "aria-live": "polite" });
  const refresh = createEl("button", { type: "submit", className: "btn btn-secondary", text: t("tenant_portal.preview_amount") });
  const declare = createEl("button", { type: "button", className: "btn btn-primary", hidden: !canDeclare, disabled: true, text: t("tenant_portal.declare_payment") });
  const close = createEl("button", { type: "button", className: "btn btn-ghost", text: t("actions.close") });
  const form = createEl("form", {}, [
    createEl("div", { className: "dialog-body stack" }, [
      createEl("div", { className: "field" }, [
        createEl("label", { for: amountInput.id, text: t("tenant_portal.amount_in_currency", { currency }) }), amountInput,
      ]),
      canDeclare ? createEl("p", { className: "text-sm text-secondary", text: t("tenant_portal.declare_payment_hint") }) : null,
      alert, preview,
    ]),
    createEl("div", { className: "dialog-footer" }, [refresh, declare]),
  ]);
  const dialog = createEl("dialog", { id: DIALOG_ID, "aria-labelledby": "tenant-payment-title" }, [
    createEl("div", { className: "dialog-header" }, [
      createEl("h2", { id: "tenant-payment-title", text: t("tenant_portal.payment_options") }), close,
    ]),
    form,
  ]);
  const { year, month } = vm;
  let previewRequest;
  let reviewedAmount;
  let submitting = false;
  const submissionKeys = new Map();

  function invalidatePreview() {
    previewRequest?.abort();
    reviewedAmount = null;
    declare.disabled = true;
    alert.hidden = true;
    setChildren(preview, []);
  }

  function showError(err) {
    alert.textContent = err instanceof ApiError && err.status === 422
      ? t("quick_payment.invalid_amount")
      : err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
    alert.hidden = false;
  }

  async function refreshPreview() {
    invalidatePreview();
    const input = amountInput.value.trim();
    if (!/^\d+(?:[.,]\d+)?$/.test(input) || Number(input.replace(",", ".")) <= 0) {
      alert.textContent = t("quick_payment.invalid_amount");
      alert.hidden = false;
      return;
    }
    const amount = input.replace(",", ".");
    const request = new AbortController();
    previewRequest = request;
    try {
      const instructions = await previewTenantPaymentInstructions({
        year, month, payment_domain, target_uuid, payer_uuid, amount, lease_uuid: vm.lease_uuid,
      }, { signal: request.signal });
      if (request.signal.aborted || !dialog.open) return;
      setChildren(preview, instructions.map((row, index) => renderInstructionCard(row, lang, index)));
      reviewedAmount = amount;
      declare.disabled = !canDeclare;
    } catch (err) {
      if (!request.signal.aborted && dialog.open) showError(err);
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!submitting) refreshPreview();
  });
  amountInput.addEventListener("input", invalidatePreview);
  declare.addEventListener("click", () => {
    if (!canDeclare || !reviewedAmount || submitting) return;
    withButtonLock(declare, async () => {
      submitting = true;
      amountInput.disabled = refresh.disabled = close.disabled = true;
      alert.hidden = true;
      const amount = reviewedAmount;
      if (!submissionKeys.has(amount)) submissionKeys.set(amount, generateIdempotencyKey());
      try {
        await recordQuickPayment({
          year, month, amount, apartment_uuid: vm.apartment_uuid, lease_payer_uuid: payer_uuid,
          target_type: TARGET_TYPES[payment_domain], target_uuid, tenant_declaration: true,
        }, { idempotencyKey: submissionKeys.get(amount) });
        if (dialog.open) closeDialog(dialog, "declared");
        showToast(t("tenant_portal.payment_declared"), { variant: "success" });
        onDeclared();
      } catch (err) {
        if (dialog.open) showError(err);
      } finally {
        submitting = false;
        amountInput.disabled = refresh.disabled = close.disabled = false;
      }
    });
  });
  dialog.addEventListener("cancel", (event) => { if (submitting) event.preventDefault(); });
  dialog.addEventListener("close", () => {
    previewRequest?.abort();
    dialog.remove();
  }, { once: true });
  close.addEventListener("click", () => closeDialog(dialog, "cancel"));
  document.body.appendChild(dialog);
  setupDialog(dialog, { closeOnBackdrop: false });
  openDialog(dialog, { returnFocusTo: opener });
  refreshPreview();
}

function buildCopyHelperButton({ kind, fieldLabel, displayValue, copyValue, actionLabel, enabled }) {
  const statusEl = createEl("span", { className: "copy-helper-status", text: actionLabel });
  const btn = createEl(
    "button",
    {
      type: "button",
      className: "copy-helper-btn",
      "data-copy-kind": kind,
      disabled: !enabled,
    },
    [
      createEl("span", { className: "stack", style: { gap: "var(--space-1)" } }, [
        createEl("span", { className: "copy-helper-label", text: fieldLabel }),
        createEl("span", { className: "copy-helper-value", text: displayValue }),
      ]),
      statusEl,
    ],
  );
  if (enabled && copyValue) {
    bindCopyHelper(btn, copyValue, { statusEl });
  }
  return btn;
}

const INSTRUCTION_LABEL_KEYS = {
  common_charges: "common_charges_instruction",
  rent: "rent_instruction",
  private_bill: "private_bill_instruction",
};

function instructionLabel(instruction, vm = null) {
  if (instruction?.payment_domain === "private_bill" && vm?.specific_bills) {
    const bill = vm.specific_bills.find((row) => row.bill_uuid === instruction.target_uuid);
    if (bill?.title) {
      return `${t("tenant_portal.private_bill_instruction")} · ${bill.title}`;
    }
  }
  const key = INSTRUCTION_LABEL_KEYS[instruction?.payment_domain] || "other_instruction";
  return t(`tenant_portal.${key}`);
}

function qrImages(instruction) {
  const images = [];
  if (instruction.epc_qr_svg) {
    images.push(createEl("img", {
      className: "portal-payment-qr",
      src: `data:image/svg+xml;charset=utf-8,${encodeURIComponent(instruction.epc_qr_svg)}`,
      alt: t("tenant_portal.qr_alt"),
      loading: "lazy",
    }));
  }
  if (instruction.iris_qr_png) {
    images.push(createEl("div", { className: "stack" }, [
      createEl("img", {
        className: "portal-payment-qr",
        src: `data:image/png;base64,${instruction.iris_qr_png}`,
        alt: t("tenant_portal.iris_qr_alt"),
        loading: "lazy",
      }),
      createEl("p", { className: "text-sm text-secondary", text: t("tenant_portal.iris_qr_hint") }),
    ]));
  }
  return images;
}

function renderInstructionCard(instruction, lang, index, action = null, vm = null) {
  const currency = instruction.currency;
  const amount = formatCurrency(instruction.amount_due, currency, lang);
  const { maximumFractionDigits: decimals } = currencyNumberFormat(currency, lang).resolvedOptions();
  const plainAmount = formatDecimalDisplay(instruction.amount_due, lang, { decimals, useGrouping: false });
  const iban = instruction.iban_display || "";
  const reference = instruction.rf_reference || instruction.payment_reference || "";
  const copyText = [iban, plainAmount, reference].filter(Boolean).join("\n");
  const fields = [
    buildCopyHelperButton({
      kind: `${instruction.payment_domain || "payment"}-amount`,
      fieldLabel: t("tenant_portal.amount_due_title"),
      displayValue: amount,
      copyValue: plainAmount,
      actionLabel: t("actions.copy_amount"),
      enabled: Number(instruction.amount_due) > 0,
    }),
    buildCopyHelperButton({
      kind: `${instruction.payment_domain || "payment"}-iban`,
      fieldLabel: t("tenant_portal.iban_label"),
      displayValue: iban || t("tenant_portal.iban_unavailable"),
      copyValue: iban,
      actionLabel: t("actions.copy_iban"),
      enabled: Boolean(iban),
    }),
    buildCopyHelperButton({
      kind: `${instruction.payment_domain || "payment"}-reference`,
      fieldLabel: instruction.rf_reference ? t("tenant_portal.rf_reference_label") : t("tenant_portal.reference_label"),
      displayValue: reference || t("tenant_portal.reference_unavailable"),
      copyValue: reference,
      actionLabel: t("actions.copy_reference"),
      enabled: Boolean(reference),
    }),
  ];
  if (copyText) {
    fields.push(
      buildCopyHelperButton({
        kind: `${instruction.payment_domain || "payment"}-all`,
        fieldLabel: t("tenant_portal.copy_instruction_label"),
        displayValue: t("tenant_portal.copy_instruction_hint"),
        copyValue: copyText,
        actionLabel: t("tenant_portal.copy_instruction"),
        enabled: true,
      }),
    );
  }
  return createEl("article", {
    className: "card stack",
    "data-payment-instruction": instruction.payment_domain || "other",
    "data-target-uuid": instruction.target_uuid || "",
    "data-instruction-index": index,
  }, [
    createEl("div", { className: "card-header", style: { marginBlockEnd: "0" } }, [
      createEl("h3", { style: { marginBlockEnd: "0" }, text: instructionLabel(instruction, vm) }),
      createEl("span", { className: STATUS_BADGE_MAP[instruction.status] || "badge badge-neutral", text: t(`status.${instruction.status || "unpaid"}`) }),
    ]),
    createEl("div", { className: "portal-metrics-grid" }, [
      instruction.beneficiary_name ? buildMetric(t("tenant_portal.beneficiary_label"), instruction.beneficiary_name) : null,
      buildMetric(t("tenant_portal.amount_due_title"), amount),
      buildMetric(t("tenant_portal.iban_label"), instruction.iban_masked || t("tenant_portal.iban_unavailable")),
      buildMetric(t("tenant_portal.reference_label"), reference || t("tenant_portal.reference_unavailable")),
    ]),
    createEl("div", { className: "copy-helpers-grid" }, fields),
    ...qrImages(instruction),
    action,
  ]);
}

export function renderPaymentInstructionsCard(vm, lang, { actionFor = () => null } = {}) {
  const instructions = Array.isArray(vm.payment_instructions) ? vm.payment_instructions : [];
  const currency = vm.base_currency;
  const totalDueNum = Number(vm.total_balance_due || 0);
  const heroBadges = [];
  if (totalDueNum <= 0 && instructions.length === 0) {
    heroBadges.push(createEl("span", { className: "badge badge-success", text: t("status.paid") }));
  } else if (vm.has_overdue) {
    heroBadges.push(createEl("span", { className: "badge badge-danger", text: t("status.overdue") }));
  }
  if (Number(vm.pending_review_amount || 0) > 0) {
    heroBadges.push(createEl("span", { className: "badge badge-info", text: `${t("status.pending_review")}: ${formatCurrency(vm.pending_review_amount, currency, lang)}` }));
  }
  const cards = instructions.map((instruction, index) => renderInstructionCard(instruction, lang, index, actionFor(instruction), vm));
  return createEl("section", { className: "stack", "data-portal-section": "payment-instructions" }, [
    createEl("div", { className: "card stack" }, [
      createEl("div", { className: "portal-balance-hero" }, [
        createEl("div", { className: "stack", style: { gap: "var(--space-1)" } }, [
          createEl("span", { className: "text-sm text-secondary", text: t("tenant_portal.amount_due_title") }),
          createEl("strong", { className: "portal-balance-amount", text: formatCurrency(vm.total_balance_due, currency, lang) }),
        ]),
        heroBadges.length > 0 ? createEl("div", { className: "cluster" }, heroBadges) : null,
      ]),
      createEl("h2", { style: { marginBlockEnd: "0" }, text: t("tenant_portal.payment_details_title") }),
    ]),
    cards.length > 0 ? createEl("div", { className: "stack" }, cards) : createEl("div", { className: "card", text: t("tenant_portal.no_instructions") }),
  ]);
}
