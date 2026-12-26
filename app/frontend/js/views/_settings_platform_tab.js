/**
 * Koinohrista v2 — Platform organization management Settings tab.
 * Pure Vanilla ES6+, native `<dialog>`, table-to-card, and zero hardcoded UI strings.
 */

import {
  ApiError,
  createPlatformOrganization,
  deletePlatformOrganization,
  fetchPlatformOrganizations,
  grantPlatformOrgSelfAdmin,
  reactivatePlatformOrganization,
  switchOrganization,
  updatePlatformOrganization,
  withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import {
  bindCopyHelper,
  canWebShare,
  createEl,
  renderSkeleton,
  setChildren,
  shareContent,
  showToast,
} from "../core/ui_primitives.js";
import { createFormDialog } from "./_settings_iam_modals.js";

const errMessage = (err) => (err instanceof ApiError && err.userMessage ? err.userMessage : t("errors.unknown_error"));
const fieldWrap = (id, key, el) => createEl("div", { className: "field" }, [createEl("label", { for: id, text: t(key) }), el]);

function makeSelect(id, options, selected = "") {
  return createEl(
    "select",
    { id },
    options.map(([value, label]) => createEl("option", { value, selected: String(value) === String(selected), text: label })),
  );
}

function parseOptionalNonNegativeInt(raw) {
  const value = String(raw || "").trim();
  if (!value) return null;
  if (!/^\d+$/.test(value)) throw new Error(t("settings.platform_invalid_form"));
  return Number(value);
}

function toDateInputValue(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toISOString().slice(0, 10);
}

function toIsoDateOrNull(dateStr) {
  const val = String(dateStr || "").trim();
  return val ? val + "T23:59:59Z" : null;
}

function formatSubscriptionStatus(status) {
  return t("settings.platform_status_" + status);
}

function formatPendingInviteStatus(status) {
  return t("settings.iam_invite_status_" + (status || "none"));
}

function buildCopyLinkBanner(url, onDismiss) {
  const fullUrl = url.startsWith("/") && globalThis.location?.origin ? globalThis.location.origin + url : url;
  const inputEl = createEl("input", {
    type: "text",
    readonly: true,
    value: fullUrl,
    "aria-label": t("settings.iam_invite_link_label"),
  });
  const copyBtn = createEl("button", {
    type: "button",
    className: "btn btn-secondary",
    text: t("settings.iam_invite_link_copy"),
  });
  bindCopyHelper(copyBtn, () => inputEl.value);
  const actions = [copyBtn];
  if (canWebShare()) {
    actions.push(
      createEl("button", {
        type: "button",
        className: "btn btn-secondary",
        text: t("actions.share"),
        onClick: () => shareContent({ title: t("settings.iam_invite_link_label"), url: fullUrl }),
      }),
    );
  }
  actions.push(
    createEl("button", {
      type: "button",
      className: "btn btn-ghost",
      "aria-label": t("actions.close"),
      text: "×",
      onClick: onDismiss,
    }),
  );
  return createEl("section", { className: "card stack", role: "status", "data-guide-id": "settings-platform-invite-link" }, [
    createEl("strong", { text: t("settings.iam_invite_link_created") }),
    createEl("div", { className: "cluster" }, [inputEl, ...actions]),
  ]);
}

function setJurisdictionChoices(select, choices, selected) {
  const prompt = createEl("option", { value: "", disabled: true, text: t("onboarding.property_select") });
  const options = choices.map(([value, text]) => createEl("option", { value, text }));
  if (choices.length !== 1 && !choices.some(([value]) => value === "")) options.unshift(prompt);
  setChildren(select, options);
  select.value = choices.some(([value]) => value === selected) ? selected : choices.length === 1 ? choices[0][0] : "";
  select.disabled = !choices.length;
}

function buildJurisdictionFields(prefix, countries, org) {
  const country = createEl("select", { id: prefix + "-country" });
  const subdivision = createEl("select", { id: prefix + "-subdivision" });
  const timeZone = createEl("select", { id: prefix + "-time-zone" });
  const multiCountry = createEl("input", { type: "checkbox", id: prefix + "-multi-country", checked: org?.allow_multi_country });
  const regionField = fieldWrap(subdivision.id, "onboarding.property_subdivision_label", subdivision);
  const preview = createEl("p", { role: "status" });
  const names = new Intl.DisplayNames([getLanguage()], { type: "region", fallback: "none" });
  const countryOptions = countries.map(({ country_code: code, country_name: name }) => [
    code, (code.length === 2 ? names.of(code) : null) ?? name,
  ]);
  const savedCountry = org?.property_country_code;
  const savedRegion = org?.property_subdivision ?? "";
  const savedZone = org?.property_time_zone;
  if (savedCountry && !countryOptions.some(([code]) => code === savedCountry)) {
    countryOptions.push([savedCountry, savedCountry]);
  }
  setJurisdictionChoices(country, countryOptions, savedCountry);

  const activeRegions = () => countries.find(({ country_code }) => country_code === country.value)?.subdivisions ?? [];
  const activeZones = () => activeRegions().find(({ subdivision: code }) => (code ?? "") === subdivision.value)?.time_zones ?? [];
  function renderZones() {
    const zones = [...activeZones()];
    const savedScope = country.value === savedCountry && subdivision.value === savedRegion;
    if (savedScope && !zones.includes(savedZone)) zones.push(savedZone);
    setJurisdictionChoices(timeZone, zones.map((zone) => [zone, zone]), savedScope ? savedZone : undefined);
  }
  function renderRegions() {
    const regions = activeRegions().map(({ subdivision: code }) => [code ?? "", code ?? t("settings.platform_country_default")]);
    if (country.value === savedCountry && !regions.some(([code]) => code === savedRegion)) {
      regions.push([savedRegion, savedRegion || t("settings.platform_country_default")]);
    }
    regionField.hidden = !regions.some(([code]) => code);
    setJurisdictionChoices(subdivision, regions, country.value === savedCountry ? savedRegion : undefined);
    renderZones();
  }
  function renderPreview() {
    preview.textContent = t(multiCountry.checked ? "settings.platform_multi_country_enabled" : "settings.platform_multi_country_disabled");
  }
  country.addEventListener("change", renderRegions);
  subdivision.addEventListener("change", renderZones);
  multiCountry.addEventListener("change", renderPreview);
  renderRegions();
  renderPreview();

  return {
    fields: createEl("div", { className: "stack" }, [
      createEl("div", { className: "modal-form-grid" }, [
        fieldWrap(country.id, "onboarding.property_country_label", country),
        regionField,
        fieldWrap(timeZone.id, "onboarding.property_time_zone_label", timeZone),
      ]),
      createEl("label", { className: "row" }, [multiCountry, createEl("span", { text: t("settings.platform_multi_country_label") })]),
      createEl("div", { className: "alert" }, [
        createEl("strong", { text: t("settings.platform_jurisdiction_impact_title") }),
        createEl("p", { text: t("settings.platform_jurisdiction_impact") }),
        preview,
      ]),
    ]),
    payload() {
      const payload = {};
      if (!org || multiCountry.checked !== org.allow_multi_country) payload.allow_multi_country = multiCountry.checked;
      if (country.value === savedCountry && subdivision.value === savedRegion && timeZone.value === savedZone) return payload;
      if (!country.value || !timeZone.value || !activeZones().includes(timeZone.value)) {
        throw new Error(t("onboarding.jurisdiction_error_invalid"));
      }
      return {
        ...payload,
        property_country_code: country.value,
        property_subdivision: subdivision.value || null,
        property_time_zone: timeZone.value,
      };
    },
  };
}

function buildOrganizationDialog({ dialogHost, org, countries, registerDialog, onDone, triggerBtn }) {
  const prefix = org ? "platform-org-edit" : "platform-org-create";
  const input = (suffix, attrs = {}) => createEl("input", { type: "text", id: `${prefix}-${suffix}`, ...attrs });
  const field = (el, key) => fieldWrap(el.id, "settings.platform_" + key, el);
  const nameIn = input("name", { required: true, maxlength: "200", value: org?.name });
  const emailIn = input("email", { type: "email", required: true, maxlength: "320" });
  const grantIn = input("grant", { type: "checkbox", checked: true });
  const statusSel = makeSelect(`${prefix}-status`,
    ["active", "trialing", "grace", "expired", "suspended"].map((status) => [status, t("settings.platform_status_" + status)]),
    org?.subscription_status ?? "active",
  );
  const buildingsIn = input("buildings", { inputmode: "numeric", value: org?.max_buildings });
  const unitsIn = input("units", { inputmode: "numeric", value: org?.max_units });
  const trialIn = input("trial", { type: "date", value: toDateInputValue(org?.trial_ends_at) });
  const graceIn = input("grace", { type: "date", value: toDateInputValue(org?.grace_ends_at) });
  const periodEndIn = input("period", { type: "date", value: toDateInputValue(org?.current_period_ends_at) });
  const billingIdIn = input("billing-id", { maxlength: "255", value: org?.billing_customer_id });
  const jurisdiction = buildJurisdictionFields(prefix, countries, org);

  const body = [
    field(nameIn, "name_label"),
    org
      ? field(input("active", { readonly: true, value: t(org.is_active ? "settings.platform_active" : "settings.platform_inactive") }), "col_status")
      : createEl("div", { className: "stack" }, [
        field(emailIn, "email_label"),
        createEl("label", { className: "row" }, [grantIn, createEl("span", { text: t("settings.platform_grant_self_label") })]),
      ]),
    jurisdiction.fields,
    createEl("div", { className: "modal-form-grid" }, [
      field(statusSel, "subscription_status_label"),
      field(buildingsIn, "max_buildings_label"),
      field(unitsIn, "max_units_label"),
      field(trialIn, "trial_ends_label"),
      field(graceIn, "grace_ends_label"),
      field(periodEndIn, "period_ends_label"),
    ]),
    field(billingIdIn, "billing_customer_label"),
  ];

  const dialog = createFormDialog(dialogHost, {
    id: prefix + "-dialog",
    titleKey: org ? "settings.platform_edit_title" : "settings.platform_create_title",
    submitKey: org ? "actions.save" : "settings.platform_create",
    bodyChildren: body,
    onSubmit: async () => {
      const name = nameIn.value.trim();
      const email = emailIn.value.trim();
      if (!name || (!org && !email)) throw new Error(t("settings.platform_invalid_form"));
      const payload = {
        name,
        ...jurisdiction.payload(),
        subscription_status: statusSel.value,
        max_buildings: parseOptionalNonNegativeInt(buildingsIn.value),
        max_units: parseOptionalNonNegativeInt(unitsIn.value),
        trial_ends_at: toIsoDateOrNull(trialIn.value),
        grace_ends_at: toIsoDateOrNull(graceIn.value),
        current_period_ends_at: toIsoDateOrNull(periodEndIn.value),
        billing_customer_id: billingIdIn.value.trim() || null,
      };
      if (org) {
        await updatePlatformOrganization(org.organization_uuid, payload);
        showToast(t("settings.platform_updated"), { variant: "success" });
        await onDone();
        return;
      }
      const res = await createPlatformOrganization({ ...payload, initial_admin_email: email, grant_self_org_admin: grantIn.checked });
      showToast(t("settings.platform_created"), { variant: "success" });
      const inviteUrl = res?.invite?.raw_token ? "/claim?token=" + encodeURIComponent(res.invite.raw_token) : null;
      await onDone(inviteUrl);
    },
  });
  registerDialog(dialog);
  dialog.open(triggerBtn);
}
function buildDeleteDialog({ dialogHost, org, registerDialog, onDone, triggerBtn }) {
  const hiddenUserIn = createEl("input", { type: "text", autocomplete: "username", hidden: true, value: org.organization_uuid });
  const confirmIn = createEl("input", { type: "text", id: "platform-org-delete-confirm", required: true, placeholder: org.name });
  const totpIn = createEl("input", { type: "text", id: "platform-org-delete-totp", inputmode: "numeric", maxlength: "16", autocomplete: "one-time-code" });
  const passwordIn = createEl("input", { type: "password", id: "platform-org-delete-password", maxlength: "256", autocomplete: "current-password" });
  const dialog = createFormDialog(dialogHost, {
    id: "platform-org-delete-dialog",
    titleKey: "settings.platform_delete_title",
    submitKey: "settings.platform_delete",
    bodyChildren: [
      hiddenUserIn,
      createEl("p", { text: t("settings.platform_delete_hint") }),
      fieldWrap("platform-org-delete-confirm", "settings.platform_delete_confirm_label", confirmIn),
      fieldWrap("platform-org-delete-totp", "settings.platform_totp_label", totpIn),
      fieldWrap("platform-org-delete-password", "settings.platform_password_label", passwordIn),
    ],
    onSubmit: async () => {
      const confirm_name = confirmIn.value.trim();
      const rawTotp = totpIn.value.replace(/\s+/g, "");
      const totp_code = rawTotp.length >= 6 ? rawTotp : null;
      const current_password = passwordIn.value || null;
      if (confirm_name !== org.name.trim() || (!totp_code && !current_password)) {
        throw new Error(t("settings.platform_invalid_form"));
      }
      await deletePlatformOrganization(org.organization_uuid, { confirm_name, totp_code, current_password });
      showToast(t("settings.platform_deleted"), { variant: "success" });
      await onDone();
    },
  });
  registerDialog(dialog);
  dialog.open(triggerBtn);
}
function buildReactivateDialog({ dialogHost, org, registerDialog, onDone, triggerBtn }) {
  const hiddenUserIn = createEl("input", { type: "text", autocomplete: "username", hidden: true, value: org.organization_uuid });
  const totpIn = createEl("input", { type: "text", id: "platform-org-reactivate-totp", inputmode: "numeric", maxlength: "16", autocomplete: "one-time-code" });
  const passwordIn = createEl("input", { type: "password", id: "platform-org-reactivate-password", maxlength: "256", autocomplete: "current-password" });
  const dialog = createFormDialog(dialogHost, {
    id: "platform-org-reactivate-dialog",
    titleKey: "settings.platform_action_reactivate",
    submitKey: "settings.platform_action_reactivate",
    bodyChildren: [
      hiddenUserIn,
      createEl("p", { text: t("settings.platform_reactivate_hint") }),
      fieldWrap("platform-org-reactivate-totp", "settings.platform_totp_label", totpIn),
      fieldWrap("platform-org-reactivate-password", "settings.platform_password_label", passwordIn),
    ],
    onSubmit: async () => {
      const rawTotp = totpIn.value.replace(/\s+/g, "");
      const totp_code = rawTotp.length >= 6 ? rawTotp : null;
      const current_password = passwordIn.value || null;
      if (!totp_code && !current_password) throw new Error(t("settings.platform_invalid_form"));
      await reactivatePlatformOrganization(org.organization_uuid, { totp_code, current_password });
      showToast(t("settings.platform_reactivated"), { variant: "success" });
      await onDone();
    },
  });
  registerDialog(dialog);
  dialog.open(triggerBtn);
}
function renderTable(orgs, { ctx, countries, dialogHost, registerDialog, onDone }) {
  const rows = orgs.map((org) => {
    const isCurrent = org.organization_uuid === ctx.organization_uuid;
    const accessBtn = createEl("button", {
      type: "button",
      className: "btn btn-secondary",
      disabled: !org.is_active,
      text: t(isCurrent ? "settings.platform_action_enter" : "settings.platform_action_recover"),
      onClick: () =>
        withButtonLock(accessBtn, async () => {
          try {
            if (!isCurrent) await grantPlatformOrgSelfAdmin(org.organization_uuid);
            await switchOrganization(org.organization_uuid);
            showToast(t(isCurrent ? "settings.platform_entered" : "settings.platform_recovered"), { variant: "success" });
            globalThis.location.reload();
          } catch (err) {
            showToast(errMessage(err), { variant: "danger" });
          }
        }),
    });
    const editBtn = createEl("button", {
      type: "button",
      className: "btn btn-secondary",
      text: t("settings.platform_action_edit"),
      onClick: () => buildOrganizationDialog({ dialogHost, org, countries, registerDialog, onDone, triggerBtn: editBtn }),
    });
    const deleteBtn = createEl("button", {
      type: "button",
      className: "btn btn-danger",
      disabled: isCurrent,
      text: t("settings.platform_action_delete"),
      onClick: () => buildDeleteDialog({ dialogHost, org, registerDialog, onDone, triggerBtn: deleteBtn }),
    });
    const reactivateBtn = createEl("button", {
      type: "button",
      className: "btn btn-secondary",
      disabled: org.is_active,
      text: t("settings.platform_action_reactivate"),
      onClick: () => buildReactivateDialog({ dialogHost, org, registerDialog, onDone, triggerBtn: reactivateBtn }),
    });
    return createEl("tr", {}, [
      createEl("td", { "data-label": t("settings.platform_col_name"), text: org.name }),
      createEl("td", { "data-label": t("settings.platform_col_status"), text: org.is_active ? t("settings.platform_active") : t("settings.platform_inactive") }),
      createEl("td", { "data-label": t("settings.platform_col_subscription"), text: formatSubscriptionStatus(org.subscription_status) }),
      createEl("td", { "data-label": t("settings.iam_col_status"), text: formatPendingInviteStatus(org.pending_invite_status) }),
      createEl("td", {
        "data-label": t("settings.platform_col_limits"),
        text: (org.max_buildings ?? t("settings.platform_unlimited")) + " / " + (org.max_units ?? t("settings.platform_unlimited")),
      }),
      createEl("td", { "data-label": t("settings.platform_col_counts"), text: org.building_count + " / " + org.user_count }),
      createEl("td", { "data-label": t("settings.platform_col_actions"), className: "cluster" }, [accessBtn, editBtn, reactivateBtn, deleteBtn]),
    ]);
  });
  return createEl("div", { className: "data-table-wrap" }, [
    createEl("table", { className: "data-table" }, [
      createEl("thead", {}, [
        createEl("tr", {}, [
          "settings.platform_col_name",
          "settings.platform_col_status",
          "settings.platform_col_subscription",
          "settings.iam_col_status",
          "settings.platform_col_limits",
          "settings.platform_col_counts",
          "settings.platform_col_actions",
        ].map((key) => createEl("th", { text: t(key) }))),
      ]),
      createEl("tbody", {}, rows),
    ]),
  ]);
}
export function renderSettingsPlatformTab({ host, ctx, dialogHost, onRefresh }) {
  const controller = new AbortController();
  const dialogs = [];
  const registerDialog = (dialog) => dialogs.push(dialog);
  let issuedInviteUrl = null;
  const reload = async (inviteUrl = null) => {
    if (controller.signal.aborted) return;
    issuedInviteUrl = inviteUrl || issuedInviteUrl;
    await onRefresh?.();
  };
  async function load(inviteUrl = issuedInviteUrl) {
    renderSkeleton(host, 3, "card");
    try {
      const res = await fetchPlatformOrganizations({ signal: controller.signal });
      if (controller.signal.aborted) return;
      const orgs = Array.isArray(res?.organizations) ? res.organizations : [];
      const countries = res.property_jurisdiction_options;
      const createBtn = createEl("button", {
        type: "button",
        className: "btn btn-primary",
        text: t("settings.platform_create"),
        onClick: () => buildOrganizationDialog({ dialogHost, countries, registerDialog, onDone: reload, triggerBtn: createBtn }),
      });
      const body = orgs.length
        ? renderTable(orgs, { ctx, countries, dialogHost, registerDialog, onDone: reload })
        : createEl("p", { className: "text-secondary", text: t("settings.platform_empty") });
      const nodes = [];
      if (inviteUrl) nodes.push(buildCopyLinkBanner(inviteUrl, () => load(null)));
      nodes.push(
        createEl("section", { className: "card stack", "data-guide-id": "settings-platform-orgs" }, [
          createEl("div", { className: "row-between" }, [
            createEl("h2", { text: t("settings.platform_title") }),
            createBtn,
          ]),
          body,
        ]),
      );
      setChildren(host, nodes);
    } catch (err) {
      if (controller.signal.aborted || err?.name === "AbortError") return;
      setChildren(host, [createEl("div", { className: "alert alert-danger", role: "alert", text: errMessage(err) })]);
    }
  }
  void load();
  return () => {
    controller.abort();
    for (const dialog of dialogs) dialog.destroy();
  };
}
