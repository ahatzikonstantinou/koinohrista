/**
 * Koinohrista v2 — Connected Utility Supply Accounts Renderer & Actions (Vanilla ES6+).
 * Cohesive internal module imported by `./ingestion.js` (unidirectional DAG).
 * Renders Table-to-Card `<768px` list with `masked_config`, status badges,
 * manual `Sync Now`, `Re-enable`, and `Delete` actions.
 */

import {
  ApiError,
  deleteSupplyAccount,
  syncSupplyAccount,
  unpauseSupplyAccount,
  withButtonLock,
} from "../core/api.js";
import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { createTableWithViewToggle } from "../core/view_mode_toggle.js";
import { createEl, setChildren, showToast } from "../core/ui_primitives.js";
import { formatDecimalDisplay } from "../utils.js";

export const PROVIDER_LABEL_KEYS = {
  gr_dei_common: "ingestion.supply_provider_gr_dei_common",
  gr_eydap_common: "ingestion.supply_provider_gr_eydap_common",
  email_imap: "ingestion.supply_provider_email_imap",
};

export const FIELD_LABEL_KEYS = {
  contract_number: "ingestion.supply_field_contract_number",
  am_prefix: "ingestion.supply_field_am_prefix",
  imap_host: "ingestion.supply_field_imap_host",
  imap_port: "ingestion.supply_field_imap_port",
  username: "ingestion.supply_field_username",
  password: "ingestion.supply_field_password",
  folder: "ingestion.supply_field_folder",
  sender_filter: "ingestion.supply_field_sender_filter",
  subject_filter: "ingestion.supply_field_subject_filter",
  unseen_only: "ingestion.supply_field_unseen_only",
};

export const CATEGORY_LABEL_KEYS = {
  general: "ingestion.category_general",
  electricity: "ingestion.category_electricity",
  water: "ingestion.category_water",
  natural_gas: "ingestion.category_natural_gas",
  heating: "ingestion.category_heating",
  elevator: "ingestion.category_elevator",
  cleaning: "ingestion.category_cleaning",
  maintenance: "ingestion.category_maintenance",
  insurance: "ingestion.category_insurance",
  management: "ingestion.category_management",
  garbage: "ingestion.category_garbage",
  internet: "ingestion.category_internet",
  other: "ingestion.category_other",
};

export function formatProviderLabel(providerCode) {
  const key = PROVIDER_LABEL_KEYS[providerCode];
  return key ? t(key) : String(providerCode || "");
}

export function formatFieldLabel(fieldName) {
  const key = FIELD_LABEL_KEYS[fieldName];
  return key ? t(key) : String(fieldName || "").replace(/_/g, " ");
}

export function formatCategoryLabel(category) {
  const key = CATEGORY_LABEL_KEYS[category];
  return key ? t(key) : String(category || "");
}

function resolveStatusBadge(account) {
  const failures = Number(account.consecutive_failures || 0);
  if (account.last_status === "blocked_captcha") {
    return { className: "badge badge-danger", text: t("ingestion.supply_status_blocked_captcha") };
  }
  if (failures >= 5) {
    return { className: "badge badge-danger num", text: t("ingestion.supply_status_auto_paused", { count: failures }) };
  }
  if (account.last_status === "disabled" || !account.polling_enabled) {
    return { className: "badge badge-neutral", text: t("ingestion.supply_status_disabled") };
  }
  if (account.last_status === "parse_error") {
    return { className: "badge badge-warning num", text: t("ingestion.supply_status_parse_error", { count: Math.max(1, failures) }) };
  }
  if (account.last_status === "no_new_bill") {
    return { className: "badge badge-success", text: t("ingestion.supply_status_no_new_bill") };
  }
  return { className: "badge badge-success", text: t("ingestion.supply_status_ok") };
}

