/**
 * Koinohrista v2 — Import / Export & Doorbells PDF view (Vanilla ES6+).
 *
 * - Excel export (`GET /api/v2/export/xlsx`) stays available in every SaaS state.
 * - Standard/Smart import: preview -> editable `mapping_overrides` -> 10' TTL
 *   countdown -> optional IBAN step-up `<dialog>` -> atomic commit.
 * - Doorbells PDF card (`GET /api/v2/buildings/{uuid}/pdf/doorbells`).
 */

import { buildDoorbellsPdfUrl, buildExportXlsxUrl, commitImportWorkbook, fetchWorkbookOptions, previewImportWorkbook, withButtonLock } from "../core/api.js";
import { getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createEl, setChildren, showToast } from "../core/ui_primitives.js";
import {
  buildCountsSummary,
  buildDoorbellsControls,
  buildExportControls,
  buildImportForm,
  buildIssuesPanel,
  buildMappingEditor,
  downloadAuthenticatedBlob,
  formatCountdown,
  openStepUpDialog,
} from "./_import_export_renderers.js";

function _errMessage(err) {
  return err?.message || t("errors.unknown_error");
}

export async function mount({ root, store }) {
  const i18nTitles = [];
  function translatedTitle(tag, className, key) {
    const node = createEl(tag, { className, text: t(key) });
    i18nTitles.push([node, key]);
    return node;
  }
  function card(guideId, titleKey, children) {
    return createEl("section", { className: "card stack-md", "data-guide-id": guideId }, [
      translatedTitle("h2", "section-title", titleKey), ...children,
    ]);
  }
  const state = {
    activeTab: "export",
    exportScope: "organization",
    importScope: null,
    createOwnerUsers: false,
    options: null,
    theme: "",
    sections: new Map(),
    usePeriod: false,
    file: null,
    mode: "standard",
    strategy: "append_upsert",
    defaultAddress: "",
    preview: null,
    overrides: { sheets: Object.create(null) },
    mappingDirty: false,
  };
  let unmounted = false;
  let timerId = null;
  const dialogHost = createEl("div", {});
  const exchangeStatus = createEl("div", { role: "status" });
  let contextKey = null;
  let importIdentityKey = null;
  let optionsRequest = null;
  let optionsFailed = false;
  let previewRequest = null;
  let committing = false;

  function scopesFor(field) {
    return Object.keys(state.options || {}).filter((scope) => state.options[scope][field].length);
  }

  /* ---------------- Export card ---------------- */
  const exportCard = createEl("div", { className: "stack-md" });
  const exportHost = card("import-export-export", "import_export.export_title", [exportCard]);

  function renderExport() {
    if (!state.options) {
      setChildren(exportCard, []);
      return;
    }
    const scopes = scopesFor("export_sections");
    if (!scopes.includes(state.exportScope)) state.exportScope = scopes[0];
    if (!state.exportScope) {
      setChildren(exportCard, [createEl("p", { text: t("import_export.export_unavailable") })]);
      return;
    }

    const s = store.getState();
    const scope = state.exportScope;
    const sections = state.options[scope].export_sections;
    const selected = state.sections.get(scope) ?? new Set(sections);
    setChildren(exportCard, buildExportControls({
      scopes, scope, theme: state.theme, sections, selected,
      period: { enabled: state.usePeriod, label: String(s.month).padStart(2, "0") + "/" + s.year },
      onScope: (value) => {
        state.exportScope = value;
        renderExport();
        exportCard.querySelector("[data-export-scope]")?.focus();
      },
      onTheme: (value) => { state.theme = value; },
      onPeriod: (checked) => { state.usePeriod = checked; },
      onSections: (selection) => state.sections.set(scope, selection),
      onDownload: async (button) => {
        const current = store.getState();
        const selection = () => state.sections.get(scope) ?? selected;
        if (!selection().size) return;
        const href = buildExportXlsxUrl({
          theme: state.theme,
          buildingUuid: scope === "building" ? current.buildingUuid : null,
          sections: [...selection()],
          year: state.usePeriod ? current.year : null,
          month: state.usePeriod ? current.month : null,
          lang: getLanguage(),
        });
        try {
          await withButtonLock(button, () => downloadAuthenticatedBlob(href, "koinohrista_export.xlsx"));
        } catch (err) {
          if (!unmounted) showToast(_errMessage(err), { variant: "error" });
        } finally {
          button.disabled = !selection().size;
        }
      },
    }));
  }

  /* ---------------- Import card ---------------- */
  const importForm = createEl("div", { className: "stack-md" });
  const previewHost = createEl("div", { className: "stack-md" });
  const importHost = card("import-export-import", "import_export.import_title", [importForm, previewHost]);
  const fileInput = createEl("input", {
    type: "file", className: "form-control", accept: ".xlsx,.ods,.xls", "data-guide-id": "import-export-file",
  });
  fileInput.addEventListener("change", () => {
    state.file = fileInput.files?.[0] || null;
    clearPreview();
  });

  function clearPreview() {
    previewRequest?.abort();
    previewRequest = null;
    state.preview = null;
    state.mappingDirty = false;
    state.overrides = { sheets: Object.create(null) };
    stopTimer();
    renderPreview();
  }

  function canCreateOwnerUsers() {
    return state.mode === "standard" && state.strategy === "append_upsert"
      && state.options?.[state.importScope]?.can_create_owner_users === true;
  }

  function renderImportForm() {
    if (!state.options) {
      setChildren(importForm, []);
      return;
    }
    const scopes = scopesFor("import_strategies");
    if (!scopes.includes(state.importScope)) {
      const preferred = store.getState().activeRole === "org_admin" ? "organization" : "building";
      state.importScope = scopes.includes(preferred) ? preferred : scopes[0];
    }
    if (!state.importScope) {
      setChildren(importForm, [createEl("p", { text: t("import_export.import_unavailable") })]);
      return;
    }
    const strategies = state.options[state.importScope].import_strategies;
    if (!strategies.includes(state.strategy)) state.strategy = strategies[0];
    if (!canCreateOwnerUsers()) state.createOwnerUsers = false;
    const previewBtn = createEl("button", {
      type: "button",
      className: "btn btn-primary",
      "data-guide-id": "import-export-preview-btn",
      text: t("import_export.import_preview_btn"),
    });
    previewBtn.addEventListener("click", () => {
      clearPreview();
      void withButtonLock(previewBtn, runPreview);
    });
    setChildren(importForm, buildImportForm({
      state, scopes, strategies, fileInput, previewBtn, showOwnerUsers: canCreateOwnerUsers(),
      onChange: (field, value) => {
        state[field] = value;
        clearPreview();
        if (field !== "defaultAddress" && field !== "createOwnerUsers") renderImportForm();
      },
    }));
  }

  async function runPreview() {
    if (!state.file) {
      showToast(t("import_export.import_no_file"), { variant: "warning" });
      return;
    }
    previewRequest?.abort();
    const request = new AbortController();
    previewRequest = request;
    const settings = {
      mode: state.mode,
      importStrategy: state.strategy,
      buildingUuid: state.importScope === "building" ? store.getState().buildingUuid : null,
      createOwnerUsers: canCreateOwnerUsers() && state.createOwnerUsers,
      defaultBuildingAddress: state.mode === "smart" ? state.defaultAddress.trim() : null,
    };
    const fd = new FormData();
    fd.append("file", state.file);
    fd.append("mode", settings.mode);
    fd.append("import_strategy", settings.importStrategy);
    if (settings.buildingUuid) fd.append("building_uuid", settings.buildingUuid);
    if (settings.createOwnerUsers) fd.append("create_owner_users", "true");
    if (settings.defaultBuildingAddress) fd.append("default_building_address", settings.defaultBuildingAddress);
    const hasOverrides = settings.mode === "smart" && Object.keys(state.overrides.sheets).length > 0;
    if (hasOverrides) fd.append("mapping_overrides", JSON.stringify(state.overrides));
    try {
      const result = await previewImportWorkbook(fd, { signal: request.signal });
      if (unmounted || previewRequest !== request) return;
      state.preview = { result, settings };
      state.mappingDirty = false;
      renderPreview();
    } catch (err) {
      if (!unmounted && previewRequest === request) showToast(_errMessage(err), { variant: "error" });
    } finally {
      if (previewRequest === request) previewRequest = null;
    }
  }

  /* ---------------- Preview + commit ---------------- */
  function stopTimer() {
    if (timerId !== null) globalThis.clearInterval(timerId);
    timerId = null;
  }

  function renderPreview() {
    stopTimer();
    const preview = state.preview?.result;
    if (!preview) {
      setChildren(previewHost, []);
      return;
    }
    const countdown = createEl("p", { className: "badge badge-info", "data-guide-id": "import-export-ttl" });
    const mappingStatus = createEl("p", { className: "muted", role: "status" });
    const expires = Date.parse(preview.expires_at);

    const commitBtn = createEl("button", {
      type: "button",
      className: "btn btn-primary",
      "data-guide-id": "import-export-commit-btn",
      text: t("import_export.commit_btn"),
      disabled: committing,
    });
    commitBtn.addEventListener("click", () => void withButtonLock(commitBtn, runCommit));
    const tick = () => {
      const remaining = expires - Date.now();
      const expired = !(remaining > 0);
      if (expired) stopTimer();
      countdown.className = expired ? "alert alert-warning" : "badge badge-info";
      countdown.textContent = expired ? t("import_export.ttl_expired")
        : t("import_export.ttl_countdown", { time: formatCountdown(remaining) });
      if (expired || state.mappingDirty || !preview.can_commit) commitBtn.disabled = true;
    };

    const children = [
      createEl("h3", { className: "section-title", text: t("import_export.preview_title") }),
      countdown,
      buildCountsSummary(preview),
      state.preview.settings.createOwnerUsers
        ? createEl("p", { text: t("import_export.create_owner_users_review") }) : null,
      commitBtn,
      ...(!preview.can_commit ? [createEl("p", { className: "muted", text: t("import_export.commit_blocked") })] : []),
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
          buildMappingEditor(preview, state.overrides, state.options[state.importScope].smart_entities, () => {
            previewRequest?.abort();
            previewRequest = null;
            state.mappingDirty = true;
            mappingStatus.textContent = t("import_export.mapping_dirty");
            commitBtn.disabled = true;
          }),
          recomputeBtn,
          mappingStatus,
        ]),
      );
    }

    setChildren(previewHost, children);
    if (state.mappingDirty) mappingStatus.textContent = t("import_export.mapping_dirty");
    timerId = globalThis.setInterval(tick, 1000);
    tick();
  }

  async function runCommit() {
    const preview = state.preview;
    const canCommit = () => preview?.result.can_commit && state.preview === preview
      && !state.mappingDirty && Date.parse(preview.result.expires_at) > Date.now();
    if (committing || !canCommit()) return;
    committing = true;
    try {
      const stepUp = preview.result.iban_change_detected
        ? await openStepUpDialog(dialogHost, { requiresTotp: preview.result.requires_totp })
        : {};
      if (!stepUp || unmounted || !canCommit()) return;
      const result = await commitImportWorkbook({
        ...preview.settings,
        previewToken: preview.result.preview_token,
        ...stepUp,
      });
      globalThis.window?.dispatchEvent(
        new CustomEvent("buildingContextRefreshRequested", {
          detail: { buildingUuid: store.getState().buildingUuid || null },
        }),
      );
      if (unmounted) return;
      const count = Object.values(result?.oil_ledger_created ?? {}).reduce((total, value) => total + value, 0);
      const message = t(count ? "import_export.commit_oil_success" : "import_export.commit_success", { count });
      const accounts = result.owner_users_created;
      showToast(accounts ? `${message} ${t("import_export.owner_users_created", { count: accounts })}` : message,
        { variant: "success" });
      if (state.preview === preview) {
        state.file = null;
        state.createOwnerUsers = false;
        fileInput.value = "";
        clearPreview();
        renderImportForm();
      }
    } catch (err) {
      if (!unmounted) showToast(_errMessage(err), { variant: "error" });
    } finally {
      committing = false;
      if (!unmounted && state.preview === preview) renderPreview();
    }
  }

  /* ---------------- Doorbells card ---------------- */
  const doorbellsBody = createEl("div", { className: "stack-sm" });
  const doorbellsHost = card("import-export-doorbells", "import_export.doorbells_title", [doorbellsBody]);

  function renderDoorbells() {
    const buildingUuid = store.getState().buildingUuid;
    const pdfUrl = buildingUuid ? buildDoorbellsPdfUrl(buildingUuid, { lang: getLanguage() }) : null;

    async function download(button) {
      try {
        await withButtonLock(button, () => downloadAuthenticatedBlob(pdfUrl, "doorbells.pdf", { openInTab: true }));
      } catch (err) {
        if (!unmounted) showToast(_errMessage(err), { variant: "error" });
      }
    }

    setChildren(doorbellsBody, buildDoorbellsControls(pdfUrl ? download : null));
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
    { className: "page-tabs", role: "tablist", "data-guide-id": "import-export-tabs" },
    tabSpecs.map((spec) => {
      const btn = translatedTitle("button", "page-tab", spec.labelKey);
      btn.type = "button";
      btn.setAttribute("role", "tab");
      btn.addEventListener("click", () => activateTab(spec.id));
      tabButtons.set(spec.id, btn);
      return btn;
    }),
  );

  const header = createEl("header", { className: "page-header", "data-guide-id": "import-export-header" }, [
    createEl("div", { className: "page-header-main" }, [
      translatedTitle("h1", "view-title", "import_export.title"),
      translatedTitle("p", "view-subtitle muted", "import_export.subtitle"),
    ]),
  ]);
  setChildren(root, [
    createEl("div", { className: "view-stack" }, [header, tabBar, exchangeStatus, tabHost]),
    dialogHost,
  ]);

  function renderOptions() {
    setChildren(exchangeStatus, [
      optionsRequest ? createEl("p", { text: t("import_export.options_loading") }) : null,
      optionsFailed ? createEl("button", {
        type: "button", className: "btn btn-secondary", text: t("import_export.options_retry"),
        onClick: () => void loadOptions({ retry: true }),
      }) : null,
    ]);
    renderExport();
    renderImportForm();
    renderDoorbells();
  }

  async function loadOptions({ retry = false } = {}) {
    const { organizationUuid, activeRole, buildingUuid } = store.getState();
    const key = JSON.stringify([organizationUuid, activeRole, buildingUuid]);
    if (key === contextKey && !retry) return;
    contextKey = key;
    const identityKey = JSON.stringify([organizationUuid, activeRole]);
    if (importIdentityKey !== identityKey) {
      state.importScope = null;
      importIdentityKey = identityKey;
    }
    optionsRequest?.abort();
    const request = new AbortController();
    optionsRequest = request;
    optionsFailed = false;
    state.options = null;
    state.sections.clear();
    state.file = null;
    state.createOwnerUsers = false;
    fileInput.value = "";
    clearPreview();
    renderOptions();
    try {
      const options = await fetchWorkbookOptions(buildingUuid, { signal: request.signal });
      if (optionsRequest === request) state.options = options;
    } catch (err) {
      if (optionsRequest === request) {
        optionsFailed = true;
        showToast(_errMessage(err), { variant: "error" });
      }
    } finally {
      if (optionsRequest === request) {
        optionsRequest = null;
        renderOptions();
      }
    }
  }
  activateTab(state.activeTab);
  void loadOptions();

  const scopeChanged = () => void loadOptions();
  const unsubscribers = ["buildingChanged", "roleChanged", "contextUpdated"].map((event) => store.on(event, scopeChanged));
  const offLang = onLanguageChange(() => {
    for (const [node, key] of i18nTitles) node.textContent = t(key);
    renderOptions();
    renderPreview();
  });

  const onPeriod = () => renderExport();
  globalThis.addEventListener("periodChanged", onPeriod);

  return () => {
    unmounted = true;
    optionsRequest?.abort();
    optionsRequest = null;
    previewRequest?.abort();
    previewRequest = null;
    stopTimer();
    globalThis.removeEventListener("periodChanged", onPeriod);
    for (const unsubscribe of unsubscribers) unsubscribe();
    if (typeof offLang === "function") offLang();
  };
}
