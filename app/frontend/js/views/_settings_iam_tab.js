/**
 * Koinohrista v2 — Settings Tab 3: IAM Users, 3-Silo Delegations, Magic Links & Grace Period.
 * Pure Vanilla ES6+, Table-to-Card (<768px) with `data-label`, zero hardcoded UI strings.
 */

import {
  ApiError,
  fetchIamUsers,
  fetchMagicLinks,
  grantGracePeriod,
  patchIamUser,
  revokeIamRole,
  revokeMagicLink,
  rotateMagicLink,
  rotateUserInvite,
  withButtonLock,
} from "../core/api.js";
import { t } from "../core/i18n.js";
import {
  bindCopyHelper,
  canWebShare,
  createEl,
  renderSkeleton,
  setChildren,
  shareContent,
  showToast,
} from "../core/ui_primitives.js";
import { parseDecimalInput } from "../utils.js";
import {
  openAnonymizeDialog,
  openCreateUserDialog,
  openGrantRoleDialog,
  openIssueLinkDialog,
} from "./_settings_iam_modals.js";

const errMessage = (err) => (err instanceof ApiError && err.userMessage ? err.userMessage : t("errors.unknown_error"));
const fieldWrap = (id, key, el) => createEl("div", { className: "field" }, [createEl("label", { for: id, text: t(key) }), el]);

function formatDateShort(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleDateString();
}

function buildCopyLinkBanner(url, onDismiss) {
  const inputEl = createEl("input", { type: "text", readonly: true, value: url, "aria-label": t("settings.magic_link_box_label") });
  const copyBtn = createEl("button", { type: "button", className: "btn btn-secondary", text: t("settings.magic_link_copy") });
  bindCopyHelper(copyBtn, () => inputEl.value);
  const actions = [copyBtn];
  if (canWebShare()) {
    actions.push(
      createEl("button", {
        type: "button",
        className: "btn btn-secondary",
        text: t("settings.magic_link_share"),
        onClick: () => shareContent({ title: t("settings.magic_links_title"), url }),
      }),
    );
  }
  actions.push(createEl("button", { type: "button", className: "btn btn-ghost", "aria-label": t("actions.close"), text: "×", onClick: onDismiss }));
  return createEl("section", { className: "card stack", role: "status", "data-guide-id": "settings-iam-link-box" }, [
    createEl("strong", { text: t("settings.magic_link_box_label") }),
    createEl("div", { className: "cluster" }, [inputEl, ...actions]),
  ]);
}

function renderTable(headers, rows) {
  return createEl("div", { className: "data-table-wrap" }, [
    createEl("table", { className: "data-table" }, [
      createEl("thead", {}, [createEl("tr", {}, headers.map((h) => createEl("th", { text: t(h) })))]),
      createEl("tbody", {}, rows),
    ]),
  ]);
}

