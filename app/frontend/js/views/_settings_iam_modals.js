/**
 * Koinohrista v2 — Settings IAM Tab Dialogs (Create User, Grant Role, Issue Magic Link, GDPR Anonymize).
 * Pure Vanilla ES6+, native `<dialog>`, zero hardcoded UI strings, zero `data-guide-id` inside `<dialog>`.
 */

import {
  ApiError,
  anonymizeIamUser,
  createIamUser,
  fetchBuildingDetail,
  fetchLeases,
  fetchUiContext,
  grantIamRole,
  issueMagicLink,
  withButtonLock,
} from "../core/api.js";
import { t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { parseDecimalInput } from "../utils.js";

const ROLES = ["org_admin", "building_admin", "unit_owner", "co_owner", "property_manager", "tenant", "emergency_delegate"];
const LINK_SCOPES = ["building", "unit", "lease"];

function scopeTypeForRole(role) {
  if (role === "org_admin") return "organization";
  if (role === "building_admin" || role === "emergency_delegate") return "building";
  if (role === "tenant") return "lease";
  return "unit";
}

const errMessage = (err) => (err instanceof ApiError && err.userMessage ? err.userMessage : t("errors.unknown_error"));
const fieldWrap = (id, key, el) => createEl("div", { className: "field" }, [createEl("label", { for: id, text: t(key) }), el]);

function makeSelect(id, options, selected = "") {
  return createEl(
    "select",
    { id },
    options.map(([value, label]) => createEl("option", { value, selected: String(value) === String(selected), text: label })),
  );
}

function replaceSelectOptions(selectEl, options, selected = "") {
  setChildren(selectEl, options.map(([value, label]) =>
    createEl("option", { value, selected: String(value) === String(selected), text: label }),
  ));
}

async function fetchAllOrgBuildings(ctx) {
  if (Array.isArray(ctx?.buildings) && ctx.buildings.length > 0) {
    return ctx.buildings;
  }
  const freshCtx = await fetchUiContext({ screen: "settings" });
  return Array.isArray(freshCtx?.buildings) ? freshCtx.buildings : [];
}

function makeRoleBasedScopeControl({ id, ctx, roleSel }) {
  const organizationEl = createEl("input", {
    type: "text",
    id: id + "-organization",
    value: ctx?.organization_name || ctx?.organization_uuid || "",
    readonly: true,
  });
  const resourceSel = makeSelect(id, [], "");
  resourceSel.required = true;
  const organizationWrap = fieldWrap(id + "-organization", "settings.platform_active_organization_readonly", organizationEl);
  const resourceWrap = fieldWrap(id, "settings.delegations_scope_uuid", resourceSel);

  let currentScopeType = scopeTypeForRole(roleSel.value);

  async function loadOptionsForRole(role) {
    const scopeType = scopeTypeForRole(role);
    currentScopeType = scopeType;

    if (scopeType === "organization") {
      organizationWrap.hidden = false;
      resourceWrap.hidden = true;
      resourceSel.value = "";
      resourceSel.disabled = true;
      return;
    }

    organizationWrap.hidden = true;
    resourceWrap.hidden = false;
    resourceSel.disabled = true;
    replaceSelectOptions(resourceSel, [], "");

    try {
      const buildings = await fetchAllOrgBuildings(ctx);
      if (scopeType === "building") {
        const opts = buildings.map((b) => [b.public_uuid || b.building_uuid, b.name || b.public_uuid]);
        replaceSelectOptions(resourceSel, opts, opts[0]?.[0] || "");
      } else if (scopeType === "unit") {
        const details = await Promise.all(
          buildings.map((b) => fetchBuildingDetail(b.public_uuid || b.building_uuid).catch(() => null)),
        );
        const opts = [];
        for (const d of details) {
          if (!d) continue;
          const bName = d.name || "";
          for (const apt of d.apartments || []) {
            opts.push([apt.public_uuid, bName ? bName + " — " + apt.name : apt.name]);
          }
        }
        replaceSelectOptions(resourceSel, opts, opts[0]?.[0] || "");
      } else if (scopeType === "lease") {
        const leaseLists = await Promise.all(
          buildings.map((b) =>
            fetchLeases({ buildingUuid: b.public_uuid || b.building_uuid })
              .then((vm) => ({ bName: b.name || "", vm }))
              .catch(() => null),
          ),
        );
        const opts = [];
        for (const entry of leaseLists) {
          if (!entry?.vm) continue;
          const leases = [
            ...(Array.isArray(entry.vm.active_leases) ? entry.vm.active_leases : []),
            ...(Array.isArray(entry.vm.past_leases) ? entry.vm.past_leases : []),
          ];
          for (const lease of leases) {
            const label = (lease.tenant_name || t("roles.tenant")) + " — " + (lease.apartment_name || lease.apartment_uuid);
            opts.push([lease.public_uuid, entry.bName ? entry.bName + " · " + label : label]);
          }
        }
        replaceSelectOptions(resourceSel, opts, opts[0]?.[0] || "");
      }
    } finally {
      resourceSel.disabled = resourceSel.options.length === 0;
    }
  }

  roleSel.addEventListener("change", () => {
    void loadOptionsForRole(roleSel.value);
  });
  void loadOptionsForRole(roleSel.value);

  return {
    organizationWrap,
    resourceWrap,
    getScopeType() {
      return currentScopeType;
    },
    getScopeUuid() {
      return currentScopeType === "organization" ? null : resourceSel.value.trim() || null;
    },
  };
}

function makeManualScopeControl({ id, ctx, scopeTypeSel }) {
  const resourceSel = makeSelect(id, [], "");
  resourceSel.required = true;
  const resourceWrap = fieldWrap(id, "settings.delegations_scope_uuid", resourceSel);

  async function loadResourceOptions(scopeType) {
    resourceSel.disabled = true;
    replaceSelectOptions(resourceSel, [], "");
    try {
      const buildings = await fetchAllOrgBuildings(ctx);
      if (scopeType === "building") {
        const opts = buildings.map((b) => [b.public_uuid || b.building_uuid, b.name || b.public_uuid]);
        replaceSelectOptions(resourceSel, opts, opts[0]?.[0] || "");
      } else if (scopeType === "unit") {
        const details = await Promise.all(
          buildings.map((b) => fetchBuildingDetail(b.public_uuid || b.building_uuid).catch(() => null)),
        );
        const opts = [];
        for (const d of details) {
          if (!d) continue;
          const bName = d.name || "";
          for (const apt of d.apartments || []) {
            opts.push([apt.public_uuid, bName ? bName + " — " + apt.name : apt.name]);
          }
        }
        replaceSelectOptions(resourceSel, opts, opts[0]?.[0] || "");
      } else if (scopeType === "lease") {
        const leaseLists = await Promise.all(
          buildings.map((b) =>
            fetchLeases({ buildingUuid: b.public_uuid || b.building_uuid })
              .then((vm) => ({ bName: b.name || "", vm }))
              .catch(() => null),
          ),
        );
        const opts = [];
        for (const entry of leaseLists) {
          if (!entry?.vm) continue;
          const leases = [
            ...(Array.isArray(entry.vm.active_leases) ? entry.vm.active_leases : []),
            ...(Array.isArray(entry.vm.past_leases) ? entry.vm.past_leases : []),
          ];
          for (const lease of leases) {
            const label = (lease.tenant_name || t("roles.tenant")) + " — " + (lease.apartment_name || lease.apartment_uuid);
            opts.push([lease.public_uuid, entry.bName ? entry.bName + " · " + label : label]);
          }
        }
        replaceSelectOptions(resourceSel, opts, opts[0]?.[0] || "");
      }
    } finally {
      resourceSel.disabled = resourceSel.options.length === 0;
    }
  }

  scopeTypeSel.addEventListener("change", () => {
    void loadResourceOptions(scopeTypeSel.value);
  });
  void loadResourceOptions(scopeTypeSel.value);

  return {
    resourceWrap,
    getScopeUuid() {
      return resourceSel.value.trim() || null;
    },
  };
}

export function createFormDialog(dialogHost, { id, titleKey, bodyChildren, submitKey, onSubmit }) {
  const host = dialogHost || globalThis.document?.body;
  const errEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const submitBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t(submitKey) });
  const formEl = createEl("form", { className: "stack", novalidate: true }, [
    errEl,
    ...bodyChildren,
    createEl("div", { className: "dialog-footer" }, [
      createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }),
      submitBtn,
    ]),
  ]);
  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id, "aria-labelledby": id + "-title" }, [
      createEl("div", { className: "dialog-header" }, [
        createEl("h2", { id: id + "-title", text: t(titleKey) }),
        createEl("button", { type: "button", className: "btn btn-ghost btn-icon", "data-dialog-close": true, "aria-label": t("actions.close"), text: "×" }),
      ]),
      createEl("div", { className: "dialog-body" }, [formEl]),
    ])
  );
  formEl.addEventListener("submit", async (e) => {
    e.preventDefault();
    errEl.hidden = true;
    await withButtonLock(submitBtn, async () => {
      try {
        await onSubmit();
        closeDialog(dialogEl);
      } catch (err) {
        errEl.textContent = err instanceof Error && !(err instanceof ApiError) ? err.message : errMessage(err);
        errEl.hidden = false;
      }
    });
  });
  host?.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });
  return {
    open(triggerBtn) {
      errEl.hidden = true;
      openDialog(dialogEl, { returnFocusTo: triggerBtn });
    },
    destroy() {
      teardown();
      closeDialog(dialogEl);
      dialogEl.remove();
    },
  };
}

