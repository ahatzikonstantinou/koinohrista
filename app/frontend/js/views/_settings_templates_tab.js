/**
 * Koinohrista v2 — Settings Tab 2: PDF Template Editor, Placeholder Chips & Dual-Role Preview.
 * Pure Vanilla ES6+, Zero Dead UI (capabilities-gated), sandboxed HTML `<iframe srcdoc>` & PDF blob.
 */

import {
  ApiError,
  deleteTemplate,
  fetchTemplate,
  mapHttpErrorToMessage,
  previewTemplate,
  saveTemplate,
  withButtonLock,
} from "../core/api.js";
import { t } from "../core/i18n.js";
import {
  closeDialog,
  createEl,
  openDialog,
  setChildren,
  setupDialog,
  showToast,
} from "../core/ui_primitives.js";

function errMessage(err) {
  return err instanceof ApiError && err.userMessage ? err.userMessage : t("errors.unknown_error");
}

function insertAtCursor(textarea, token) {
  const value = String(textarea.value || "");
  const start = Number.isInteger(textarea.selectionStart) ? textarea.selectionStart : value.length;
  const end = Number.isInteger(textarea.selectionEnd) ? textarea.selectionEnd : start;
  textarea.value = `${value.slice(0, start)}${token}${value.slice(end)}`;
  const caret = start + token.length;
  textarea.focus();
  if (typeof textarea.setSelectionRange === "function") {
    textarea.setSelectionRange(caret, caret);
  }
}

function getAllowedScopes({ activeRole, templateKey, buildingUuid }) {
  if (activeRole === "org_admin") {
    const scopes = ["organization"];
    if (buildingUuid) scopes.push("building");
    if (templateKey === "receipt") scopes.push("owner");
    return scopes;
  }
  if (activeRole === "building_admin") {
    return buildingUuid ? ["building"] : [];
  }
  const scopes = ["owner"];
  if (buildingUuid) scopes.push("building");
  return scopes;
}

function createPreviewDialog(dialogHost) {
  const host = dialogHost || globalThis.document?.body;
  const titleEl = createEl("h2", { id: "tpl-preview-title", text: t("settings.template_preview_title") });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const iframeEl = /** @type {HTMLIFrameElement} */ (
    createEl("iframe", {
      className: "template-preview-frame",
      sandbox: "",
      title: t("settings.template_preview_title"),
    })
  );
  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id: "tpl-preview-dialog", className: "dialog-wide", "aria-labelledby": "tpl-preview-title" }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      createEl("div", { className: "dialog-body stack" }, [iframeEl]),
      createEl("div", { className: "dialog-footer" }, [
        createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.close") }),
      ]),
    ])
  );
  host?.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });

  return {
    open(htmlContent, triggerBtn) {
      iframeEl.srcdoc = String(htmlContent || "");
      openDialog(dialogEl, { returnFocusTo: triggerBtn });
    },
    destroy() {
      teardown();
      closeDialog(dialogEl);
      dialogEl.remove();
    },
  };
}