function buildUsersSection({ users, isReadOnly, dialogHost, ctx, onReload, registerDialog }) {
  const createBtn = createEl("button", {
    type: "button",
    className: "btn btn-primary",
    disabled: isReadOnly,
    text: t("settings.iam_user_create"),
    onClick: () => openCreateUserDialog({ dialogHost, ctx, onCreated: onReload, triggerBtn: createBtn, registerDialog }),
  });

  const rows = users.map((u) => {
    const rolesBadges = (u.roles || []).map((r) =>
      createEl("span", { className: "status-badge", text: `${t(`roles.${r.role}`)} (${r.scope_label || r.scope_type})` }),
    );
    const statusBadge = createEl("span", {
      className: `status-badge ${u.is_active ? "is-paid" : "is-overdue"}`,
      text: t(u.is_active ? "settings.iam_user_active" : "settings.iam_user_inactive"),
    });
    const disabled = isReadOnly || u.is_anonymized;
    const toggleBtn = createEl("button", {
      type: "button",
      className: "btn btn-secondary",
      disabled,
      text: t(u.is_active ? "settings.iam_user_toggle_deactivate" : "settings.iam_user_toggle_activate"),
      onClick: () =>
        withButtonLock(toggleBtn, async () => {
          try {
            await patchIamUser(u.public_uuid, { is_active: !u.is_active });
            showToast(t("settings.iam_user_saved"), { variant: "success" });
            await onReload(null);
          } catch (err) {
            showToast(errMessage(err), { variant: "danger" });
          }
        }),
    });
    const inviteBtn = createEl("button", {
      type: "button",
      className: "btn btn-secondary",
      disabled,
      text: t("settings.iam_invite_rotate"),
      onClick: () =>
        withButtonLock(inviteBtn, async () => {
          try {
            const res = await rotateUserInvite(u.public_uuid);
            showToast(t("settings.iam_invite_rotated"), { variant: "success" });
            await onReload(res?.magic_link_url || null);
          } catch (err) {
            showToast(errMessage(err), { variant: "danger" });
          }
        }),
    });
    const anonBtn = createEl("button", {
      type: "button",
      className: "btn btn-danger",
      disabled,
      text: t("settings.iam_anonymize"),
      onClick: () => openAnonymizeDialog({ dialogHost, userUuid: u.public_uuid, onDone: () => onReload(null), triggerBtn: anonBtn, registerDialog }),
    });
    return createEl("tr", {}, [
      createEl("td", { "data-label": t("settings.iam_col_email") }, [
        createEl("div", { className: "cluster" }, [
          createEl("span", { text: u.email }),
          ...(u.totp_enabled ? [createEl("span", { className: "status-badge is-paid", text: t("settings.iam_user_2fa_badge") })] : []),
          ...(u.is_anonymized ? [createEl("span", { className: "status-badge", text: t("settings.iam_user_anonymized_badge") })] : []),
        ]),
      ]),
      createEl("td", { "data-label": t("settings.iam_col_roles") }, [createEl("div", { className: "cluster" }, rolesBadges)]),
      createEl("td", { "data-label": t("settings.iam_col_status") }, [statusBadge]),
      createEl("td", { "data-label": t("settings.iam_col_actions") }, [createEl("div", { className: "cluster" }, [toggleBtn, inviteBtn, anonBtn])]),
    ]);
  });

  const body =
    rows.length === 0
      ? createEl("p", { className: "text-secondary", text: t("settings.iam_users_empty") })
      : renderTable(["settings.iam_col_email", "settings.iam_col_roles", "settings.iam_col_status", "settings.iam_col_actions"], rows);

  return createEl("section", { className: "card stack", "data-guide-id": "settings-iam-users" }, [
    createEl("div", { className: "row-between" }, [createEl("h2", { text: t("settings.iam_users_title") }), createBtn]),
    body,
  ]);
}

function buildDelegationsSection({ users, isReadOnly, dialogHost, ctx, onReload, registerDialog }) {
  const grantBtn = createEl("button", {
    type: "button",
    className: "btn btn-secondary",
    disabled: isReadOnly,
    text: t("settings.delegations_grant"),
    onClick: () => openGrantRoleDialog({ dialogHost, ctx, users, onGranted: () => onReload(null), triggerBtn: grantBtn, registerDialog }),
  });
  const rows = [];
  for (const u of users) {
    for (const r of u.roles || []) {
      const revokeBtn = createEl("button", {
        type: "button",
        className: "btn btn-danger",
        disabled: isReadOnly,
        text: t("settings.delegations_revoke"),
        onClick: () =>
          withButtonLock(revokeBtn, async () => {
            try {
              await revokeIamRole(r.role_id);
              showToast(t("settings.delegations_revoked"), { variant: "success" });
              await onReload(null);
            } catch (err) {
              showToast(errMessage(err), { variant: "danger" });
            }
          }),
      });
      rows.push(
        createEl("tr", {}, [
          createEl("td", { "data-label": t("settings.delegations_user_label"), text: u.email }),
          createEl("td", { "data-label": t("settings.delegations_role_label"), text: t(`roles.${r.role}`) }),
          createEl("td", { "data-label": t("settings.delegations_scope_label"), text: `${r.scope_label || r.scope_type}${r.is_read_only ? " (RO)" : ""}` }),
          createEl("td", { "data-label": t("settings.iam_col_actions") }, [revokeBtn]),
        ]),
      );
    }
  }
  const body =
    rows.length === 0
      ? createEl("p", { className: "text-secondary", text: t("settings.delegations_empty") })
      : renderTable(["settings.delegations_user_label", "settings.delegations_role_label", "settings.delegations_scope_label", "settings.iam_col_actions"], rows);
  return createEl("section", { className: "card stack", "data-guide-id": "settings-iam-delegations" }, [
    createEl("div", { className: "row-between" }, [createEl("h2", { text: t("settings.delegations_title") }), grantBtn]),
    body,
  ]);
}

