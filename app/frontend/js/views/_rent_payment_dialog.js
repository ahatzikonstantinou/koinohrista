import { createPayment, fetchRentCharges, generateIdempotencyKey, getPaymentReceiptPdfUrl } from "../core/api.js";
import { getLanguage, hydrateDom, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { currencyNumberFormat, parseDecimalInput } from "../utils.js";

const METHODS = ["bank_transfer", "cash", "card", "standing_order", "check", "sepa", "other"];

function minorUnits(decimal, scale) {
  if (!decimal || decimal.startsWith("-")) return null;
  const [whole, fraction = ""] = decimal.split(".");
  if (/[1-9]/.test(fraction.slice(scale))) return null;
  return BigInt(whole + fraction.slice(0, scale).padEnd(scale, "0"));
}

function decimalAmount(units, scale) {
  if (!scale) return String(units);
  const digits = String(units).padStart(scale + 1, "0");
  return `${digits.slice(0, -scale)}.${digits.slice(-scale)}`;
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
  const payer = createEl("select", { id: "rent-payment-payer", required: true });
  const mode = createEl("select", { id: "rent-payment-allocation" }, ["fifo", "explicit"].map((value) =>
    createEl("option", { value, "data-i18n": `rent_payment.${value}` }),
  ));
  const amount = moneyInput("rent-payment-amount");
  const credit = moneyInput("rent-payment-credit");
  const date = createEl("input", { id: "rent-payment-date", type: "date", required: true });
  const method = createEl("select", { id: "rent-payment-method" }, METHODS.map((value) =>
    createEl("option", { value, "data-i18n": `quick_payment.method_${value}` }),
  ));
  const notes = createEl("textarea", { id: "rent-payment-notes", rows: "2", maxlength: "2000" });
  const subtitle = createEl("p", { className: "text-secondary" });
  const cycles = createEl("div", { className: "data-table-wrap" });
  const creditPreview = createEl("p", { className: "text-sm text-muted", "aria-live": "polite", hidden: true });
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
    type: "submit", className: "btn btn-primary", text: t("quick_payment.submit_button"),
  });
  const controls = createEl("fieldset", { className: "stack", disabled: true }, [
    createEl("div", { className: "form-grid-2" }, [
      field("payments.col_payer", payer), field("rent_payment.allocation", mode),
      field("payments.field_amount", amount), field("rent_payment.credit", credit),
      field("payments.field_payment_date", date), field("payments.field_payment_method", method),
    ]),
    cycles,
    creditPreview,
    field("quick_payment.notes_label", notes),
  ]);
  const form = createEl("form", {}, [
    createEl("div", { className: "dialog-body stack" }, [subtitle, status, error, controls]),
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
    const reserved = credit.value.trim() ? minorUnits(parseDecimalInput(credit.value), scale) : 0n;
    const explicit = mode.value === "explicit";
    let remaining = (total ?? 0n) - (reserved ?? 0n);
    let valid = total !== null && reserved !== null && remaining > 0n;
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
      allocation.textContent = formatter.format(decimalAmount(applied ?? 0n, scale));
      after.textContent = withinBalance ? formatter.format(decimalAmount(balance - applied, scale)) : "—";
    }
    if (reserved !== null && reserved > 0n) {
      creditPreview.textContent = t("finance_v2.receipt_surplus_preview", {
        amount: formatter.format(decimalAmount(reserved, scale)),
      });
      creditPreview.hidden = false;
    } else {
      creditPreview.textContent = "";
      creditPreview.hidden = true;
    }
    if (!valid || remaining !== 0n) return null;
    return {
      amount_base: decimalAmount(total, scale),
      credit_amount: decimalAmount(reserved, scale),
      selected_amounts: explicit ? selected : null,
    };
  }

  function renderCycles() {
    const { targets, scale, formatter, lang } = session;
    const explicit = mode.value === "explicit";
    const headers = [t("rent_ledger.period"), t("rent_payment.balance_before"),
      t("rent_payment.allocated"), t("rent_payment.balance_after")];
    rows = targets.filter((target) => target.payer_uuid === payer.value).map((target) => {
      const balance = minorUnits(target.outstanding, scale);
      const period = formatCoverage(target.period_start, target.period_end, lang);
      const input = moneyInput();
      input.hidden = !explicit;
      input.disabled = !explicit;
      input.setAttribute("aria-label", t("rent_payment.allocate_cycle", { period }));
      const allocation = createEl("span", { hidden: explicit });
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
    preview();
  }

  payer.addEventListener("change", renderCycles);
  mode.addEventListener("change", renderCycles);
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
          notes: notes.value.trim() || null,
        },
      };
    }
    current.busy = true;
    controls.disabled = submit.disabled = dismiss.disabled = true;
    let payment;
    try {
      const { payload, idempotencyKey } = current.attempt;
      payment = await createPayment(payload, { idempotencyKey });
    } catch (failure) {
      current.busy = false;
      if (session !== current || !dialog.open) return;
      const canEdit = failure.status >= 400 && failure.status < 500;
      if (canEdit) current.attempt = null;
      controls.disabled = !canEdit;
      submit.disabled = dismiss.disabled = false;
      submit.textContent = t(canEdit ? "quick_payment.submit_button" : "actions.retry");
      showError(canEdit
        ? (failure.userMessage || (failure.status === 409 ? t("finance_v2.error_idempotency_conflict") : t("errors.unknown_error")))
        : t("rent_payment.retry_same_payment"));
      return;
    }
    current.busy = false;
    current.saved = true;
    if (session === current && dialog.open) {
      dismiss.disabled = false;
      controls.hidden = submit.hidden = true;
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
      session?.controller.abort();
      session = null;
    },
  });

  async function open({
    lease, buildingUuid, year, month, windowEnd, currency, propertyToday, returnFocusTo, fallbackFocus,
  }) {
    if (dialog.open) return;
    if (!lease || lease.can_write === false) {
      showToast(t("finance_v2.error_unauthorized_silo"), { variant: "danger" });
      return;
    }
    session?.controller.abort();
    const lang = getLanguage();
    const formatter = currencyNumberFormat(currency, lang);
    const scale = formatter.resolvedOptions().maximumFractionDigits;
    const controller = new AbortController();
    const current = {
      controller, lease, buildingUuid, year, month, currency, formatter, scale, lang, targets: [],
      returnFocusTo, fallbackFocus,
    };
    session = current;
    rows = [];
    hydrateDom(dialog);
    form.reset();
    date.value = propertyToday || "";
    subtitle.textContent = [lease.apartment_name, lease.tenant_name, currency].filter(Boolean).join(" · ");
    controls.hidden = receipt.hidden = true;
    receipt.removeAttribute("href");
    controls.disabled = submit.disabled = true;
    dismiss.disabled = submit.hidden = false;
    submit.textContent = t("quick_payment.submit_button");
    showError();
    showStatus(t("quick_payment.loading_targets"));
    openDialog(dialog, { returnFocusTo });
    try {
      const history = await fetchRentCharges(
        { leaseUuid: lease.public_uuid, windowEnd }, { signal: controller.signal },
      );
      if (session !== current || !dialog.open) return;
      date.value ||= history.as_of;
      current.targets = history.targets.filter((target) =>
        target.currency === currency && minorUnits(target.outstanding, scale) > 0n,
      ).sort((a, b) => a.period_start.localeCompare(b.period_start) || a.target_uuid.localeCompare(b.target_uuid));
      if (!current.targets.length) {
        showStatus(t("quick_payment.no_open_targets"));
        return;
      }
      const names = new Map(history.charges.flatMap(({ payers }) =>
        payers.map((share) => [share.payer_uuid, share.payer_name]),
      ));
      const payers = [...new Set(current.targets.map((target) => target.payer_uuid))];
      setChildren(payer, payers.map((uuid) => createEl("option", { value: uuid, text: names.get(uuid) || uuid })));
      showStatus();
      controls.hidden = controls.disabled = submit.disabled = false;
      renderCycles();
      payer.focus();
    } catch {
      if (session !== current || !dialog.open) return;
      showStatus();
      showError(t("quick_payment.targets_load_failed"));
    }
  }

  return {
    open,
    close: () => closeDialog(dialog),
    destroy() {
      session?.controller.abort();
      session = null;
      closeDialog(dialog);
      teardown();
      dialog.remove();
    },
  };
}
