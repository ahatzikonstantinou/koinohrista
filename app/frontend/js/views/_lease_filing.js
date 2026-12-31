import { ApiError, apiGet, apiPatch, updateLease, withButtonLock } from "../core/api.js";
import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog } from "../core/ui_primitives.js";
import { formatCurrency } from "../utils.js";
import { makeField } from "./_lease_terms_fields.js";

const label = (name, params) => t(`lease_filing.${name}`, params);
const historyPath = (leaseUuid) => `/api/v2/leases/${encodeURIComponent(leaseUuid)}/filing-history`;
const errorText = (error) => error instanceof ApiError ? error.userMessage : t("errors.unknown_error");

export function leaseEditChoices(lease, payload, tenantChanged) {
  const endChanged = (lease.end_date || null) !== payload.end_date;
  const termChanged = ["monthly_rent", "currency", "due_day", "proration_strategy", "deposit_amount"]
    .some((field) => Object.hasOwn(payload, field));
  if (!endChanged && !termChanged && !tenantChanged) return [];
  const choices = ["correction"];
  if (!tenantChanged) choices.push("amendment");
  if (endChanged && payload.end_date && lease.end_date && payload.end_date > lease.end_date
      && !termChanged && !tenantChanged) choices.unshift("extension");
  if (endChanged && payload.end_date && (!lease.end_date || payload.end_date <= lease.end_date)) choices.push("termination");
  if (tenantChanged || Object.hasOwn(payload, "monthly_rent")) choices.push("new_lease");
  return choices;
}

function changeLines(change) {
  const display = (field, value) => {
    if (value === null) return t("leases.open_ended");
    if (field.endsWith("_date")) return formatLocalizedDate(value);
    if (field === "proration_strategy") return t(`leases.proration_${value}`);
    return value;
  };
  return createEl("ul", {}, Object.keys(change.after).map((field) => createEl("li", {
    text: label("changed_field", {
      field: label(`field_${field}`),
      before: display(field, change.before[field]),
      after: display(field, change.after[field]),
    }),
  })));
}

export function createLeaseFilingReview(host) {
  const dialog = createEl("dialog", { "aria-labelledby": "lease-filing-review-title" });
  const title = createEl("h2", { id: "lease-filing-review-title", text: label("review_title") });
  const choice = createEl("select", { id: "lease-filing-intent" });
  const effective = createEl("input", { id: "lease-filing-effective", type: "date" });
  const effectiveField = makeField(effective.id, label("effective_from"), effective);
  const info = createEl("div", { className: "stack", "aria-live": "polite" });
  const reminder = createEl("input", { id: "lease-filing-reminder", type: "checkbox" });
  const reminderField = createEl("label", { className: "cluster", for: reminder.id, hidden: true }, [
    reminder, label("remind"),
  ]);
  const confirm = createEl("button", { type: "submit", className: "btn btn-primary" });
  const cancel = createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") });
  const form = createEl("form", {}, [
    title, makeField(choice.id, label("intent"), choice), effectiveField, info, reminderField,
    createEl("div", { className: "dialog-footer" }, [cancel, confirm]),
  ]);
  dialog.append(form);
  host.append(dialog);
  const teardown = setupDialog(dialog);
  let context;
  let controller;
  let plan;
  let saving = false;

  async function load() {
    controller?.abort();
    plan = null;
    reminder.checked = false;
    reminderField.hidden = true;
    confirm.textContent = t("leases.confirm_change");
    confirm.disabled = true;
    setChildren(info);
    const intent = choice.value;
    effectiveField.hidden = intent !== "amendment";
    if (!intent) return;
    if (["termination", "new_lease"].includes(intent)) {
      info.textContent = label(`${intent}_next`);
      confirm.textContent = label("continue");
      confirm.disabled = false;
      return;
    }
    if (intent === "amendment" && (!effective.value || !effective.validity.valid)) {
      info.textContent = label("effective_required");
      return;
    }
    const current = new AbortController();
    controller = current;
    const payload = {
      ...context.payload,
      effective_from: intent === "amendment" ? effective.value : context.payload.effective_from,
      change_intent: intent,
    };
    info.textContent = label("loading");
    try {
      const preview = await updateLease(context.lease.public_uuid, { ...payload, dry_run: true }, { signal: current.signal });
      if (current.signal.aborted || !dialog.open) return;
      plan = { payload, preview };
      setChildren(info, [
        preview.filing ? changeLines(preview.filing) : null,
        preview.filing ? createEl("p", { text: label(preview.filing.action) }) : null,
        preview.filing?.source ? createEl("a", {
          href: preview.filing.source, target: "_blank", rel: "noopener noreferrer", text: preview.filing.authority,
        }) : null,
        preview.charge_uuids.length ? createEl("p", { text: t("leases.review_summary", {
          count: preview.charge_uuids.length, date: formatLocalizedDate(preview.effective_from),
        }) }) : null,
        preview.corrections.length ? createEl("ul", {}, preview.corrections.map((line) => createEl("li", {
          text: t("leases.review_difference", {
            previous: formatCurrency(line.previous, line.currency, getLanguage()),
            proposed: formatCurrency(line.proposed, line.currency, getLanguage()),
          }),
        }))) : null,
      ]);
      reminderField.hidden = !preview.filing || preview.filing.action === "none";
      confirm.disabled = false;
    } catch (error) {
      if (!current.signal.aborted) info.textContent = errorText(error);
    }
  }

  choice.addEventListener("change", load);
  effective.addEventListener("input", load);
  dialog.addEventListener("cancel", (event) => {
    if (saving) event.preventDefault();
  });
  dialog.addEventListener("close", () => { if (!dialog.open) controller?.abort(); });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (confirm.disabled) return;
    if (["termination", "new_lease"].includes(choice.value)) {
      closeDialog(dialog);
      context.alternate(choice.value, context.payload);
      return;
    }
    if (!plan) return;
    withButtonLock(confirm, async () => {
      const currentContext = context;
      saving = true;
      choice.disabled = effective.disabled = reminder.disabled = cancel.disabled = true;
      try {
        await updateLease(currentContext.lease.public_uuid, {
          ...plan.payload, confirmed_preview: plan.preview, filing_reminder: reminder.checked,
        });
        if (context !== currentContext || !dialog.open) return;
        closeDialog(dialog);
        await currentContext.saved();
      } catch (error) {
        info.prepend(createEl("div", { className: "alert alert-danger", role: "alert", text: errorText(error) }));
        if (error instanceof ApiError && error.isConflict) await load();
      } finally {
        saving = false;
        choice.disabled = effective.disabled = reminder.disabled = cancel.disabled = false;
      }
    });
  });
  return {
    open(next, choices) {
      context = next;
      setChildren(choice, [
        createEl("option", { value: "", text: label("choose") }),
        ...choices.map((value) => createEl("option", { value, text: label(value) })),
      ]);
      effective.min = next.lease.start_date;
      effective.max = next.payload.end_date || "";
      effective.value = next.today;
      openDialog(dialog);
      load();
    },
    destroy() {
      controller?.abort();
      teardown();
      dialog.remove();
    },
  };
}