function buildMagicLinksSection({ links, users, isReadOnly, dialogHost, ctx, onReload, registerDialog }) {
  const issueBtn = createEl("button", {
    type: "button",
    className: "btn btn-primary",
    disabled: isReadOnly,
    text: t("settings.magic_link_issue"),
    onClick: () => openIssueLinkDialog({ dialogHost, ctx, users, onIssued: onReload, triggerBtn: issueBtn, registerDialog }),
  });
  const rows = links.map((lnk) => {
    const rotateBtn = createEl("button", {
      type: "button",
      className: "btn btn-secondary",
      disabled: isReadOnly,
      text: t("settings.magic_link_rotate_btn"),
      onClick: () =>
        withButtonLock(rotateBtn, async () => {
          try {
            const res = await rotateMagicLink(lnk.magic_link_uuid);
            showToast(t("settings.magic_link_issued"), { variant: "success" });
            await onReload(res?.magic_link_url || null);
          } catch (err) {
            showToast(errMessage(err), { variant: "danger" });
          }
        }),
    });
    const revokeBtn = createEl("button", {
      type: "button",
      className: "btn btn-danger",
      disabled: isReadOnly,
      text: t("settings.magic_link_revoke"),
      onClick: () =>
        withButtonLock(revokeBtn, async () => {
          try {
            await revokeMagicLink(lnk.magic_link_uuid);
            showToast(t("settings.magic_link_revoked"), { variant: "success" });
            await onReload(null);
          } catch (err) {
            showToast(errMessage(err), { variant: "danger" });
          }
        }),
    });
    return createEl("tr", {}, [
      createEl("td", { "data-label": t("settings.delegations_scope_label"), text: lnk.scope_label || lnk.scope_type }),
      createEl("td", { "data-label": t("settings.delegations_role_label"), text: lnk.role ? t(`roles.${lnk.role}`) : "—" }),
      createEl("td", { "data-label": t("settings.iam_col_status"), text: t("settings.magic_link_expires", { date: formatDateShort(lnk.expires_at) }) }),
      createEl("td", { "data-label": t("settings.iam_col_actions") }, [createEl("div", { className: "cluster" }, [rotateBtn, revokeBtn])]),
    ]);
  });
  const body =
    rows.length === 0
      ? createEl("p", { className: "text-secondary", text: t("settings.magic_links_empty") })
      : renderTable(["settings.delegations_scope_label", "settings.delegations_role_label", "settings.iam_col_status", "settings.iam_col_actions"], rows);
  return createEl("section", { className: "card stack", "data-guide-id": "settings-iam-magic-links" }, [
    createEl("div", { className: "row-between" }, [createEl("h2", { text: t("settings.magic_links_title") }), issueBtn]),
    body,
  ]);
}