function buildMaskedConfigBadges(maskedConfig) {
  if (!maskedConfig || typeof maskedConfig !== "object") {
    return [];
  }
  const badges = [];
  for (const [key, val] of Object.entries(maskedConfig)) {
    if (key === "password" || key === "unseen_only" || val === null || val === undefined || val === "") {
      continue;
    }
    badges.push(
      createEl("span", {
        className: "badge badge-neutral mono",
        text: `${formatFieldLabel(key)}: ${String(val)}`,
      }),
    );
  }
  return badges;
}

function buildSupplyAccountRow(account, { lang, onSync, onUnpause, onDelete }) {
  const statusInfo = resolveStatusBadge(account);
  const scopeTypeLabel = account.scope_type === "apartment" ? t("ingestion.scope_apartment") : t("ingestion.scope_building");
  const scopeText = account.scope_label ? `${scopeTypeLabel}: ${account.scope_label}` : scopeTypeLabel;

  const scheduleText = account.polling_enabled
    ? t("ingestion.supply_interval_hours", { hours: Number(account.polling_interval_hours || 24) })
    : t("ingestion.supply_polling_off");
  const lastCheckText = account.last_checked_at
    ? t("ingestion.supply_last_checked", { date: formatLocalizedDate(account.last_checked_at, lang) })
    : t("ingestion.supply_never_checked");

  const primaryBtn = account.is_paused
    ? createEl("button", {
        type: "button",
        className: "btn btn-primary",
        text: t("ingestion.supply_unpause"),
        onClick: (ev) => onUnpause?.(account, ev.currentTarget),
      })
    : createEl("button", {
        type: "button",
        className: "btn btn-secondary",
        text: t("ingestion.supply_sync_now"),
        onClick: (ev) => onSync?.(account, ev.currentTarget),
      });

  const deleteBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost",
    text: t("ingestion.supply_delete"),
    onClick: (ev) => onDelete?.(account, ev.currentTarget),
  });

  const maskedBadges = buildMaskedConfigBadges(account.masked_config);
  return createEl("tr", { "data-supply-account-uuid": account.account_uuid }, [
    createEl("td", { "data-label": t("ingestion.supply_col_provider") }, [
      createEl("div", { className: "stack", style: { gap: "var(--space-1)" } }, [
        createEl("strong", { text: formatProviderLabel(account.provider_code) }),
        createEl("span", { className: "text-xs text-secondary", text: formatCategoryLabel(account.supply_category) }),
        maskedBadges.length > 0 ? createEl("div", { className: "supply-masked-list" }, maskedBadges) : null,
      ]),
    ]),
    createEl("td", { "data-label": t("ingestion.supply_col_scope"), text: scopeText }),
    createEl("td", { "data-label": t("ingestion.supply_col_schedule") }, [
      createEl("div", { className: "stack", style: { gap: "var(--space-1)" } }, [
        createEl("span", { className: "text-sm", text: scheduleText }),
        createEl("span", { className: "text-xs text-secondary", text: lastCheckText }),
      ]),
    ]),
    createEl("td", { "data-label": t("ingestion.supply_col_status") }, [
      createEl("span", { className: statusInfo.className, text: statusInfo.text }),
    ]),
    createEl("td", { "data-label": t("ingestion.supply_col_actions") }, [
      createEl("div", { className: "cluster" }, [primaryBtn, deleteBtn]),
    ]),
  ]);
}

/**
 * Build the Connected Supply Accounts card with Table-to-Card responsive table.
 */
