import { ApiError, fetchReserveFundSummary, updateBuilding, withButtonLock } from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { createEl, setChildren, showToast } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";
import { createReserveFundEntryDialog } from "./_building_info_modals.js";

const ENTRY_TYPES = ["contribution", "withdrawal", "offset_recovery", "replenishment"];

function labelFor(key, fallback) {
  const translated = t(key);
  return translated === key ? fallback : translated;
}

function reserveBalance(summary) {
  return summary?.balance || summary || {};
}

function renderReserveTable(entries, currency, lang, canEdit, onEdit) {
  const columns = [
    t("reserve_fund.col_date"),
    t("reserve_fund.col_type"),
    t("reserve_fund.col_party"),
    t("reserve_fund.col_amount"),
    t("reserve_fund.col_source"),
    t("reserve_fund.col_status"),
    t("reserve_fund.col_actions"),
  ];
  const rows = (entries || []).map((entry) => createEl("tr", { "data-reserve-entry-uuid": entry.public_uuid }, [
    createEl("td", { "data-label": columns[0], text: entry.entry_date || t("reserve_fund.not_available") }),
    createEl("td", { "data-label": columns[1], text: labelFor(`reserve_fund.entry_type_${entry.entry_type}`, entry.entry_type) }),
    createEl("td", { "data-label": columns[2], text: labelFor(`reserve_fund.party_type_${entry.party_type}`, entry.party_type) }),
    createEl("td", { className: "num", "data-label": columns[3], text: formatCurrency(entry.amount, entry.currency || currency, lang) }),
    createEl("td", { "data-label": columns[4], text: labelFor(`reserve_fund.source_type_${entry.source_type}`, entry.source_type) }),
    createEl("td", { "data-label": columns[5] }, [
      entry.manual_override
        ? createEl("span", { className: "badge badge-warning", text: t("reserve_fund.manual_override_badge") })
        : createEl("span", { className: "badge badge-neutral", text: t("reserve_fund.automatic_badge") }),
    ]),
    createEl("td", { "data-label": columns[6] }, [
      canEdit && entry.manual_override
        ? createEl("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          text: t("reserve_fund.action_edit"),
          onClick: () => onEdit(entry),
        })
        : createEl("span", { className: "text-xs text-muted", text: t("reserve_fund.not_available") }),
    ]),
  ]));
  return createEl("div", { className: "data-table-wrap" }, [
    createEl("table", { className: "data-table", "data-guide-id": "building-reserve-fund-table" }, [
      createEl("thead", {}, [createEl("tr", {}, columns.map((text) => createEl("th", { text })))]),
      createEl("tbody", {}, rows),
    ]),
  ]);
}

function buildTargetForm({ detail, lang, canEdit, onRefresh }) {
  const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const targetInput = createEl("input", {
    type: "text",
    id: "reserve-fund-target-input",
    inputmode: "decimal",
    disabled: !canEdit,
    placeholder: t("reserve_fund.target_placeholder"),
    value: detail.reserve_fund_target != null
      ? formatDecimalDisplay(detail.reserve_fund_target, lang, { decimals: 2 })
      : "",
  });
  const saveBtn = createEl("button", { type: "submit", className: "btn btn-secondary", text: t("actions.save") });
  const formEl = createEl("form", { className: "stack", "data-guide-id": "building-reserve-fund-target-form", novalidate: true }, [
    errorEl,
    createEl("div", { className: "cluster", style: { alignItems: "flex-end" } }, [
      createEl("div", { className: "field", style: { flex: "1 1 14rem" } }, [
        createEl("label", { for: targetInput.id, text: t("reserve_fund.target_label") }),
        targetInput,
      ]),
      canEdit ? saveBtn : null,
    ]),
  ]);
  formEl.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!canEdit) return;
    errorEl.hidden = true;
    const raw = targetInput.value.trim();
    const parsed = raw ? parseDecimalInput(raw) : null;
    if (raw && (parsed === null || Number(parsed) < 0)) {
      errorEl.textContent = t("reserve_fund.target_invalid");
      errorEl.hidden = false;
      return;
    }
    await withButtonLock(saveBtn, async () => {
      try {
        await updateBuilding(detail.building_uuid, { reserve_fund_target: parsed });
        showToast(t("reserve_fund.target_updated_toast"), { variant: "success" });
        await onRefresh?.();
      } catch (err) {
        errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errorEl.hidden = false;
      }
    });
  });
  return formEl;
}

function renderReserveContent({ summary, entries, targetForm, currency, lang, canEdit, onCreate, onEdit, loading, error }) {
  const balance = reserveBalance(summary);
  const header = createEl("div", { className: "card-header" }, [
    createEl("div", {}, [
      createEl("h2", { text: t("reserve_fund.title") }),
      createEl("p", { className: "text-sm text-secondary", text: t("reserve_fund.subtitle") }),
    ]),
    canEdit
      ? createEl("button", { type: "button", className: "btn btn-primary", text: t("reserve_fund.add_btn"), onClick: onCreate })
      : null,
  ]);
  const metrics = createEl("section", { className: "summary-metrics", "data-guide-id": "building-reserve-fund-summary" }, [
    ["closing_balance", balance.closing_balance],
    ["total_contributions", balance.total_contributions],
    ["total_withdrawals", balance.total_withdrawals],
    ["replenishment_needed", balance.replenishment_needed],
  ].map(([key, amount]) => createEl("div", { className: "summary-metric" }, [
    createEl("span", { className: "text-xs text-secondary", text: t(`reserve_fund.${key}`) }),
    createEl("strong", { className: "num", text: formatCurrency(amount || "0", currency, lang) }),
  ])));
  return createEl("section", { className: "card stack", "data-guide-id": "building-reserve-fund" }, [
    header,
    targetForm,
    metrics,
    error ? createEl("div", { className: "alert alert-danger", role: "alert", text: error }) : null,
    loading
      ? createEl("p", { className: "text-sm text-secondary", text: t("reserve_fund.loading") })
      : entries.length ? renderReserveTable(entries, currency, lang, canEdit, onEdit) : createEl("p", { className: "text-muted", text: t("reserve_fund.empty_state") }),
  ]);
}

export function renderReserveFundSection({ host, detail, canEdit, dialogHost, onRefresh }) {
  const lang = getLanguage();
  const currency = detail.base_currency || "EUR";
  let destroyed = false;
  let state = { summary: detail.reserve_fund || null, entries: [], loading: true, error: "" };
  const dialog = canEdit
    ? createReserveFundEntryDialog({ dialogHost, buildingUuid: detail.building_uuid, onSaved: onRefresh })
    : null;

  const targetForm = buildTargetForm({ detail, lang, canEdit, onRefresh });

  const render = () => {
    if (destroyed) return;
    setChildren(host, [renderReserveContent({
      ...state,
      targetForm,
      currency,
      lang,
      canEdit,
      onCreate: () => dialog?.open(),
      onEdit: (entry) => dialog?.open(entry),
    })]);
  };
  render();
  void fetchReserveFundSummary(detail.building_uuid).then((response) => {
    if (destroyed) return;
    state = { summary: response, entries: response.entries || [], loading: false, error: "" };
    render();
  }).catch((err) => {
    if (destroyed) return;
    state = { ...state, loading: false, error: err instanceof ApiError ? err.userMessage : t("errors.unknown_error") };
    render();
  });
  return () => {
    destroyed = true;
    dialog?.destroy();
  };
}