function buildGraceSection({ ctx, onRefresh }) {
  const errEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const daysIn = createEl("input", { type: "text", inputmode: "decimal", id: "iam-grace-days", value: "14" });
  const reasonIn = createEl("input", { type: "text", id: "iam-grace-reason", minlength: "3", maxlength: "500", placeholder: t("settings.grace_reason_placeholder") });
  const submitBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("settings.grace_grant_btn") });
  const formEl = createEl("form", { className: "stack", novalidate: true }, [
    errEl,
    createEl("div", { className: "modal-form-grid" }, [
      fieldWrap("iam-grace-days", "settings.grace_days_label", daysIn),
      fieldWrap("iam-grace-reason", "settings.grace_reason_label", reasonIn),
    ]),
    createEl("div", { className: "row-end" }, [submitBtn]),
  ]);
  formEl.addEventListener("submit", async (e) => {
    e.preventDefault();
    errEl.hidden = true;
    const parsed = parseDecimalInput(daysIn.value);
    const days = parsed ? Math.round(Number(parsed)) : NaN;
    if (!Number.isInteger(days) || days < 1 || days > 365) {
      errEl.textContent = t("settings.grace_invalid_days");
      errEl.hidden = false;
      return;
    }
    await withButtonLock(submitBtn, async () => {
      try {
        await grantGracePeriod(ctx.organization_uuid, { days, reason: reasonIn.value.trim() });
        showToast(t("settings.grace_granted"), { variant: "success" });
        if (typeof onRefresh === "function") await onRefresh();
      } catch (err) {
        errEl.textContent = errMessage(err);
        errEl.hidden = false;
      }
    });
  });
  return createEl("section", { className: "card stack", "data-guide-id": "settings-iam-grace" }, [
    createEl("h2", { text: t("settings.grace_title") }),
    formEl,
  ]);
}

export function renderSettingsIamTab({ host, ctx, dialogHost = null, isReadOnly = false, onRefresh = null }) {
  if (!host) return () => {};
  const caps = ctx?.capabilities || {};
  let destroyed = false;
  let controller = null;
  let issuedUrl = null;
  const dialogs = [];
  const clearDialogs = () => {
    while (dialogs.length) dialogs.pop()?.destroy();
  };

  async function load(newIssuedUrl = issuedUrl) {
    if (destroyed) return;
    issuedUrl = newIssuedUrl;
    controller?.abort();
    controller = new AbortController();
    clearDialogs();
    renderSkeleton(host, 2, "card");
    try {
      const [usersRes, linksRes] = await Promise.all([
        caps.can_manage_org_users || caps.can_manage_delegations ? fetchIamUsers({}, { signal: controller.signal }) : Promise.resolve({ users: [] }),
        caps.can_manage_magic_links ? fetchMagicLinks({}, { signal: controller.signal }) : Promise.resolve({ magic_links: [] }),
      ]);
      if (destroyed) return;
      const users = usersRes?.users || [];
      const links = linksRes?.magic_links || [];
      const nodes = [];
      if (issuedUrl) nodes.push(buildCopyLinkBanner(issuedUrl, () => load(null)));
      if (caps.can_manage_org_users) nodes.push(buildUsersSection({ users, isReadOnly, dialogHost, ctx, onReload: load, registerDialog: (d) => dialogs.push(d) }));
      if (caps.can_manage_delegations) nodes.push(buildDelegationsSection({ users, isReadOnly, dialogHost, ctx, onReload: load, registerDialog: (d) => dialogs.push(d) }));
      if (caps.can_manage_magic_links) nodes.push(buildMagicLinksSection({ links, users, isReadOnly, dialogHost, ctx, onReload: load, registerDialog: (d) => dialogs.push(d) }));
      if (caps.can_grant_grace_period) nodes.push(buildGraceSection({ ctx, onRefresh }));
      setChildren(host, nodes);
    } catch (err) {
      if (destroyed || err?.name === "AbortError") return;
      setChildren(host, [createEl("div", { className: "alert alert-danger", role: "alert", text: errMessage(err) })]);
    }
  }

  void load(null);
  return () => {
    destroyed = true;
    controller?.abort();
    clearDialogs();
  };
}
