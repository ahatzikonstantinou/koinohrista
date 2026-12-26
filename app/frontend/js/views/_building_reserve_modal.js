import {
  ApiError,
  createReserveFundEntry,
  updateReserveFundEntry,
  withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatDecimalDisplay, parseDecimalInput } from "../utils.js";

const ENTRY_TYPES = ["contribution", "withdrawal", "offset_recovery", "replenishment"];
const PARTY_TYPES = ["building", "owner", "tenant"];

function todayIso() {
  return new Date().toISOString().slice(0, 10);
}

function optionList(values, keyPrefix) {
  return values.map((value) => createEl("option", {
    value,
    text: t(`${keyPrefix}_${value}`),
  }));
}

function createInfoIconSvg() {
  const svgNs = ["http:", "", "www.w3.org", "2000", "svg"].join("/");
  const svg = document.createElementNS(svgNs, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2.25");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");

  const circle = document.createElementNS(svgNs, "circle");
  circle.setAttribute("cx", "12");
  circle.setAttribute("cy", "12");
  circle.setAttribute("r", "10");

  const line = document.createElementNS(svgNs, "line");
  line.setAttribute("x1", "12");
  line.setAttribute("y1", "16");
  line.setAttribute("x2", "12");
  line.setAttribute("y2", "12");

  const dot = document.createElementNS(svgNs, "line");
  dot.setAttribute("x1", "12");
  dot.setAttribute("y1", "8");
  dot.setAttribute("x2", "12.01");
  dot.setAttribute("y2", "8");

  svg.append(circle, line, dot);
  return svg;
}

function createFieldHelp({ popoverId, labelFor, labelKey, ariaKey, titleKey, summaryKey, items, noteKey = null }) {
  const titleId = `${popoverId}-title`;
  const helpBtn = createEl(
    "button",
    {
      type: "button",
      className: "field-help-btn",
      popovertarget: popoverId,
      "aria-label": t(ariaKey),
      title: t(ariaKey),
    },
    [createInfoIconSvg()],
  );
  const closePopoverBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    popovertarget: popoverId,
    popovertargetaction: "hide",
    "aria-label": t("actions.close"),
    text: "×",
  });
  const popoverEl = createEl(
    "div",
    {
      id: popoverId,
      className: "field-help-popover",
      popover: "auto",
      role: "dialog",
      "aria-labelledby": titleId,
    },
    [
      createEl("div", { className: "stack" }, [
        createEl("div", { className: "field-help-header" }, [
          createEl("h3", { id: titleId, text: t(titleKey) }),
          closePopoverBtn,
        ]),
        createEl("p", { className: "text-secondary", text: t(summaryKey) }),
        createEl(
          "ul",
          { className: "field-help-list" },
          items.map(([nameKey, descKey]) => createEl("li", {}, [
            createEl("strong", { text: `${t(nameKey)}: ` }),
            t(descKey),
          ])),
        ),
        noteKey ? createEl("p", { className: "field-help-note", text: t(noteKey) }) : null,
      ]),
    ],
  );
  const labelRow = createEl("div", { className: "field-label-row" }, [
    createEl("label", { for: labelFor, text: t(labelKey) }),
    helpBtn,
  ]);
  return { labelRow, popoverEl };
}

