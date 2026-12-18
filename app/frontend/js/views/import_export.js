/**
 * Koinohrista v2 — Import / Export & Doorbells PDF view (Vanilla ES6+).
 *
 * - Excel export (`GET /api/v2/export/xlsx`) stays available in every SaaS state.
 * - Standard/Smart import: preview -> editable `mapping_overrides` -> 10' TTL
 *   countdown -> optional IBAN step-up `<dialog>` -> atomic commit.
 * - Doorbells PDF card (`GET /api/v2/buildings/{uuid}/pdf/doorbells`).
 */

import { buildDoorbellsPdfUrl, buildExportXlsxUrl, commitImportWorkbook, previewImportWorkbook, withButtonLock } from "../core/api.js";
import { getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createEl, setChildren, showToast } from "../core/ui_primitives.js";
import {
  EXPORT_SECTIONS,
  EXPORT_THEMES,
  buildCountsSummary,
  buildField,
  buildIssuesPanel,
  buildMappingEditor,
  buildSelect,
  countErrors,
  formatCountdown,
  openStepUpDialog,
} from "./_import_export_renderers.js";

const _i18nTitles = [];

function _i18nEl(tag, className, key) {
  const node = createEl(tag, { className, text: t(key) });
  _i18nTitles.push([node, key]);
  return node;
}

function _card(guideId, titleKey, children) {
  return createEl("section", { className: "card stack-md", "data-guide-id": guideId }, [
    _i18nEl("h2", "section-title", titleKey),
    ...children,
  ]);
}

function _errMessage(err) {
  return err?.message || t("errors.unknown_error");
}

