/**
 * Koinohrista v2 — Import/Export view renderers (Vanilla ES6+).
 *
 * Pure DOM builders for the preview panel (issues, counts, editable
 * `mapping_overrides` table with Table-to-Card `data-label` cells) and the
 * native IBAN step-up `<dialog>` (zero `data-guide-id` inside the dialog).
 */

import { createEl, closeDialog, openDialog, setChildren, setupDialog } from "../core/ui_primitives.js";
import { t } from "../core/i18n.js";

/** Smart Import target entities (identifiers of the backend `FIELD_SYNONYMS`). */
export const IMPORT_ENTITIES = Object.freeze([
  "buildings",
  "apartments_owners",
  "allocation_shares",
  "leases",
  "expense_bills",
  "payments",
  "carryovers",
  "oil",
]);

/** Canonical workbook sheet identifiers accepted by `GET /api/v2/export/xlsx?sections=`. */
export const EXPORT_SECTIONS = Object.freeze([
  { value: "Κτήρια", key: "buildings" },
  { value: "Διαμερίσματα & Ιδιοκτήτες", key: "apartments_owners" },
  { value: "Προφίλ Κατανομής", key: "allocation_shares" },
  { value: "Μισθωτήρια", key: "leases" },
  { value: "Λογαριασμοί", key: "expense_bills" },
  { value: "Πληρωμές", key: "payments" },
  { value: "Μεταφορές Υπολοίπων", key: "carryovers" },
  { value: "Πετρέλαιο", key: "oil" },
]);

export const EXPORT_THEMES = Object.freeze([
  "",
  "corporate_navy",
  "emerald_clean",
  "warm_minimal",
  "high_contrast",
]);

/* ------------------------------------------------------------------ */
/* Shared small builders                                               */
/* ------------------------------------------------------------------ */

export function buildField(labelText, control, { guideId = null } = {}) {
  const attrs = { className: "form-field" };
  if (guideId) attrs["data-guide-id"] = guideId;
  return createEl("label", attrs, [
    createEl("span", { className: "form-label", text: labelText }),
    control,
  ]);
}

export function buildSelect(options, { value = "", onChange = null, id = null } = {}) {
  const attrs = { className: "form-control" };
  if (id) attrs.id = id;
  const select = createEl(
    "select",
    attrs,
    options.map((opt) => createEl("option", { value: opt.value, text: opt.label })),
  );
  select.value = value;
  if (typeof onChange === "function") {
    select.addEventListener("change", () => onChange(select.value));
  }
  return select;
}

export function formatCountdown(msRemaining) {
  const totalSeconds = Math.max(0, Math.floor(msRemaining / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}:${String(seconds).padStart(2, "0")}`;
}

/* ------------------------------------------------------------------ */
/* Issues, counts                                                      */
/* ------------------------------------------------------------------ */

function _issueItem(item) {
  const where = [
    item.row_number != null ? `#${item.row_number}` : null,
    item.column_name || null,
  ]
    .filter(Boolean)
    .join(" · ");
  return createEl("li", {}, [
    where ? createEl("strong", { text: `${where}: ` }) : null,
    createEl("span", { text: item.message || item.code || "" }),
  ]);
}

export function buildIssuesPanel(preview) {
  const all = Array.isArray(preview?.warnings) ? preview.warnings : [];
  const errors = all.filter((w) => String(w.severity).toLowerCase() === "error");
  const warnings = all.filter((w) => String(w.severity).toLowerCase() !== "error");

  if (!errors.length && !warnings.length) {
    return createEl("p", { className: "muted", text: t("import_export.no_issues") });
  }
  const blocks = [];
  if (errors.length) {
    blocks.push(
      createEl("div", { className: "alert alert-danger", role: "alert" }, [
        createEl("strong", { text: t("import_export.errors_title") }),
        createEl("ul", {}, errors.map(_issueItem)),
      ]),
    );
  }
  if (warnings.length) {
    blocks.push(
      createEl("div", { className: "alert alert-warning" }, [
        createEl("strong", { text: t("import_export.warnings_title") }),
        createEl("ul", {}, warnings.map(_issueItem)),
      ]),
    );
  }
  return createEl("div", { className: "stack-sm" }, blocks);
}

export function countErrors(preview) {
  const all = Array.isArray(preview?.warnings) ? preview.warnings : [];
  return all.filter((w) => String(w.severity).toLowerCase() === "error").length;
}

export function buildCountsSummary(preview) {
  const counts = preview?.counts || {};
  const total = Object.values(counts).reduce((acc, n) => acc + (Number(n) || 0), 0);
  return createEl("div", { className: "stack-sm" }, [
    createEl("p", {
      className: "view-subtitle",
      text: t("import_export.preview_summary", { count: total }),
    }),
    createEl(
      "ul",
      { className: "inline-list" },
      Object.entries(counts)
        .filter(([, n]) => Number(n) > 0)
        .map(([entity, n]) => createEl("li", { className: "badge badge-neutral", text: `${entity}: ${n}` })),
    ),
  ]);
}

/* ------------------------------------------------------------------ */
/* Mapping overrides (Smart mode)                                      */
/* ------------------------------------------------------------------ */