export function createReserveFundEntryDialog({ dialogHost, buildingUuid, onSaved }) {
  const titleEl = createEl("h2", { id: "reserve-fund-entry-modal-title" });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const warningEl = createEl("div", {
    className: "alert alert-warning",
    role: "alert",
    text: t("reserve_fund.manual_override_warning"),
  });
  const dateInput = createEl("input", { id: "reserve-fund-entry-date", type: "date", required: true });
  const typeInput = createEl("select", { id: "reserve-fund-entry-type" }, optionList(ENTRY_TYPES, "reserve_fund.entry_type"));
  const partyInput = createEl("select", { id: "reserve-fund-party-type" }, optionList(PARTY_TYPES, "reserve_fund.party_type"));
  const amountInput = createEl("input", { id: "reserve-fund-entry-amount", type: "text", inputmode: "decimal", required: true });
  const descriptionInput = createEl("input", { id: "reserve-fund-entry-description", type: "text", maxlength: "500" });
  const notesInput = createEl("textarea", { id: "reserve-fund-entry-notes", rows: 2, maxlength: "1000" });
  const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary" });
  let editingEntry = null;

  const field = (labelKey, input) => createEl("div", { className: "field" }, [
    createEl("label", { for: input.id, text: t(labelKey) }),
    input,
  ]);
  const entryTypeHelp = createFieldHelp({
    popoverId: "reserve-entry-type-help-popover",
    labelFor: typeInput.id,
    labelKey: "reserve_fund.entry_type_label",
    ariaKey: "reserve_fund.entry_type_help_aria",
    titleKey: "reserve_fund.entry_type_help_title",
    summaryKey: "reserve_fund.entry_type_help_summary",
    items: [
      ["reserve_fund.entry_type_contribution", "reserve_fund.entry_type_help_contribution"],
      ["reserve_fund.entry_type_withdrawal", "reserve_fund.entry_type_help_withdrawal"],
      ["reserve_fund.entry_type_offset_recovery", "reserve_fund.entry_type_help_offset_recovery"],
      ["reserve_fund.entry_type_replenishment", "reserve_fund.entry_type_help_replenishment"],
    ],
    noteKey: "reserve_fund.entry_type_help_auto",
  });
  const partyTypeHelp = createFieldHelp({
    popoverId: "reserve-party-type-help-popover",
    labelFor: partyInput.id,
    labelKey: "reserve_fund.party_type_label",
    ariaKey: "reserve_fund.party_type_help_aria",
    titleKey: "reserve_fund.party_type_help_title",
    summaryKey: "reserve_fund.party_type_help_summary",
    items: [
      ["reserve_fund.party_type_building", "reserve_fund.party_type_help_building"],
      ["reserve_fund.party_type_owner", "reserve_fund.party_type_help_owner"],
      ["reserve_fund.party_type_tenant", "reserve_fund.party_type_help_tenant"],
    ],
  });
  const formEl = createEl("form", { id: "reserve-fund-entry-form", novalidate: true }, [
    createEl("div", { className: "dialog-body stack" }, [
      errorEl,
      warningEl,
      createEl("div", { className: "form-grid-2" }, [
        field("reserve_fund.entry_date_label", dateInput),
        createEl("div", { className: "field" }, [entryTypeHelp.labelRow, typeInput]),
        createEl("div", { className: "field" }, [partyTypeHelp.labelRow, partyInput]),
        field("reserve_fund.amount_label", amountInput),
      ]),
      field("reserve_fund.description_label", descriptionInput),
      field("reserve_fund.notes_label", notesInput),
    ]),
    createEl("div", { className: "dialog-footer" }, [
      createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }),
      saveBtn,
    ]),
  ]);
  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id: "reserve-fund-entry-modal", "aria-labelledby": titleEl.id }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      formEl,
      entryTypeHelp.popoverEl,
      partyTypeHelp.popoverEl,
    ])
  );
  dialogHost.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });

  formEl.addEventListener("submit", async (event) => {
    event.preventDefault();
    errorEl.hidden = true;
    const amount = parseDecimalInput(amountInput.value.trim());
    if (!dateInput.value || amount === null || Number(amount) <= 0) {
      errorEl.textContent = t("reserve_fund.validation_required");
      errorEl.hidden = false;
      return;
    }
    await withButtonLock(saveBtn, async () => {
      try {
        const payload = {
          entry_date: dateInput.value,
          entry_type: typeInput.value,
          party_type: partyInput.value,
          amount,
          description: descriptionInput.value.trim(),
          notes: notesInput.value.trim() || null,
          manual_override: true,
        };
        const saved = editingEntry
          ? await updateReserveFundEntry(buildingUuid, editingEntry.public_uuid, {
            ...payload,
            force_manual_override: true,
          })
          : await createReserveFundEntry(buildingUuid, payload);
        closeDialog(dialogEl, "saved");
        showToast(t(editingEntry ? "reserve_fund.updated_toast" : "reserve_fund.created_toast"), { variant: "success" });
        await onSaved?.(saved);
      } catch (err) {
        errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errorEl.hidden = false;
      }
    });
  });

  return {
    open(entry = null) {
      editingEntry = entry;
      const lang = getLanguage();
      titleEl.textContent = t(entry ? "reserve_fund.edit_title" : "reserve_fund.create_title");
      saveBtn.textContent = t("actions.save");
      dateInput.value = entry?.entry_date || todayIso();
      typeInput.value = entry?.entry_type || "contribution";
      partyInput.value = entry?.party_type || "building";
      amountInput.value = entry?.amount != null ? formatDecimalDisplay(entry.amount, lang, { minimumFractionDigits: 2 }) : "";
      descriptionInput.value = entry?.description || "";
      notesInput.value = entry?.notes || "";
      errorEl.hidden = true;
      openDialog(dialogEl);
    },
    destroy() {
      teardown();
      dialogEl.remove();
    },
  };
}