export function openCreateUserDialog({ dialogHost, ctx, onCreated, triggerBtn, registerDialog }) {
  const emailIn = createEl("input", { type: "email", id: "iam-cu-email", required: true });
  const langSel = makeSelect("iam-cu-lang", [["el", "el"], ["en", "en"]], ctx?.profile?.ui_language || "el");
  const phoneIn = createEl("input", { type: "tel", id: "iam-cu-phone", maxlength: "32", placeholder: t("settings.profile_phone_placeholder") });
  const inviteChk = createEl("input", { type: "checkbox", id: "iam-cu-invite", checked: true });
  const passIn = createEl("input", { type: "password", id: "iam-cu-pass", minlength: "8", disabled: true });
  const roleSel = makeSelect("iam-cu-role", ROLES.map((r) => [r, t("roles." + r)]), "tenant");
  const scopeControl = makeRoleBasedScopeControl({ id: "iam-cu-suuid", ctx, roleSel });
  inviteChk.addEventListener("change", () => {
    passIn.disabled = inviteChk.checked;
    if (inviteChk.checked) passIn.value = "";
  });
  const ctrl = createFormDialog(dialogHost, {
    id: "iam-create-user-dialog",
    titleKey: "settings.iam_user_create",
    submitKey: "actions.save",
    bodyChildren: [
      createEl("div", { className: "modal-form-grid" }, [
        fieldWrap("iam-cu-email", "settings.iam_col_email", emailIn),
        fieldWrap("iam-cu-lang", "settings.profile_locale", langSel),
        fieldWrap("iam-cu-phone", "settings.profile_phone", phoneIn),
      ]),
      createEl("label", { className: "row" }, [inviteChk, createEl("span", { text: t("settings.iam_user_send_invite") })]),
      fieldWrap("iam-cu-pass", "settings.iam_user_password_label", passIn),
      createEl("div", { className: "modal-form-grid" }, [
        fieldWrap("iam-cu-role", "settings.delegations_role_label", roleSel),
        scopeControl.organizationWrap,
        scopeControl.resourceWrap,
      ]),
    ],
    async onSubmit() {
      const res = await createIamUser({
        email: emailIn.value.trim(),
        ui_language: langSel.value,
        phone_e164: phoneIn.value.trim() || null,
        send_invite: inviteChk.checked,
        password: inviteChk.checked ? null : passIn.value,
        roles: [{ role: roleSel.value, scope_type: scopeControl.getScopeType(), scope_uuid: scopeControl.getScopeUuid() }],
      });
      showToast(t("settings.iam_user_created"), { variant: "success" });
      await onCreated(res?.invite?.magic_link_url || null);
    },
  });
  registerDialog(ctrl);
  ctrl.open(triggerBtn);
}
export function openGrantRoleDialog({ dialogHost, ctx, users, onGranted, triggerBtn, registerDialog }) {
  const activeUsers = users.filter((u) => !u.is_anonymized && u.is_active);
  const userSel = makeSelect("iam-gr-user", activeUsers.map((u) => [u.public_uuid, u.email]));
  const roleSel = makeSelect("iam-gr-role", ROLES.map((r) => [r, t("roles." + r)]), "building_admin");
  const scopeControl = makeRoleBasedScopeControl({ id: "iam-gr-suuid", ctx, roleSel });
  const roChk = createEl("input", { type: "checkbox", id: "iam-gr-ro" });
  const ctrl = createFormDialog(dialogHost, {
    id: "iam-grant-role-dialog",
    titleKey: "settings.delegations_grant",
    submitKey: "settings.delegations_grant",
    bodyChildren: [
      fieldWrap("iam-gr-user", "settings.delegations_user_label", userSel),
      createEl("div", { className: "modal-form-grid" }, [
        fieldWrap("iam-gr-role", "settings.delegations_role_label", roleSel),
        scopeControl.organizationWrap,
        scopeControl.resourceWrap,
      ]),
      createEl("label", { className: "row" }, [roChk, createEl("span", { text: t("settings.delegations_read_only") })]),
    ],
    async onSubmit() {
      await grantIamRole({
        user_uuid: userSel.value,
        role: roleSel.value,
        scope_type: scopeControl.getScopeType(),
        scope_uuid: scopeControl.getScopeUuid(),
        is_read_only: roChk.checked,
      });
      showToast(t("settings.delegations_granted"), { variant: "success" });
      await onGranted();
    },
  });
  registerDialog(ctrl);
  ctrl.open(triggerBtn);
}
export function openIssueLinkDialog({ dialogHost, ctx, users, onIssued, triggerBtn, registerDialog }) {
  const scopeTypeSel = makeSelect(
    "iam-ml-stype",
    LINK_SCOPES.map((scope) => [scope, t("settings.scope_" + scope)]),
    "building",
  );
  const scopeControl = makeManualScopeControl({ id: "iam-ml-suuid", ctx, scopeTypeSel });
  const roleSel = makeSelect("iam-ml-role", [["", "—"], ["tenant", t("roles.tenant")], ["unit_owner", t("roles.unit_owner")], ["building_admin", t("roles.building_admin")]], "tenant");
  const activeUsers = users.filter((u) => !u.is_anonymized && u.is_active);
  const userSel = makeSelect("iam-ml-user", [["", "—"], ...activeUsers.map((u) => [u.public_uuid, u.email])], "");
  const ttlIn = createEl("input", { type: "text", inputmode: "decimal", id: "iam-ml-ttl", value: "30" });
  const roChk = createEl("input", { type: "checkbox", id: "iam-ml-ro" });
  const ctrl = createFormDialog(dialogHost, {
    id: "iam-issue-link-dialog",
    titleKey: "settings.magic_link_issue",
    submitKey: "settings.magic_link_issue",
    bodyChildren: [
      createEl("div", { className: "modal-form-grid" }, [
        fieldWrap("iam-ml-stype", "settings.magic_link_scope_type", scopeTypeSel),
        scopeControl.resourceWrap,
        fieldWrap("iam-ml-role", "settings.magic_link_role", roleSel),
        fieldWrap("iam-ml-user", "settings.magic_link_user_optional", userSel),
        fieldWrap("iam-ml-ttl", "settings.magic_link_ttl_days", ttlIn),
      ]),
      createEl("label", { className: "row" }, [roChk, createEl("span", { text: t("settings.delegations_read_only") })]),
    ],
    async onSubmit() {
      const parsedTtl = parseDecimalInput(ttlIn.value);
      const ttlDays = parsedTtl ? Math.round(Number(parsedTtl)) : NaN;
      if (!Number.isInteger(ttlDays) || ttlDays < 1 || ttlDays > 365) throw new Error(t("settings.grace_invalid_days"));
      const res = await issueMagicLink({
        scope_type: scopeTypeSel.value,
        scope_uuid: scopeControl.getScopeUuid(),
        role: roleSel.value || null,
        user_uuid: userSel.value || null,
        ttl_days: ttlDays,
        is_read_only: roChk.checked,
      });
      showToast(t("settings.magic_link_issued"), { variant: "success" });
      await onIssued(res?.magic_link_url || null);
    },
  });
  registerDialog(ctrl);
  ctrl.open(triggerBtn);
}
export function openAnonymizeDialog({ dialogHost, userUuid, onDone, triggerBtn, registerDialog }) {
  const ctrl = createFormDialog(dialogHost, {
    id: "iam-anon-" + userUuid,
    titleKey: "settings.iam_anonymize",
    submitKey: "settings.iam_anonymize",
    bodyChildren: [createEl("p", { text: t("settings.iam_anonymize_confirm") })],
    async onSubmit() {
      await anonymizeIamUser(userUuid);
      showToast(t("settings.iam_anonymized"), { variant: "success" });
      await onDone();
    },
  });
  registerDialog(ctrl);
  ctrl.open(triggerBtn);
}