import { t } from "../core/i18n.js";
import { createEl } from "../core/ui_primitives.js";
import { parseDecimalInput } from "../utils.js";

export function createManualExpenseFields({ apartments, currency, initialAmounts, buildSelect, fieldGroup }) {
  const manualRows = createEl("div", { className: "stack-sm" });
  const addManualRowButton = createEl("button", {
    type: "button", className: "btn btn-secondary btn-sm", text: t("expenses.add_allocation_apartment"),
    onClick: () => addManualRow(),
  });
  const manualSection = createEl("fieldset", { className: "stack-sm", hidden: true, disabled: true }, [
    createEl("legend", { text: t("expenses.manual_allocation") }),
    createEl("p", { className: "field-hint", text: t("expenses.manual_allocation_hint") }),
    manualRows, addManualRowButton,
  ]);
  function addManualRow(uuid = "", value = "") {
    const apartment = buildSelect([
      { value: "", label: t("expenses.choose_apartment") },
      ...apartments.map((apt) => ({ value: apt.public_uuid, label: apt.name })),
    ], uuid);
    apartment.required = true;
    apartment.name = "manual_apartment";
    const amount = createEl("input", {
      type: "text", name: "manual_amount", className: "input num", inputmode: "decimal",
      "data-currency": currency, required: true, value,
    });
    const row = createEl("div", { className: "cluster", "data-manual-allocation": true }, [
      fieldGroup(t("leases.apartment_label"), apartment),
      fieldGroup(t("expenses.field_amount"), amount),
      createEl("button", {
        type: "button", className: "btn btn-ghost btn-sm", text: t("actions.delete"),
        onClick: () => {
          row.remove();
          addManualRowButton.disabled = false;
        },
      }),
    ]);
    manualRows.append(row);
    addManualRowButton.disabled = manualRows.childElementCount >= Math.min(50, apartments.length);
  }
  for (const [uuid, amount] of Object.entries(initialAmounts ?? {})) addManualRow(uuid, amount);

  return {
    section: manualSection,
    setActive(active) {
      manualSection.hidden = manualSection.disabled = !active;
      if (active && !manualRows.childElementCount) {
        addManualRow();
        addManualRow();
      }
    },
    read() {
      const amounts = new Map();
      for (const row of manualRows.children) {
        const uuid = row.querySelector('[name="manual_apartment"]').value;
        const amount = parseDecimalInput(row.querySelector('[name="manual_amount"]').value);
        if (!uuid || amounts.has(uuid) || amount === null || Number(amount) <= 0) return null;
        amounts.set(uuid, amount);
      }
      return amounts.size >= 2 ? Object.fromEntries(amounts) : null;
    },
  };
}