/**
 * Build the editable mapping table. `overrides` is mutated in place:
 * `{ sheets: { [sheetName]: { target_entity?, is_ignored?, columns?: {[header]: field|null} } } }`.
 */
export function buildMappingEditor(preview, overrides) {
  const sheets = Array.isArray(preview?.sheet_previews) ? preview.sheet_previews : [];
  if (!sheets.length) return createEl("p", { className: "muted", text: t("import_export.no_issues") });
  overrides.sheets = overrides.sheets || {};

  const sections = sheets.map((sheet) => {
    const name = sheet.source_sheet_name;
    const entry = (overrides.sheets[name] = overrides.sheets[name] || {});
    const currentEntity = entry.is_ignored ? "" : entry.target_entity ?? sheet.target_entity ?? "";
    const columnsOverride = (entry.columns = entry.columns || {});

    const known = [
      ...new Set(
        (sheet.column_mappings || []).map((c) => c.target_field).filter((f) => typeof f === "string" && f),
      ),
    ];
    const fieldOptions = [
      { value: "", label: t("import_export.mapping_ignore") },
      ...known.map((f) => ({ value: f, label: f })),
    ];

    const entitySelect = buildSelect(
      [
        { value: "", label: t("import_export.mapping_ignore") },
        ...IMPORT_ENTITIES.map((e) => ({ value: e, label: t(`import_export.entity_${e}`) })),
      ],
      {
        value: currentEntity,
        onChange: (val) => {
          if (!val) {
            entry.is_ignored = true;
            delete entry.target_entity;
          } else {
            entry.is_ignored = false;
            entry.target_entity = val;
          }
        },
      },
    );

    const rows = (sheet.column_mappings || []).map((col) => {
      const header = col.source_header;
      const selected = Object.hasOwn(columnsOverride, header)
        ? columnsOverride[header] ?? ""
        : col.is_ignored
          ? ""
          : col.target_field ?? "";
      const select = buildSelect(fieldOptions, {
        value: selected,
        onChange: (val) => {
          columnsOverride[header] = val || null;
        },
      });
      return createEl("tr", {}, [
        createEl("td", { "data-label": t("import_export.mapping_col_source"), text: header }),
        createEl("td", { "data-label": t("import_export.mapping_col_target") }, [select]),
      ]);
    });

    return createEl("details", { className: "card", open: true }, [
      createEl("summary", { text: t("import_export.mapping_sheet_title", { name }) }),
      buildField(t("import_export.mapping_sheet_entity"), entitySelect),
      rows.length
        ? createEl("table", { className: "responsive-table" }, [
            createEl("thead", {}, [
              createEl("tr", {}, [
                createEl("th", { text: t("import_export.mapping_col_source") }),
                createEl("th", { text: t("import_export.mapping_col_target") }),
              ]),
            ]),
            createEl("tbody", {}, rows),
          ])
        : null,
    ]);
  });

  return createEl("div", { className: "stack-sm" }, sections);
}

/* ------------------------------------------------------------------ */
/* IBAN step-up <dialog>                                               */
/* ------------------------------------------------------------------ */

/**
 * Open the native step-up dialog. Resolves to `{ totpCode, currentPassword }`
 * or `null` when cancelled. Zero `data-guide-id` inside the dialog.
 */
export function openStepUpDialog(host, { requiresTotp = false } = {}) {
  return new Promise((resolve) => {
    const input = createEl("input", {
      className: "form-control",
      id: "import-stepup-input",
      required: true,
      autocomplete: requiresTotp ? "one-time-code" : "current-password",
      ...(requiresTotp
        ? { type: "text", inputmode: "numeric", maxlength: "8", pattern: "[0-9]*" }
        : { type: "password" }),
    });
    const form = createEl("form", { method: "dialog", className: "stack-sm" }, [
      createEl("p", { className: "muted", text: t("import_export.stepup_desc") }),
      buildField(
        requiresTotp ? t("import_export.stepup_totp_label") : t("import_export.stepup_password_label"),
        input,
      ),
      createEl("div", { className: "dialog-footer" }, [
        createEl("button", {
          type: "button",
          className: "btn btn-secondary",
          "data-dialog-close": true,
          text: t("actions.cancel"),
        }),
        createEl("button", { type: "submit", className: "btn btn-primary", text: t("import_export.stepup_confirm") }),
      ]),
    ]);
    const dialog = createEl("dialog", { className: "dialog" }, [
      createEl("div", { className: "dialog-header" }, [
        createEl("h2", { className: "dialog-title", text: t("import_export.stepup_title") }),
      ]),
      createEl("div", { className: "dialog-body" }, [form]),
    ]);

    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      dialog.remove();
      resolve(value);
    };

    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const value = input.value.trim();
      if (!value) return;
      finish(requiresTotp ? { totpCode: value, currentPassword: null } : { totpCode: null, currentPassword: value });
      closeDialog(dialog, "confirm");
    });
    dialog.addEventListener("close", () => finish(null));

    setChildren(host, [dialog]);
    setupDialog(dialog);
    openDialog(dialog);
  });
}