export function buildSupplyAccountsSection(accounts, { lang = getLanguage(), onAdd, onSync, onUnpause, onDelete }) {
  const list = Array.isArray(accounts) ? accounts : [];
  const addBtn = createEl("button", {
    type: "button",
    className: "btn btn-primary",
    "data-guide-id": "ingestion-supply-add-btn",
    text: t("ingestion.supply_add_action"),
    onClick: (ev) => onAdd?.(ev.currentTarget),
  });

  const bodyHost = createEl("div", { className: "stack" });
  if (list.length === 0) {
    setChildren(bodyHost, [createEl("p", { className: "text-secondary", text: t("ingestion.supply_empty") })]);
  } else {
    const cols = ["supply_col_provider", "supply_col_scope", "supply_col_schedule", "supply_col_status", "supply_col_actions"];
    const headers = cols.map((key) => createEl("th", { scope: "col", text: t(`ingestion.${key}`) }));
    const rows = list.map((acc) => buildSupplyAccountRow(acc, { lang, onSync, onUnpause, onDelete }));
    setChildren(bodyHost, [
      createTableWithViewToggle({
        tableKey: "ingestion_supplies",
        guideId: "ingestion-supplies-density-toggle",
        tableEl: createEl("div", { className: "data-table-wrap" }, [
          createEl("table", { className: "data-table" }, [
            createEl("thead", {}, [createEl("tr", {}, headers)]),
            createEl("tbody", {}, rows),
          ]),
        ]),
      }),
    ]);
  }

  return createEl("section", { className: "card stack", "data-guide-id": "ingestion-supply-accounts" }, [
    createEl("div", { className: "card-header" }, [
      createEl("div", {}, [
        createEl("div", { className: "cluster" }, [
          createEl("h2", { text: t("ingestion.supply_title") }),
          createEl("span", {
            className: "badge badge-neutral num",
            text: formatDecimalDisplay(list.length, lang, { decimals: 0 }),
          }),
        ]),
        createEl("p", { className: "text-sm text-secondary", text: t("ingestion.supply_subtitle") }),
      ]),
      addBtn,
    ]),
    bodyHost,
  ]);
}

export async function handleSyncSupplyAccount(account, triggerBtn, onChanged) {
  await withButtonLock(triggerBtn, async () => {
    try {
      const res = await syncSupplyAccount(account.account_uuid);
      const count = Array.isArray(res?.ingested_jobs) ? res.ingested_jobs.length : 0;
      if (res?.connector_status === "blocked_captcha") {
        showToast(t("ingestion.supply_sync_blocked_captcha"), { variant: "danger" });
      } else if (res?.auto_paused) {
        showToast(t("ingestion.supply_sync_auto_paused"), { variant: "danger" });
      } else if (count > 0) {
        showToast(t("ingestion.supply_sync_found_bills", { count }), { variant: "success" });
      } else if (res?.connector_status === "parse_error") {
        showToast(t("ingestion.supply_sync_parse_error"), { variant: "warning" });
      } else if (res?.connector_status === "no_new_bill" || (res?.duplicate_count ?? 0) > 0) {
        showToast(t("ingestion.supply_sync_no_new_bills"), { variant: "info" });
      } else {
        showToast(t("ingestion.supply_sync_ok"), { variant: "success" });
      }
      await onChanged?.();
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) {
        showToast(t("ingestion.supply_sync_cooldown"), { variant: "warning" });
        return;
      }
      if (err instanceof ApiError && err.status === 409) {
        showToast(t("ingestion.supply_sync_paused_error"), { variant: "warning" });
        return;
      }
      showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
    }
  });
}

export async function handleUnpauseSupplyAccount(account, triggerBtn, onChanged) {
  await withButtonLock(triggerBtn, async () => {
    try {
      await unpauseSupplyAccount(account.account_uuid);
      showToast(t("ingestion.supply_unpause_success"), { variant: "success" });
      await onChanged?.();
    } catch (err) {
      showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
    }
  });
}

export async function handleDeleteSupplyAccount(account, triggerBtn, onChanged) {
  const confirmFn = globalThis.window?.confirm;
  if (typeof confirmFn === "function" && !confirmFn(t("ingestion.supply_delete_confirm"))) {
    return;
  }
  await withButtonLock(triggerBtn, async () => {
    try {
      await deleteSupplyAccount(account.account_uuid);
      showToast(t("ingestion.supply_delete_success"), { variant: "success" });
      await onChanged?.();
    } catch (err) {
      showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
    }
  });
}