export async function mount({ root, store }) {
  _i18nTitles.length = 0;
  const state = {
    activeTab: "export",
    scope: "organization",
    theme: "",
    sections: new Set(),
    usePeriod: false,
    file: null,
    mode: "standard",
    strategy: "append_upsert",
    defaultAddress: "",
    preview: null,
    overrides: { sheets: {} },
    deadline: 0,
    expired: false,
  };
  let unmounted = false;
  let timerId = null;
  const dialogHost = createEl("div", {});

  /* ---------------- Export card ---------------- */
  const exportCard = createEl("div", { className: "stack-md" });
  const exportHost = _card("import-export-export", "import_export.export_title", [exportCard]);

  function renderExport() {
    const s = store.getState();
    const hasBuilding = Boolean(s.buildingUuid);
    if (!hasBuilding) state.scope = "organization";

    const themeSelect = buildSelect(
      EXPORT_THEMES.map((v) => ({
        value: v,
        label: t(`import_export.export_theme_${v || "default"}`),
      })),
      { value: state.theme, onChange: (v) => { state.theme = v; renderExport(); } },
    );
    const scopeSelect = buildSelect(
      [
        { value: "organization", label: t("import_export.export_scope_organization") },
        ...(hasBuilding ? [{ value: "building", label: t("import_export.export_scope_building") }] : []),
      ],
      { value: state.scope, onChange: (v) => { state.scope = v; renderExport(); } },
    );
    const sectionChecks = EXPORT_SECTIONS.map((sec) => {
      const box = createEl("input", { type: "checkbox", value: sec.value });
      box.checked = state.sections.has(sec.value);
      box.addEventListener("change", () => {
        if (box.checked) state.sections.add(sec.value);
        else state.sections.delete(sec.value);
        renderExport();
      });
      return createEl("label", { className: "checkbox-row" }, [
        box,
        createEl("span", { text: t(`import_export.entity_${sec.key}`) }),
      ]);
    });
    const periodBox = createEl("input", { type: "checkbox" });
    periodBox.checked = state.usePeriod;
    periodBox.addEventListener("change", () => { state.usePeriod = periodBox.checked; renderExport(); });

    const href = buildExportXlsxUrl({
      theme: state.theme || null,
      buildingUuid: state.scope === "building" ? s.buildingUuid : null,
      sections: state.sections.size ? [...state.sections] : null,
      year: state.usePeriod ? s.year : null,
      month: state.usePeriod ? s.month : null,
    });

    setChildren(exportCard, [
      createEl("p", { className: "muted", text: t("import_export.export_always_available") }),
      createEl("div", { className: "form-grid-2" }, [
        buildField(t("import_export.export_theme_label"), themeSelect),
        buildField(t("import_export.export_scope_label"), scopeSelect),
      ]),
      createEl("fieldset", { className: "stack-sm" }, [
        createEl("legend", { text: t("import_export.export_sections_label") }),
        ...sectionChecks,
      ]),
      createEl("label", { className: "checkbox-row" }, [
        periodBox,
        createEl("span", {
          text: t("import_export.export_period_label") + " (" + String(s.month).padStart(2, "0") + "/" + s.year + ")",
        }),
      ]),
      createEl("div", { className: "cluster" }, [
        createEl("a", {
          className: "btn btn-primary",
          href,
          download: "",
          "data-guide-id": "import-export-download",
          text: t("import_export.export_download"),
        }),
      ]),
    ]);
  }

  /* ---------------- Import card ---------------- */
  const importForm = createEl("div", { className: "stack-md" });
  const previewHost = createEl("div", { className: "stack-md" });
  const importHost = _card("import-export-import", "import_export.import_title", [importForm, previewHost]);

  function renderImportForm() {
    const fileInput = createEl("input", {
      type: "file",
      className: "form-control",
      accept: ".xlsx,.ods,.xls",
      "data-guide-id": "import-export-file",
    });
    fileInput.addEventListener("change", () => { state.file = fileInput.files?.[0] || null; });

    const modeSelect = buildSelect(
      [
        { value: "standard", label: t("import_export.import_mode_standard") },
        { value: "smart", label: t("import_export.import_mode_smart") },
      ],
      { value: state.mode, onChange: (v) => { state.mode = v; } },
    );
    const strategySelect = buildSelect(
      [
        { value: "append_upsert", label: t("import_export.import_strategy_merge") },
        { value: "replace_scope", label: t("import_export.import_strategy_replace") },
      ],
      { value: state.strategy, onChange: (v) => { state.strategy = v; } },
    );
    const addressInput = createEl("input", { type: "text", className: "form-control", maxlength: "255" });
    addressInput.value = state.defaultAddress;
    addressInput.addEventListener("input", () => { state.defaultAddress = addressInput.value; });

    const previewBtn = createEl("button", {
      type: "button",
      className: "btn btn-primary",
      "data-guide-id": "import-export-preview-btn",
      text: t("import_export.import_preview_btn"),
    });
    previewBtn.addEventListener("click", () => {
      state.overrides = { sheets: {} };
      void withButtonLock(previewBtn, runPreview);
    });

    setChildren(importForm, [
      buildField(t("import_export.import_file_label"), fileInput),
      createEl("div", { className: "form-grid-2" }, [
        buildField(t("import_export.import_mode_label"), modeSelect),
        buildField(t("import_export.import_strategy_label"), strategySelect),
      ]),
      buildField(t("import_export.import_default_address_label"), addressInput),
      createEl("div", { className: "cluster" }, [previewBtn]),
    ]);

  }

  async function runPreview() {
    if (!state.file) {
      showToast(t("import_export.import_no_file"), { variant: "warning" });
      return;
    }
    const fd = new FormData();
    fd.append("file", state.file);
    fd.append("mode", state.mode);
    fd.append("import_strategy", state.strategy);
    const buildingUuid = store.getState().buildingUuid;
    if (buildingUuid) fd.append("building_uuid", buildingUuid);
    if (state.defaultAddress.trim()) fd.append("default_building_address", state.defaultAddress.trim());
    const hasOverrides = state.mode === "smart" && Object.keys(state.overrides.sheets || {}).length > 0;
    if (hasOverrides) fd.append("mapping_overrides", JSON.stringify(state.overrides));
    try {
      const preview = await previewImportWorkbook(fd);
      if (unmounted) return;
      state.preview = preview;
      state.expired = false;
      const expires = Date.parse(preview?.expires_at || "");
      state.deadline = Number.isFinite(expires) ? expires : Date.now() + 10 * 60 * 1000;
      renderPreview();
      startTimer();
    } catch (err) {
      if (!unmounted) showToast(_errMessage(err), { variant: "error" });
    }
  }

  /* ---------------- Preview + commit ---------------- */
  let countdownEl = null;
  let commitBtn = null;

  function tick() {
    if (!countdownEl) return;
    const remaining = state.deadline - Date.now();
    if (remaining <= 0) {
      state.expired = true;
      countdownEl.textContent = t("import_export.ttl_expired");
      countdownEl.className = "alert alert-warning";
      if (commitBtn) commitBtn.disabled = true;
      stopTimer();
      return;
    }
    countdownEl.textContent = t("import_export.ttl_countdown", { time: formatCountdown(remaining) });
  }
  function startTimer() {
    stopTimer();
    tick();
    timerId = globalThis.setInterval(tick, 1000);
  }
  function stopTimer() {
    if (timerId !== null) globalThis.clearInterval(timerId);
    timerId = null;
  }

  function renderPreview() {
    const preview = state.preview;
    if (!preview) {
      setChildren(previewHost, []);
      return;
    }
    const blocked = countErrors(preview) > 0;
    countdownEl = createEl("p", { className: "badge badge-info", "data-guide-id": "import-export-ttl" });

    commitBtn = createEl("button", {
      type: "button",
      className: "btn btn-primary",
      "data-guide-id": "import-export-commit-btn",
      text: t("import_export.commit_btn"),
      disabled: blocked,
    });
    commitBtn.addEventListener("click", () => void withButtonLock(commitBtn, runCommit));

    const children = [
      createEl("h3", { className: "section-title", text: t("import_export.preview_title") }),
      countdownEl,
      buildCountsSummary(preview),
      commitBtn,
      ...(blocked ? [createEl("p", { className: "muted", text: t("import_export.commit_blocked") })] : []),
      buildIssuesPanel(preview),
    ];

    if (state.mode === "smart") {
      const recomputeBtn = createEl("button", {
        type: "button",
        className: "btn btn-secondary",
        "data-guide-id": "import-export-recompute",
        text: t("import_export.mapping_recompute"),
      });
      recomputeBtn.addEventListener("click", () => void withButtonLock(recomputeBtn, runPreview));
      children.push(
        createEl("div", { "data-guide-id": "import-export-mapping" }, [
          createEl("h3", { className: "section-title", text: t("import_export.mapping_title") }),
          buildMappingEditor(preview, state.overrides),
          recomputeBtn,
        ]),
      );
    }

    setChildren(previewHost, children);
  }

  async function runCommit() {
    const preview = state.preview;
    if (!preview || state.expired || countErrors(preview) > 0) return;
    let stepUp = { totpCode: null, currentPassword: null };
    if (preview.iban_change_detected) {
      stepUp = await openStepUpDialog(dialogHost, { requiresTotp: Boolean(preview.requires_totp) });
      if (!stepUp) return;
    }
    try {
      await commitImportWorkbook({
        previewToken: preview.preview_token,
        mode: state.mode,
        importStrategy: state.strategy,
        buildingUuid: store.getState().buildingUuid || null,
        defaultBuildingAddress: state.defaultAddress.trim() || null,
        totpCode: stepUp.totpCode,
        currentPassword: stepUp.currentPassword,
      });
      globalThis.window?.dispatchEvent(
        new CustomEvent("buildingContextRefreshRequested", {
          detail: { buildingUuid: store.getState().buildingUuid || null },
        }),
      );
      if (unmounted) return;
      showToast(t("import_export.commit_success"), { variant: "success" });
      state.preview = null;
      state.file = null;
      stopTimer();
      renderImportForm();
      renderPreview();
    } catch (err) {
      if (!unmounted) showToast(_errMessage(err), { variant: "error" });
    }
  }

  /* ---------------- Doorbells card ---------------- */
  const doorbellsBody = createEl("div", { className: "stack-sm" });
  const doorbellsHost = _card("import-export-doorbells", "import_export.doorbells_title", [doorbellsBody]);

  function renderDoorbells() {
    const buildingUuid = store.getState().buildingUuid;
    setChildren(doorbellsBody, [
      createEl("p", { className: "muted", text: t("import_export.doorbells_desc") }),
      buildingUuid
        ? createEl("a", {
          className: "btn btn-secondary",
          href: buildDoorbellsPdfUrl(buildingUuid, { lang: getLanguage() }),
          target: "_blank",
          rel: "noopener",
          "data-guide-id": "import-export-doorbells-btn",
          text: t("import_export.doorbells_download"),
        })
        : createEl("p", { className: "muted", text: t("import_export.doorbells_empty") }),
    ]);
  }

  /* ---------------- Assemble ---------------- */
  const tabSpecs = [
    { id: "export", labelKey: "import_export.export_title" },
    { id: "import", labelKey: "import_export.import_title" },
    { id: "doorbells", labelKey: "import_export.doorbells_title" },
  ];
  const tabHost = createEl("div", { className: "stack", role: "tabpanel" });
  const tabButtons = new Map();

  function activateTab(tabId) {
    state.activeTab = tabId;
    for (const [id, btn] of tabButtons.entries()) {
      const selected = id === tabId;
      btn.setAttribute("aria-selected", String(selected));
      btn.setAttribute("aria-pressed", String(selected));
    }
    const panel =
      tabId === "import"
        ? importHost
        : tabId === "doorbells"
          ? doorbellsHost
          : exportHost;
    setChildren(tabHost, [panel]);
  }

  const tabBar = createEl(
    "div",
    { className: "density-toggle", role: "tablist", "data-guide-id": "import-export-tabs" },
    tabSpecs.map((spec) => {
      const btn = _i18nEl("button", "", spec.labelKey);
      btn.type = "button";
      btn.setAttribute("role", "tab");
      btn.addEventListener("click", () => activateTab(spec.id));
      tabButtons.set(spec.id, btn);
      return btn;
    }),
  );

  const header = createEl("header", { className: "view-header", "data-guide-id": "import-export-header" }, [
    createEl("div", {}, [
      _i18nEl("h1", "view-title", "import_export.title"),
      _i18nEl("p", "view-subtitle muted", "import_export.subtitle"),
    ]),
  ]);
  setChildren(root, [
    createEl("div", { className: "view-stack" }, [header, tabBar, tabHost]),
    dialogHost,
  ]);

  const rerender = () => {
    renderExport();
    renderDoorbells();
  };
  renderExport();
  renderImportForm();
  renderPreview();
  if (state.preview) startTimer();
  renderDoorbells();
  activateTab(state.activeTab);

  const offBuilding = store.on("buildingChanged", rerender);
  const offLang = onLanguageChange(() => {
    for (const [node, key] of _i18nTitles) node.textContent = t(key);
    rerender();
    renderImportForm();
    renderPreview();
    if (state.preview) startTimer();
  });

  const onPeriod = () => renderExport();
  globalThis.addEventListener("periodChanged", onPeriod);

  return () => {
    unmounted = true;
    stopTimer();
    globalThis.removeEventListener("periodChanged", onPeriod);
    if (typeof offBuilding === "function") offBuilding();
    if (typeof offLang === "function") offLang();
  };
}