export function leaseFilingHistory({ lease, today, selected, signal }) {
  const body = createEl("div", { className: "stack" });
  const details = createEl("details", { className: "card", open: Boolean(selected) }, [
    createEl("summary", { text: label("history") }), body,
  ]);
  let focusSelected = Boolean(selected);
  function render(rows) {
    setChildren(body, rows.length ? rows.map((row) => {
      const error = createEl("p", { className: "text-danger", role: "alert", hidden: true });
      const date = createEl("input", {
        id: `filing-date-${row.uuid}`, type: "date", value: today, max: today, required: true,
      });
      const completionLabel = label(row.status === "needs_review" ? "review_complete" : "complete");
      const complete = createEl("input", { type: "checkbox", id: `filing-complete-${row.uuid}` });
      const act = (payload) => {
        error.hidden = true;
        return apiPatch(`${historyPath(lease.public_uuid)}/${row.uuid}`, payload).then(
          (updated) => render(rows.map((item) => item.uuid === updated.uuid ? updated : item)),
          (failure) => {
            error.textContent = errorText(failure);
            error.hidden = false;
            complete.checked = false;
          },
        );
      };
      complete.addEventListener("change", async () => {
        if (!date.reportValidity()) {
          complete.checked = false;
          return;
        }
        complete.disabled = date.disabled = true;
        await act({ operation: "complete", completed_on: date.value });
        complete.disabled = date.disabled = false;
      });
      return createEl("article", { className: "card stack-sm", id: `filing-${row.uuid}`, tabindex: "-1" }, [
        createEl("strong", { text: `${label(row.intent)} · ${formatLocalizedDate(row.effective_from)}` }),
        changeLines(row),
        createEl("p", { text: label(row.action) }),
        row.completed_on ? createEl("p", { text: label("completed_on", { date: formatLocalizedDate(row.completed_on) }) }) : null,
        row.reviewed_on ? createEl("p", { text: label("reviewed_on", { date: formatLocalizedDate(row.reviewed_on) }) }) : null,
        ["pending", "needs_review"].includes(row.status) && lease.can_write ? createEl("div", { className: "stack-sm" }, [
          makeField(date.id, label("completion_date"), date),
          createEl("label", { className: "cluster", for: complete.id }, [complete, completionLabel]),
        ]) : null,
        ["amendment", "extension"].includes(row.intent) && lease.can_write ? createEl("button", {
          type: "button", className: "btn btn-secondary btn-sm", text: label("reclassify"),
          onClick: (event) => withButtonLock(event.currentTarget, () => act({ operation: "reclassify" })),
        }) : null,
        error,
      ]);
    }) : [createEl("p", { text: label("empty") })]);
    if (focusSelected) {
      focusSelected = false;
      details.querySelector(`#filing-${CSS.escape(selected)}`)?.focus();
    }
  }
  let loaded = false;
  function load() {
    if (loaded || !details.open) return;
    loaded = true;
    apiGet(historyPath(lease.public_uuid), {}, { signal }).then(render, (error) => {
      if (signal.aborted) return;
      loaded = false;
      body.textContent = errorText(error);
    });
  }
  details.addEventListener("toggle", load);
  load();
  return details;
}
