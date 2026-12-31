import { createPayment, fetchRentCharges, generateIdempotencyKey, getPaymentReceiptPdfUrl } from "../core/api.js";
import { getLanguage, hydrateDom, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { currencyNumberFormat, formatDecimalDisplay, parseDecimalInput } from "../utils.js";

const METHODS = ["bank_transfer", "cash", "card", "standing_order", "check", "sepa", "other"];

function minorUnits(decimal, scale) {
  if (!decimal || decimal.startsWith("-")) return null;
  const [whole, fraction = ""] = decimal.split(".");
  if (/[1-9]/.test(fraction.slice(scale))) return null;
  return BigInt(whole + fraction.slice(0, scale).padEnd(scale, "0"));
}

function decimalAmount(units, scale) {
  if (!scale) return String(units);
  const negative = units < 0n;
  const digits = String(negative ? -units : units).padStart(scale + 1, "0");
  return `${negative ? "-" : ""}${digits.slice(0, -scale)}.${digits.slice(-scale)}`;
}

function moneyInput(id = null) {
  return createEl("input", { id, type: "text", inputmode: "decimal", autocomplete: "off" });
}

function field(key, control) {
  return createEl("div", { className: "field" }, [
    createEl("label", { for: control.id, "data-i18n": key }), control,
  ]);
}

export function createRentPaymentDialog({ hostContainer, formatCoverage, onCommitted }) {
  const leaseSelect = createEl("select", { id: "rent-payment-lease" });
  const leaseChoice = field("leases.apartment_label", leaseSelect);
  const payer = createEl("select", { id: "rent-payment-payer", required: true });
  const payerName = createEl("input", { id: "rent-payment-payer-name", type: "text", readonly: true });
  const payerChoice = field("payments.col_payer", payer);
  const fixedPayer = field("payments.col_payer", payerName);
  const actualPayer = createEl("input", { id: "rent-payment-actual-payer", type: "text", maxlength: "200" });
  const mode = createEl("select", { id: "rent-payment-allocation" });
  const amount = moneyInput("rent-payment-amount");
  const balancePreview = createEl("output", {
    id: "rent-payment-balance", className: "num", for: amount.id, "aria-live": "polite",
  });
  const date = createEl("input", { id: "rent-payment-date", type: "date", required: true });
  const method = createEl("select", { id: "rent-payment-method" }, METHODS.map((value) =>
    createEl("option", { value, "data-i18n": `quick_payment.method_${value}` }),
  ));
  const notes = createEl("textarea", { id: "rent-payment-notes", rows: "2", maxlength: "2000" });
  const subtitle = createEl("p", { className: "text-secondary" });
  const cycles = createEl("div", { className: "data-table-wrap" });
  const status = createEl("p", { role: "status", hidden: true });
  const error = createEl("p", { className: "alert alert-danger", role: "alert", hidden: true });
  const receipt = createEl("a", {
    className: "btn btn-secondary", target: "_blank", rel: "noopener", hidden: true,
    "data-i18n": "payments.action_receipt_pdf",
  });
  const dismiss = createEl("button", {
    type: "button", className: "btn btn-secondary", "data-dialog-close": true, "data-i18n": "actions.close",
  });
  const submit = createEl("button", {
    type: "submit", className: "btn btn-primary", text: t("rent_payment.submit"),
  });
  const controls = createEl("fieldset", { className: "stack", disabled: true }, [
    createEl("div", { className: "form-grid-2" }, [
      payerChoice, fixedPayer, field("rent_payment.allocation", mode),
      field("rent_payment.receipt_amount", amount), field("rent_payment.receipt_balance", balancePreview),
      field("payments.field_payment_date", date), field("payments.field_payment_method", method),
    ]),
    cycles,
    field("payments.actual_payer_name", actualPayer),
    field("quick_payment.notes_label", notes),
  ]);
  const form = createEl("form", {}, [
    createEl("div", { className: "dialog-body stack" }, [subtitle, leaseChoice, status, error, controls]),
    createEl("div", { className: "dialog-footer" }, [receipt, dismiss, submit]),
  ]);
  const dialog = createEl("dialog", { id: "rent-payment", "aria-labelledby": "rent-payment-title" }, [
    createEl("div", { className: "dialog-header" }, [
      createEl("h2", { id: "rent-payment-title", "data-i18n": "rent_payment.title" }),
    ]),
    form,
  ]);
  hostContainer.append(dialog);
  let session = null;
  let rows = [];

  function showError(message = "") {
    error.textContent = message;
    error.hidden = !message;
  }

  function showStatus(message = "") {
    status.textContent = message;
    status.hidden = !message;
  }

  function preview() {
    const { scale, formatter } = session;
    const total = minorUnits(parseDecimalInput(amount.value), scale);
    const explicit = mode.value === "explicit";
    let due = 0n;
    let remaining = total ?? 0n;
    let valid = total !== null && total > 0n;
    const selected = {};
    for (const { target, balance, input, allocation, after } of rows) {
      const applied = explicit
        ? (input.value.trim() ? minorUnits(parseDecimalInput(input.value), scale) : 0n)
        : (remaining > 0n ? (remaining < balance ? remaining : balance) : 0n);
      const withinBalance = applied !== null && applied <= balance;
      input.setAttribute("aria-invalid", String(!withinBalance));
      valid &&= withinBalance;
      if (withinBalance) {
        remaining -= applied;
        if (applied > 0n) selected[target.target_uuid] = decimalAmount(applied, scale);
      }
      if (!explicit || applied > 0n) due += balance;
      allocation.textContent = formatter.format(decimalAmount(applied ?? 0n, scale));
      after.textContent = withinBalance ? formatter.format(decimalAmount(balance - applied, scale)) : "—";
    }
    const balanceAfterReceipt = due - (total ?? 0n);
    const surplus = balanceAfterReceipt < 0n ? -balanceAfterReceipt : 0n;
    const balanceText = formatter.format(decimalAmount(balanceAfterReceipt, scale));
    balancePreview.value = total === null || due === 0n ? "—"
      : balanceAfterReceipt < 0n ? t("rent_payment.balance_credit", { amount: balanceText })
      : balanceText;
    if (!valid || remaining !== surplus || remaining === total) return null;
    return {
      amount_base: decimalAmount(total, scale),
      credit_amount: decimalAmount(surplus, scale),
      selected_amounts: mode.value === "fifo" ? null : selected,
    };
  }

  function renderCycles(prefillAmount = false) {
    const { targets, scale, formatter, lang, chargeUuid } = session;
    const manualAmounts = mode.value === "explicit";
    const selectedChargeOnly = mode.value === "selected_charge";
    const headers = [t("rent_ledger.period"), t("rent_payment.balance_before"),
      t("rent_payment.allocated"), t("rent_payment.balance_after")];
    rows = targets.filter((target) => target.payer_uuid === payer.value
      && (!selectedChargeOnly || target.target_uuid === chargeUuid)).map((target) => {
      const balance = minorUnits(target.outstanding, scale);
      const period = formatCoverage(target.period_start, target.period_end, lang);
      const input = moneyInput();
      input.hidden = !manualAmounts;
      input.disabled = !manualAmounts;
      if (manualAmounts && chargeUuid === target.target_uuid) {
        const total = minorUnits(parseDecimalInput(amount.value), scale) ?? balance;
        input.value = formatDecimalDisplay(decimalAmount(total < balance ? total : balance, scale), lang,
          { decimals: scale, useGrouping: false });
      }
      input.setAttribute("aria-label", t("rent_payment.allocate_cycle", { period }));
      const allocation = createEl("span", { hidden: manualAmounts });
      const after = createEl("span");
      const cells = [period, formatter.format(target.outstanding), [input, allocation], after];
      const row = createEl("tr", {}, cells.map((cell, index) =>
        createEl("td", { "data-label": headers[index] }, cell),
      ));
      return { target, balance, input, allocation, after, row };
    });
    setChildren(cycles, [createEl("table", { className: "data-table" }, [
      createEl("thead", {}, [createEl("tr", {}, headers.map((header) =>
        createEl("th", { scope: "col", text: header }),
      ))]),
      createEl("tbody", {}, rows.map(({ row }) => row)),
    ])]);
    if (prefillAmount && selectedChargeOnly && rows.length === 1) {
      amount.value = formatDecimalDisplay(rows[0].target.outstanding, lang, { decimals: scale, useGrouping: false });
    }
    preview();
  }

  payer.addEventListener("change", () => renderCycles(true));
  mode.addEventListener("change", () => renderCycles());
  form.addEventListener("input", () => {
    if (!session?.targets.length || session.attempt) return;
    showError();
    preview();
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const current = session;
    if (!dialog.open || !current?.targets.length || current.busy || current.saved) return;
    showError();
    if (!current.attempt) {
      const amounts = preview();
      if (!amounts) {
        showError(t("rent_payment.invalid_allocation"));
        return;
      }
      const { lease, buildingUuid, year, month, currency } = current;
      current.attempt = {
        idempotencyKey: generateIdempotencyKey(),
        payload: {
          ...amounts, building_uuid: buildingUuid, apartment_uuid: lease.apartment_uuid,
          lease_uuid: lease.public_uuid, lease_payer_uuid: payer.value, target_type: "rent",
          currency, year, month, payment_date: date.value, payment_method: method.value,
          actual_payer_name: actualPayer.value.trim() || null,
          notes: notes.value.trim() || null,
        },
      };
    }
    current.busy = true;
    controls.disabled = submit.disabled = dismiss.disabled = leaseSelect.disabled = true;
    let payment;
    try {
      const { payload, idempotencyKey } = current.attempt;
      payment = await createPayment(payload, { idempotencyKey });
    } catch (failure) {
      current.busy = false;
      if (session !== current || !dialog.open) return;
      const canEdit = failure.status >= 400 && failure.status < 500;
      if (canEdit) current.attempt = null;
      controls.disabled = leaseSelect.disabled = !canEdit;
      submit.disabled = dismiss.disabled = false;
      submit.textContent = t(canEdit ? "rent_payment.submit" : "actions.retry");
      showError(canEdit
        ? (failure.userMessage || (failure.status === 409 ? t("finance_v2.error_idempotency_conflict") : t("errors.unknown_error")))
        : t("rent_payment.retry_same_payment"));
      return;
    }
    current.busy = false;
    current.saved = true;
    if (session === current && dialog.open) {
      dismiss.disabled = false;
      controls.hidden = submit.hidden = leaseChoice.hidden = true;
      if (payment.verification_status === "verified") {
        receipt.href = getPaymentReceiptPdfUrl(payment.public_uuid);
        receipt.hidden = false;
        showStatus(t("payments.created_toast"));
      } else {
        showStatus(t("payments.status_pending_review"));
      }
      (receipt.hidden ? dismiss : receipt).focus();
    }
    onCommitted?.();
  });

  dialog.addEventListener("cancel", (event) => {
    if (session?.busy) event.preventDefault();
  });
  const teardown = setupDialog(dialog, {
    closeOnBackdrop: false,
    onClose: () => {
      if (dialog.open || !session) return;
      if (!session.returnFocusTo?.isConnected) session.fallbackFocus?.focus();
      session?.controller?.abort();
      session = null;
    },
  });

  async function loadTargets(current, lease) {
    current.controller?.abort();
    const controller = new AbortController();
    current.controller = controller;
    current.lease = lease;
    current.targets = [];
    const { windowEnd, currency, scale, chargeUuid, payerUuid } = current;
    rows = [];
    setChildren(mode, [...(chargeUuid ? ["selected_charge"] : []), "fifo", "explicit"].map((value) =>
      createEl("option", { value, text: t(`rent_payment.${value}`) }),
    ));
    amount.value = actualPayer.value = notes.value = "";
    subtitle.textContent = (leaseChoice.hidden ? [lease.apartment_name, lease.tenant_name, currency] : [currency])
      .filter(Boolean).join(" · ");
    controls.hidden = controls.disabled = submit.disabled = leaseSelect.disabled = true;
    showError();
    showStatus(t("quick_payment.loading_targets"));
    try {
      const history = await fetchRentCharges(
        { leaseUuid: lease.public_uuid, windowEnd }, { signal: controller.signal },
      );
      if (session !== current || controller.signal.aborted || !dialog.open) return;
      date.value ||= history.as_of;
      const candidates = history.targets.filter((target) =>
        target.currency === currency
        && (!payerUuid || target.payer_uuid === payerUuid)
        && minorUnits(target.outstanding, scale) > 0n,
      ).sort((a, b) => a.period_start.localeCompare(b.period_start) || a.target_uuid.localeCompare(b.target_uuid));
      const payers = [...new Set(candidates.filter((target) => !chargeUuid || target.target_uuid === chargeUuid)
        .map((target) => target.payer_uuid))];
      leaseSelect.disabled = false;
      if (!payers.length) {
        showStatus(t("quick_payment.no_open_targets"));
        return;
      }
      current.targets = candidates.filter((target) => payers.includes(target.payer_uuid));
      const names = new Map(history.charges.flatMap(({ payers }) =>
        payers.map((share) => [share.payer_uuid, share.payer_name]),
      ));
      setChildren(payer, payers.map((uuid) => createEl("option", { value: uuid, text: names.get(uuid) || uuid })));
      const singlePayer = payers.length === 1;
      payerChoice.hidden = singlePayer;
      fixedPayer.hidden = !singlePayer;
      payerName.value = singlePayer ? payer.selectedOptions[0].textContent : "";
      showStatus();
      controls.hidden = controls.disabled = submit.disabled = false;
      renderCycles(true);
      (singlePayer ? amount : payer).focus();
    } catch {
      if (session !== current || controller.signal.aborted || !dialog.open) return;
      leaseSelect.disabled = false;
      showStatus();
      showError(t("quick_payment.targets_load_failed"));
    }
  }

  async function open({
    lease, leaseOptions = [], buildingUuid, year, month, windowEnd, currency, chargeUuid = null, payerUuid = null,
    propertyToday, returnFocusTo, fallbackFocus,
  }) {
    if (dialog.open) return;
    const choices = leaseOptions.filter((option) => option.can_write !== false);
    const initialLease = lease || choices[0];
    if (!initialLease || initialLease.can_write === false) {
      showToast(t("finance_v2.error_unauthorized_silo"), { variant: "danger" });
      return;
    }
    session?.controller?.abort();
    const lang = getLanguage();
    const formatter = currencyNumberFormat(currency, lang);
    const scale = formatter.resolvedOptions().maximumFractionDigits;
    session = {
      choices, buildingUuid, year, month, windowEnd, currency, chargeUuid, payerUuid,
      formatter, scale, lang, targets: [], returnFocusTo, fallbackFocus,
    };
    hydrateDom(dialog);
    form.reset();
    date.value = propertyToday || "";
    receipt.hidden = true;
    receipt.removeAttribute("href");
    dismiss.disabled = submit.hidden = false;
    submit.textContent = t("rent_payment.submit");
    setChildren(leaseSelect, choices.map((option) => createEl("option", {
      value: option.public_uuid,
      text: [option.apartment_name, option.tenant_name, option.start_date].filter(Boolean).join(" · "),
    })));
    leaseChoice.hidden = choices.length <= 1;
    openDialog(dialog, { returnFocusTo });
    await loadTargets(session, initialLease);
  }

  leaseSelect.addEventListener("change", () => {
    const lease = session?.choices.find((option) => option.public_uuid === leaseSelect.value);
    if (lease && !session.attempt && !session.saved) void loadTargets(session, lease);
  });

  return {
    open,
    close: () => closeDialog(dialog),
    destroy() {
      session?.controller?.abort();
      session = null;
      closeDialog(dialog);
      teardown();
      dialog.remove();
    },
  };
}
