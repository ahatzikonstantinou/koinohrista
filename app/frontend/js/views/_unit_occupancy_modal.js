import { ApiError, fetchUnitOccupancy, issueUnitJoinCode, saveUnitOccupancy, withButtonLock } from "../core/api.js";
import { formatLocalizedDate, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, renderSkeleton, setupDialog, showToast } from "../core/ui_primitives.js";

export function mountUnitForm(host, title, trigger, onClose, { closeOnBackdrop = false } = {}) {
  const error = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const body = createEl("div", { className: "dialog-body stack" }, [error]);
  const submit = createEl("button", { className: "btn btn-primary", type: "submit", text: t("actions.save") });
  const cancel = createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.close") });
  const form = createEl("form", {}, [
    body,
    createEl("div", { className: "dialog-footer" }, [
      cancel,
      submit,
    ]),
  ]);
  const dialog = createEl("dialog", { "aria-label": title }, [
    createEl("div", { className: "dialog-header" }, [createEl("h2", { text: title })]),
    form,
  ]);
  const teardown = setupDialog(dialog, {
    closeOnBackdrop,
    onClose: () => {
      teardown();
      dialog.remove();
      onClose?.();
    },
  });
  dialog.addEventListener("cancel", (event) => {
    if (cancel.disabled) event.preventDefault();
  });
  host.append(dialog);
  openDialog(dialog, { returnFocusTo: trigger });
  return {
    body, form, submit, dialog,
    showError(err) {
      error.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
      error.hidden = false;
    },
    bindSave(save) {
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        return withButtonLock(submit, async () => {
          cancel.disabled = true;
          error.hidden = true;
          try {
            await save();
          } catch (err) {
            this.showError(err);
          } finally {
            cancel.disabled = false;
          }
        });
      });
    },
  };
}

export function unitFormField(label, input) {
  return createEl("label", { className: "field" }, [createEl("span", { text: label }), input]);
}

const CONTACT_FIELDS = [
  ["occupant_display_name", "unit_card.tenant_label", "text", 200],
  ["contact_email", "unit_roles.email", "email", 254],
  ["contact_phone", "unit_roles.phone", "tel", 64],
  ["postal_address", "unit_roles.address", "text", 500],
  ["notes", "unit_roles.notes", "text", 1000],
];

export function occupancyLabel(kind) {
  return t(`unit_roles.occupancy_${kind}`);
}

export function buildUnitContacts(contacts) {
  return contacts.filter(Boolean).map((contact) => createEl("div", { className: "stack-sm" }, [
    contact.display_name && createEl("strong", { text: contact.display_name }),
    ...CONTACT_FIELDS.slice(1, 4).map(([field, label]) => contact[field] && createEl("span", {
      text: `${t(label)} · ${contact[field]}`,
    })),
    createEl("span", { text: t(`unit_roles.delivery_${contact.preferred_delivery || "print"}`) }),
  ]));
}

export async function openOccupancyModal({ host, card, trigger, onSaved }) {
  const request = new AbortController();
  const modal = mountUnitForm(host, t("unit_roles.edit_occupancy"), trigger, () => request.abort(), { closeOnBackdrop: true });
  modal.submit.disabled = true;
  const loading = createEl("div");
  renderSkeleton(loading, 1, "card");
  modal.body.append(loading);
  try {
    const periods = await fetchUnitOccupancy(card, { signal: request.signal });
    if (request.signal.aborted) return;
    const sorted = [...periods].sort((a, b) => a.valid_from.localeCompare(b.valid_from));
    const periodStart = `${card.year}-${String(card.month).padStart(2, "0")}-01`;
    const current = sorted.find((period) => period.valid_from <= periodStart
      && (!period.valid_to || period.valid_to >= periodStart));
    const pick = createEl("select", {}, [
      createEl("option", { value: "", text: t("unit_roles.new_occupancy") }),
      ...sorted.map((period) => createEl("option", {
        value: period.public_uuid,
        text: `${formatLocalizedDate(period.valid_from)} – ${period.valid_to ? formatLocalizedDate(period.valid_to) : "…"} · ${occupancyLabel(period.status)}`,
      })),
    ]);
    const fields = createEl("div", { className: "stack" });
    let collect;
    function renderFields() {
      const period = sorted.find((item) => item.public_uuid === pick.value);
      const status = createEl("select", {}, ["occupied", "vacant", "owner_occupied"].map((kind) =>
        createEl("option", { value: kind, text: occupancyLabel(kind) })));
      status.value = period?.status ?? "occupied";
      const from = createEl("input", { type: "date", required: true, value: period?.valid_from ?? periodStart });
      const to = createEl("input", { type: "date", value: period?.valid_to });
      const delivery = createEl("select", {}, ["print", "email", "messaging"].map((value) =>
        createEl("option", { value, text: t(`unit_roles.delivery_${value}`) })));
      delivery.value = period?.preferred_delivery ?? "print";
      const inputs = CONTACT_FIELDS.map(([key, label, type, max]) => ({
        key, label, input: createEl("input", { type, maxlength: max, value: period?.[key] }),
      }));
      fields.replaceChildren(
        unitFormField(t("unit_roles.occupancy"), status),
        unitFormField(t("unit_roles.from"), from),
        unitFormField(t("unit_roles.to"), to),
        ...inputs.map(({ label, input }) => unitFormField(t(label), input)),
        unitFormField(t("unit_roles.delivery"), delivery),
      );
      collect = () => ({
        status: status.value,
        valid_from: from.value,
        valid_to: to.value || null,
        preferred_delivery: delivery.value,
        ...Object.fromEntries(inputs.map(({ key, input }) => [key, input.value.trim() || null])),
      });
    }
    pick.value = current?.public_uuid ?? "";
    pick.addEventListener("change", renderFields);
    renderFields();
    modal.body.append(unitFormField(t("unit_roles.occupancy_period"), pick), fields);
    modal.submit.disabled = false;
    modal.bindSave(async () => {
      await saveUnitOccupancy(card, pick.value, collect());
      closeDialog(modal.dialog, "saved");
      onSaved();
    });
  } catch (err) {
    if (!request.signal.aborted) modal.showError(err);
  } finally {
    loading.remove();
  }
}

export function openIssueJoinCodeModal({ host, card, trigger }) {
  const modal = mountUnitForm(host, t("unit_roles.issue_code"), trigger);
  const days = createEl("input", {
    type: "text", inputmode: "numeric", pattern: "[1-9]|[1-8][0-9]|90", required: true, value: "7",
  });
  modal.body.append(unitFormField(t("unit_roles.expiry_days"), days));
  modal.submit.textContent = t("unit_roles.issue_code");
  modal.bindSave(async () => {
    const result = await issueUnitJoinCode(card, { expires_in_days: Number(days.value) });
    if (!modal.dialog.open) return;
    const code = createEl("input", { readonly: true, value: result.code });
    modal.body.append(
      unitFormField(t("unit_roles.code"), code),
      createEl("p", { text: t("unit_roles.expires_at", { date: formatLocalizedDate(result.expires_at) }) }),
    );
    days.closest("label").remove();
    modal.submit.hidden = true;
    modal.submit.type = "button";
    code.select();
    showToast(t("unit_roles.code_issued"), { variant: "success" });
  });
}