export function renderSettingsTemplatesTab({ host, ctx, dialogHost = null, isReadOnly = false }) {
  if (!host) return () => {};

  const caps = ctx?.capabilities || {};
  const allowedKeys = [];
  if (caps.can_edit_notice_template) allowedKeys.push("notice");
  if (caps.can_edit_receipt_template) allowedKeys.push("receipt");

  if (allowedKeys.length === 0) {
    setChildren(host, [
      createEl("section", { className: "card stack", "data-guide-id": "settings-templates-card" }, [
        createEl("h2", { className: "section-title", text: t("settings.templates_title") }),
        createEl("p", { className: "text-secondary", text: t("settings.template_unavailable") }),
      ]),
    ]);
    return () => {};
  }

  let activeKey = allowedKeys[0];
  let activeLang = ctx?.profile?.ui_language === "en" ? "en" : "el";
  let currentTemplate = null;
  let loadController = null;
  const buildingUuid = ctx?.building_uuid || null;
  const previewModal = createPreviewDialog(dialogHost);

  const keyTabsEl = createEl("div", { className: "cluster", role: "tablist" });
  const statusBadge = createEl("span", { className: "badge badge-neutral" });
  const scopeBadge = createEl("span", { className: "badge badge-neutral" });
  const errEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });

  const langSel = createEl(
    "select",
    { id: "tpl-lang-sel" },
    [["el", "Ελληνικά (el)"], ["en", "English (en)"]].map(([v, label]) =>
      createEl("option", { value: v, selected: v === activeLang, text: label }),
    ),
  );
  const scopeSel = createEl("select", { id: "tpl-scope-sel", disabled: isReadOnly });
  const buildingHint = createEl("p", {
    className: "text-xs text-secondary",
    text: t("settings.template_select_building_hint"),
    hidden: Boolean(buildingUuid),
  });

  const titleIn = createEl("input", { type: "text", id: "tpl-custom-title", maxlength: "300", disabled: isReadOnly });
  const bodyArea = /** @type {HTMLTextAreaElement} */ (
    createEl("textarea", { id: "tpl-custom-body", rows: "14", disabled: isReadOnly })
  );
  const cssArea = /** @type {HTMLTextAreaElement} */ (
    createEl("textarea", { id: "tpl-custom-css", rows: "6", disabled: isReadOnly })
  );
  const combinedCb = /** @type {HTMLInputElement} */ (
    createEl("input", { type: "checkbox", id: "tpl-combined-cb", checked: true })
  );
  const combinedWrap = createEl("label", { className: "checkbox-field", for: "tpl-combined-cb" }, [
    combinedCb,
    createEl("span", { text: t("settings.template_preview_dual_role") }),
  ]);

  const chipsHost = createEl("div", { className: "stack", "data-guide-id": "settings-placeholders" });
  const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary", disabled: isReadOnly, text: t("settings.template_save") });
  const resetBtn = createEl("button", { type: "button", className: "btn btn-secondary", disabled: true, text: t("settings.template_reset") });
  const previewHtmlBtn = createEl("button", { type: "button", className: "btn btn-secondary", text: t("settings.template_preview_html_btn") });
  const previewPdfBtn = createEl("button", { type: "button", className: "btn btn-secondary", text: t("settings.template_preview_btn") });

  function renderKeyTabs() {
    setChildren(
      keyTabsEl,
      allowedKeys.map((key) => {
        const isCurrent = key === activeKey;
        const btn = createEl("button", {
          type: "button",
          role: "tab",
          className: isCurrent ? "btn btn-primary" : "btn btn-secondary",
          "aria-selected": String(isCurrent),
          text: t(key === "notice" ? "settings.template_notice" : "settings.template_receipt"),
        });
        btn.addEventListener("click", () => {
          if (activeKey === key) return;
          activeKey = key;
          renderKeyTabs();
          syncScopeOptions();
          loadTemplate();
        });
        return btn;
      }),
    );
  }

  function syncScopeOptions(preferredScope = null) {
    const allowed = getAllowedScopes({ activeRole: ctx?.active_role, templateKey: activeKey, buildingUuid });
    const target = preferredScope && allowed.includes(preferredScope) ? preferredScope : allowed[0] || "";
    setChildren(
      scopeSel,
      allowed.map((sc) =>
        createEl("option", { value: sc, selected: sc === target, text: t(`settings.template_scope_${sc}`) }),
      ),
    );
    scopeSel.disabled = isReadOnly || allowed.length <= 1;
    combinedWrap.hidden = !(activeKey === "receipt" || Boolean(caps.is_dual_role_template_editor));
  }

  function renderPlaceholders(catalog) {
    const list = Array.isArray(catalog) && catalog.length > 0 ? catalog : ctx?.placeholder_catalog || [];
    const grouped = new Map();
    for (const item of list) {
      if (!item?.key) continue;
      const grp = String(item.group || "blocks");
      if (!grouped.has(grp)) grouped.set(grp, []);
      grouped.get(grp).push(item.key);
    }

    const blocks = [];
    for (const [grp, keys] of grouped.entries()) {
      const chips = keys.map((key) => {
        const chip = createEl("button", {
          type: "button",
          className: "btn btn-secondary",
          disabled: isReadOnly,
          text: `{{${key}}}`,
        });
        chip.addEventListener("click", () => {
          if (!isReadOnly) insertAtCursor(bodyArea, `{{${key}}}`);
        });
        return chip;
      });
      blocks.push(
        createEl("div", { className: "stack" }, [
          createEl("span", { className: "text-xs text-secondary", text: t(`settings.placeholder_group_${grp}`) }),
          createEl("div", { className: "placeholder-chips" }, chips),
        ]),
      );
    }
    setChildren(chipsHost, [
      createEl("div", { className: "cluster-between" }, [
        createEl("strong", { text: t("settings.placeholder_catalog") }),
        createEl("span", { className: "text-xs text-secondary", text: t("settings.placeholder_insert_hint") }),
      ]),
      ...blocks,
    ]);
  }

  function applyTemplateView(view) {
    currentTemplate = view;
    const isCustom = Boolean(view?.is_customized);
    statusBadge.className = isCustom ? "badge badge-info" : "badge badge-neutral";
    statusBadge.textContent = t(isCustom ? "settings.template_custom_badge" : "settings.template_default_badge");
    scopeBadge.textContent = t(`settings.template_scope_${view?.scope_type || "default"}`);
    titleIn.value = view?.custom_title || "";
    bodyArea.value = view?.custom_body || view?.default_body || "";
    cssArea.value = view?.custom_css || "";
    resetBtn.disabled = isReadOnly || !isCustom;
    syncScopeOptions(view?.scope_type || null);
    renderPlaceholders(view?.placeholder_catalog);
  }

  async function loadTemplate() {
    loadController?.abort();
    loadController = typeof globalThis.AbortController === "function" ? new globalThis.AbortController() : null;
    errEl.hidden = true;
    try {
      const view = await fetchTemplate(activeKey, {
        params: { lang: activeLang, building_uuid: buildingUuid || undefined },
        signal: loadController?.signal,
      });
      applyTemplateView(view);
    } catch (err) {
      if (err instanceof ApiError && err.isAborted) return;
      errEl.textContent = errMessage(err);
      errEl.hidden = false;
    }
  }

  langSel.addEventListener("change", () => {
    activeLang = langSel.value === "en" ? "en" : "el";
    loadTemplate();
  });

  const editorForm = createEl("form", { className: "stack", "data-guide-id": "settings-template-editor", novalidate: true }, [
    errEl,
    createEl("div", { className: "form-grid-2" }, [
      createEl("div", { className: "field" }, [createEl("label", { for: "tpl-lang-sel", text: t("settings.template_lang_label") }), langSel]),
      createEl("div", { className: "field" }, [createEl("label", { for: "tpl-scope-sel", text: t("settings.template_scope_label") }), scopeSel]),
    ]),
    buildingHint,
    createEl("div", { className: "field" }, [createEl("label", { for: "tpl-custom-title", text: t("settings.template_title_label") }), titleIn]),
    chipsHost,
    createEl("div", { className: "field" }, [createEl("label", { for: "tpl-custom-body", text: t("settings.template_body_label") }), bodyArea]),
    createEl("details", {}, [
      createEl("summary", { text: t("settings.template_css_label") }),
      createEl("div", { className: "field" }, [cssArea]),
    ]),
    combinedWrap,
    createEl("div", { className: "cluster-between" }, [
      createEl("div", { className: "cluster" }, [saveBtn, resetBtn]),
      createEl("div", { className: "cluster" }, [previewHtmlBtn, previewPdfBtn]),
    ]),
  ]);

  editorForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (isReadOnly) return;
    errEl.hidden = true;
    const payload = {
      lang: activeLang,
      building_uuid: buildingUuid,
      scope_type: scopeSel.value || null,
      custom_title: titleIn.value.trim() || null,
      custom_body: bodyArea.value,
      custom_css: cssArea.value.trim() || null,
    };
    await withButtonLock(saveBtn, async () => {
      try {
        const saved = await saveTemplate(activeKey, payload);
        applyTemplateView(saved);
        showToast(t("settings.template_saved"), { variant: "success" });
      } catch (err) {
        errEl.textContent = errMessage(err);
        errEl.hidden = false;
      }
    });
  });

  resetBtn.addEventListener("click", async () => {
    if (isReadOnly || !currentTemplate?.is_customized) return;
    errEl.hidden = true;
    await withButtonLock(resetBtn, async () => {
      try {
        await deleteTemplate(activeKey, {
          params: { lang: activeLang, building_uuid: buildingUuid || undefined, scope_type: scopeSel.value || undefined },
        });
        showToast(t("settings.template_reset_done"), { variant: "success" });
        await loadTemplate();
      } catch (err) {
        errEl.textContent = errMessage(err);
        errEl.hidden = false;
      }
    });
  });

  const buildPreviewPayload = (fmt) => ({
    lang: activeLang,
    building_uuid: buildingUuid,
    custom_title: titleIn.value.trim() || null,
    custom_body: bodyArea.value,
    custom_css: cssArea.value.trim() || null,
    combined_mode: Boolean(combinedCb.checked),
    fmt,
  });

  previewHtmlBtn.addEventListener("click", async () => {
    errEl.hidden = true;
    await withButtonLock(previewHtmlBtn, async () => {
      try {
        const html = await previewTemplate(activeKey, buildPreviewPayload("html"));
        previewModal.open(html, previewHtmlBtn);
      } catch (err) {
        errEl.textContent = errMessage(err);
        errEl.hidden = false;
      }
    });
  });

  previewPdfBtn.addEventListener("click", async () => {
    errEl.hidden = true;
    const path = `/api/v2/settings/templates/${encodeURIComponent(activeKey)}/preview`;
    await withButtonLock(previewPdfBtn, async () => {
      try {
        const res = await globalThis.fetch(path, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(buildPreviewPayload("pdf")),
        });
        if (!res.ok) {
          let payload = null;
          try {
            payload = await res.json();
          } catch {
            payload = null;
          }
          const msg = mapHttpErrorToMessage(res.status, payload, { path });
          showToast(msg, { variant: "danger" });
          errEl.textContent = msg;
          errEl.hidden = false;
          return;
        }
        const blob = await res.blob();
        const url = globalThis.URL.createObjectURL(blob);
        const link = createEl("a", { href: url, download: `${activeKey}-preview.pdf`, hidden: true });
        host.appendChild(link);
        link.click();
        link.remove();
        globalThis.setTimeout(() => globalThis.URL.revokeObjectURL(url), 60000);
      } catch (err) {
        const msg = errMessage(err);
        showToast(msg, { variant: "danger" });
        errEl.textContent = msg;
        errEl.hidden = false;
      }
    });
  });

  setChildren(host, [
    createEl("section", { className: "card stack", "data-guide-id": "settings-templates-card" }, [
      createEl("div", { className: "cluster-between" }, [
        createEl("h2", { className: "section-title", text: t("settings.templates_title") }),
        createEl("div", { className: "cluster" }, [scopeBadge, statusBadge]),
      ]),
      keyTabsEl,
      editorForm,
    ]),
  ]);

  renderKeyTabs();
  syncScopeOptions();
  renderPlaceholders([]);
  loadTemplate();

  return () => {
    loadController?.abort();
    previewModal.destroy();
  };
}
