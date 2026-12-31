/**
 * Koinohrista v2 — Import/Export view renderers (Vanilla ES6+).
 *
 * Pure DOM builders for the preview panel (issues, counts, editable
 * `mapping_overrides` table with Table-to-Card `data-label` cells) and the
 * native IBAN step-up `<dialog>` (zero `data-guide-id` inside the dialog).
 */

import { createEl, closeDialog, openDialog, setChildren, setupDialog } from "../core/ui_primitives.js";
import { t } from "../core/i18n.js";

const EXPORT_THEMES = Object.freeze([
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

export function buildScopeSelect(scopes, value, onChange) {
  return buildSelect(scopes.map((scope) => ({
    value: scope,
    label: t(`import_export.export_scope_${scope}`),
  })), { value, onChange });
}

export function formatCountdown(msRemaining) {
  const totalSeconds = Math.max(0, Math.floor(msRemaining / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}:${String(seconds).padStart(2, "0")}`;
}

export function buildImportForm({ state, scopes, strategies, fileInput, previewBtn, showOwnerUsers, onChange }) {
  const scopeControl = buildScopeSelect(scopes, state.importScope, (scope) => onChange("importScope", scope));
  const modeSelect = buildSelect([
    { value: "standard", label: t("import_export.import_mode_standard") },
    { value: "smart", label: t("import_export.import_mode_smart") },
  ], { value: state.mode, onChange: (value) => onChange("mode", value) });
  const strategySelect = buildSelect(strategies.map((strategy) => ({
    value: strategy,
    label: t(strategy === "replace_scope" ? "import_export.import_strategy_replace" : "import_export.import_strategy_merge"),
  })), { value: state.strategy, onChange: (value) => onChange("strategy", value) });

  const addressInput = createEl("input", { type: "text", className: "form-control", maxlength: "255" });
  addressInput.value = state.defaultAddress;
  addressInput.addEventListener("input", () => onChange("defaultAddress", addressInput.value));

  const ownerUsers = createEl("input", { type: "checkbox", "aria-describedby": "import-owner-users-help" });
  ownerUsers.checked = state.createOwnerUsers;
  ownerUsers.addEventListener("change", () => onChange("createOwnerUsers", ownerUsers.checked));
  return [
    buildField(t("import_export.import_file_label"), fileInput),
    buildField(t("import_export.export_scope_label"), scopeControl),
    createEl("div", { className: "form-grid-2" }, [
      buildField(t("import_export.import_mode_label"), modeSelect),
      buildField(t("import_export.import_strategy_label"), strategySelect),
    ]),
    state.mode === "smart" ? buildField(t("import_export.import_default_address_label"), addressInput) : null,
    showOwnerUsers ? createEl("div", { className: "stack-sm" }, [
      createEl("label", { className: "cluster" }, [
        ownerUsers, createEl("span", { text: t("import_export.create_owner_users") }),
      ]),
      createEl("p", { id: "import-owner-users-help", className: "muted", text: t("import_export.create_owner_users_help") }),
    ]) : null,
    createEl("div", { className: "cluster" }, [previewBtn]),
  ];
}

function buildSectionPicker(sections, selected, onChange) {
  const toggleAll = createEl("input", { type: "checkbox" });
  const boxes = sections.map((section) => {
    const box = createEl("input", { type: "checkbox", value: section });
    box.checked = selected.has(section);
    box.addEventListener("change", updateSelection);
    return box;
  });

  function updateSelection() {
    const checked = boxes.filter((box) => box.checked).map((box) => box.value);
    toggleAll.checked = checked.length === boxes.length;
    toggleAll.indeterminate = checked.length > 0 && !toggleAll.checked;
    onChange(new Set(checked));
  }
  toggleAll.checked = selected.size === sections.length;
  toggleAll.indeterminate = selected.size > 0 && !toggleAll.checked;
  toggleAll.addEventListener("change", () => {
    for (const box of boxes) box.checked = toggleAll.checked;
    updateSelection();
  });

  return createEl("fieldset", { className: "stack-sm" }, [
    createEl("legend", { text: t("import_export.export_sections_label") }),
    createEl("label", { className: "checkbox-row" }, [
      toggleAll,
      createEl("span", { text: t("import_export.export_select_all") }),
    ]),
    ...boxes.map((box) => createEl("label", { className: "checkbox-row" }, [
      box,
      createEl("span", { text: t(`import_export.entity_${box.value}`) }),
    ])),
  ]);
}

export function buildExportControls({ scopes, scope, theme, sections, selected, period, onScope, onTheme, onSections, onPeriod, onDownload }) {
  const scopeControl = buildScopeSelect(scopes, scope, onScope);
  scopeControl.setAttribute("data-export-scope", "");
  const themeControl = buildSelect(EXPORT_THEMES.map((value) => ({
    value, label: t(`import_export.export_theme_${value || "default"}`),
  })), { value: theme, onChange: onTheme });
  const periodBox = createEl("input", { type: "checkbox", checked: period.enabled });
  periodBox.addEventListener("change", () => onPeriod(periodBox.checked));
  const download = createEl("button", {
    type: "button", className: "btn btn-primary", "data-guide-id": "import-export-download",
    text: t("import_export.export_download"), disabled: !selected.size,
  });
  download.addEventListener("click", () => void onDownload(download));

  return [
    createEl("p", { className: "muted", text: t("import_export.export_always_available") }),
    createEl("div", { className: "form-grid-2" }, [
      buildField(t("import_export.export_theme_label"), themeControl),
      buildField(t("import_export.export_scope_label"), scopeControl),
    ]),
    buildSectionPicker(sections, selected, (selection) => {
      onSections(selection);
      download.disabled = !selection.size;
    }),
    createEl("label", { className: "checkbox-row" }, [
      periodBox,
      createEl("span", { text: t("import_export.export_period_label") + " (" + period.label + ")" }),
    ]),
    createEl("div", { className: "cluster" }, [download]),
  ];
}

export function buildDoorbellsControls(onDownload) {
  const description = createEl("p", { className: "muted", text: t("import_export.doorbells_desc") });
  if (!onDownload) {
    return [description, createEl("p", { className: "muted", text: t("import_export.doorbells_empty") })];
  }

  const button = createEl("button", {
    type: "button",
    className: "btn btn-secondary",
    "data-guide-id": "import-export-doorbells-btn",
    text: t("import_export.doorbells_download"),
  });
  button.addEventListener("click", () => void onDownload(button));
  return [description, button];
}

/* ------------------------------------------------------------------ */
/* Issues, counts                                                      */
/* ------------------------------------------------------------------ */

function _issueItem(item) {
  const messageKeys = {
    iban_confirmation_required: "import_export.stepup_desc",
    building_scope_mismatch: "import_export.building_scope_mismatch",
    ledger_replace_requires_org_admin: "import_export.ledger_replace_requires_org_admin",
  };
  const where = [
    item.sheet_name,
    item.row_number != null ? t("import_export.issue_row", { row: item.row_number }) : null,
    item.column_name || null,
  ]
    .filter(Boolean)
    .join(" · ");
  return createEl("li", {}, [
    where ? createEl("div", { className: "form-label", text: where }) : null,
    createEl("span", {
      text: Object.hasOwn(messageKeys, item.code)
        ? t(messageKeys[item.code])
        : item.message || t("errors.validation_error"),
    }),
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
        .map(([entity, n]) => createEl("li", {
          className: "badge badge-neutral",
          text: t("import_export.preview_entity_count", { entity: t(`import_export.entity_${entity}`), count: n }),
        })),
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
export function buildMappingEditor(preview, overrides, entities, onChange) {
  const sheets = Array.isArray(preview?.sheet_previews) ? preview.sheet_previews : [];
  if (!sheets.length) return createEl("p", { className: "muted", text: t("import_export.no_issues") });
  const sections = sheets.map((sheet) => {
    const name = sheet.source_sheet_name;
    const entry = overrides.sheets[name] ?? { columns: Object.create(null) };
    const currentEntity = entry.is_ignored ? "" : entry.target_entity ?? sheet.target_entity ?? "";
    const columnsOverride = entry.columns;
    const hasAllowedEntity = entities.includes(currentEntity);
    function saveChange() {
      overrides.sheets[name] = entry;
      onChange();
    }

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
        ...(currentEntity && !hasAllowedEntity
          ? [{ value: currentEntity, label: t("import_export.mapping_unavailable") }]
          : []),
        { value: "", label: t("import_export.mapping_ignore") },
        ...entities.map((e) => ({ value: e, label: t(`import_export.entity_${e}`) })),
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
          saveChange();
        },
      },
    );
    if (currentEntity && !hasAllowedEntity) entitySelect.selectedOptions[0].disabled = true;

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
          saveChange();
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
        ? createEl("table", { className: "data-table" }, [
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

function _readAuthHeaders() {
  const headers = {};
  try {
    const token =
      globalThis.localStorage?.getItem("koinohrista_access_token") ||
      globalThis.localStorage?.getItem("access_token") ||
      globalThis.sessionStorage?.getItem("koinohrista_access_token") ||
      globalThis.sessionStorage?.getItem("access_token");
    if (token) headers.Authorization = `Bearer ${token}`;
  } catch {
    /* ignore storage restrictions */
  }
  return headers;
}

export async function downloadAuthenticatedBlob(url, fallbackFilename, { openInTab = false } = {}) {
  const res = await globalThis.fetch(url, {
    method: "GET",
    credentials: "same-origin",
    headers: _readAuthHeaders(),
  });
  if (!res.ok) {
    let detail = "";
    try {
      const data = await res.json();
      detail = data?.detail || "";
    } catch {
      /* non-JSON error body */
    }
    throw new Error(detail || `HTTP ${res.status}`);
  }
  const blob = await res.blob();
  const blobUrl = URL.createObjectURL(blob);
  if (openInTab) {
    globalThis.window?.open(blobUrl, "_blank", "noopener");
    globalThis.setTimeout(() => URL.revokeObjectURL(blobUrl), 60_000);
    return;
  }
  const disp = res.headers.get("Content-Disposition") || "";
  const match = /filename="?([^";]+)"?/i.exec(disp);
  const filename = match?.[1] || fallbackFilename;
  const link = createEl("a", { href: blobUrl, download: filename, style: { display: "none" } });
  document.body.appendChild(link);
  link.click();
  link.remove();
  globalThis.setTimeout(() => URL.revokeObjectURL(blobUrl), 10_000);
}
