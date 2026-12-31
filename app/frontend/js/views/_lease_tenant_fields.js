import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { createEl, setChildren } from "../core/ui_primitives.js";
import { formatDecimalDisplay } from "../utils.js";
import { makeField } from "./_lease_terms_fields.js";

const TOTAL = 1000000;

function percentageUnits(value) {
  const normalized = value.trim().replace(",", ".");
  if (!/^\d{1,3}(\.\d{1,4})?$/.test(normalized)) return 0;
  const [whole, fraction = ""] = normalized.split(".");
  return Number(whole) * 10000 + Number(fraction.padEnd(4, "0"));
}

export function leaseTenantHistory(payers, startDate, { framed = false } = {}) {
  if (!payers.length) return null;
  return createEl("details", framed ? { className: "card" } : {}, [
    createEl("summary", { text: t("leases.tenant_history") }),
    createEl("ul", {}, payers.map((payer) => createEl("li", {
      text: t("leases.tenant_history_row", {
        name: payer.payer_name, share: formatDecimalDisplay(payer.split_value, getLanguage()),
        from: formatLocalizedDate(payer.valid_from || startDate),
        to: payer.valid_to ? formatLocalizedDate(payer.valid_to) : t("leases.open_ended"),
      }),
    }))),
  ]);
}

export function createLeaseTenantFields({ lease, propertyToday, onChange }) {
  const propertyDay = !lease || propertyToday < lease.start_date ? lease?.start_date || propertyToday
    : propertyToday > (lease.end_date || propertyToday) ? lease.end_date : propertyToday;
  const contractual = (lease?.payers || []).filter((payer) =>
    ["primary_tenant", "roommate"].includes(payer.payer_role) && ["rent", "all"].includes(payer.charge_category)
  );
  const latestStart = contractual.reduce((latest, payer) =>
    payer.is_active && payer.valid_from > latest ? payer.valid_from : latest, lease?.start_date || propertyDay);
  const day = latestStart > propertyDay ? latestStart : propertyDay;
  const current = contractual.filter((payer) =>
    (payer.is_active || payer.valid_to) && (!payer.valid_from || payer.valid_from <= day)
    && (!payer.valid_to || day < payer.valid_to)
  );
  const rows = current.map((payer) => ({
    uuid: payer.public_uuid, name: payer.payer_name, email: payer.contact_email || "",
    phone: payer.contact_phone || "", share: String(payer.split_value), linked: payer.has_linked_records, expanded: false,
  }));
  const fresh = () => ({ name: "", email: "", phone: "", share: "", expanded: true });
  if (!rows.length) rows.push({ ...fresh(), name: lease?.tenant_name === "—" ? "" : lease?.tenant_name || "", share: "100" });
  const currentIds = new Set(current.map((payer) => payer.public_uuid));
  const previous = contractual.filter((payer) => !currentIds.has(payer.public_uuid));
  const host = createEl("div", { className: "stack" });
  const total = createEl("p", { className: "text-sm", "aria-live": "polite" });
  const compositionLocked = Boolean(lease && (lease.issued_rent_coverage_to || latestStart > lease.start_date));
  let changed = false;
  const button = (key, onClick) => createEl("button", {
    type: "button", className: "btn btn-secondary btn-sm", text: t(key), onClick,
  });
  const add = button("leases.tenant_add", () => {
    rows.push(fresh());
    render();
    markChanged();
  });
  const equal = button("leases.equal_shares", () => {
    const each = Math.floor(TOTAL / rows.length / 100) * 100;
    rows.forEach((row, index) => {
      row.share = String((index === rows.length - 1 ? TOTAL - each * index : each) / 10000);
    });
    render();
    markChanged();
  });
  function markChanged() {
    changed = true;
    onChange?.();
    renderTotal();
  }
  function renderTotal() {
    const units = rows.reduce((sum, row) => sum + percentageUnits(row.share), 0);
    total.textContent = t("leases.tenant_total", {
      total: formatDecimalDisplay(units / 10000, getLanguage(), { decimals: units % 100 ? 4 : 2 }),
    });
    equal.hidden = rows.length < 2;
  }
  function render() {
    setChildren(host, rows.map((row, index) => {
      const summaryText = () => row.name.trim()
        ? [row.name, row.share && `${row.share}%`].filter(Boolean).join(" · ")
        : t("leases.tenant_full_name");
      const summary = createEl("summary", { text: summaryText() });
      const field = (key, label, attrs = {}) => {
        const id = `lease-tenant-${index}-${key}`;
        const input = createEl("input", { type: "text", id, value: row[key], ...attrs });
        input.addEventListener("input", () => {
          row[key] = input.value;
          summary.textContent = summaryText();
          markChanged();
        });
        return makeField(id, t(label), input);
      };
      const remove = button("actions.delete", () => {
        rows.splice(index, 1);
        if (rows.length === 1) rows[0].share = "100";
        render();
        markChanged();
      });
      remove.disabled = rows.length === 1 || row.linked;
      const details = createEl("details", { className: "card", open: row.expanded }, [
        summary,
        createEl("div", { className: "stack" }, [
        field("name", "leases.tenant_full_name", { required: true, maxlength: "200", readonly: compositionLocked }),
        createEl("div", { className: "form-grid-2" }, [
          field("email", "leases.tenant_email", { type: "email", maxlength: "254" }),
          field("phone", "leases.tenant_phone", { type: "tel", maxlength: "64" }),
        ]),
        field("share", "leases.tenant_percentage", { inputmode: "decimal", readonly: compositionLocked || rows.length === 1 }),
        !compositionLocked && remove,
        !compositionLocked && row.linked && createEl("p", { className: "field-hint", text: t("leases.tenant_delete_protected") }),
        ]),
      ]);
      details.addEventListener("toggle", () => { row.expanded = details.open; });
      return details;
    }));
    renderTotal();
  }
  render();
  return {
    hasCompositionChanges() {
      return rows.length !== current.length || rows.some((row, index) =>
        row.uuid !== current[index]?.public_uuid || row.name.trim() !== current[index]?.payer_name
        || percentageUnits(row.share) !== percentageUnits(String(current[index]?.split_value ?? "")),
      );
    },
    element: createEl("section", { className: "stack" }, [
      createEl("h3", { text: t("leases.tenants_heading") }),
      lease && day > propertyDay && createEl("p", {
        className: "field-hint", text: t("leases.tenant_pending_composition", { date: formatLocalizedDate(day) }),
      }),
      host, total,
      !compositionLocked && createEl("div", { className: "cluster" }, [add, equal]),
      lease && leaseTenantHistory(previous, lease.start_date, { framed: true }),
    ]),
    validationIssue() {
      if (lease && !changed) return null;
      const missingName = rows.findIndex((row) => !row.name.trim());
      if (missingName !== -1) return {
        message: t("leases.tenant_name_required"),
        field: host.querySelector(`#lease-tenant-${missingName}-name`),
      };
      const invalidShare = rows.findIndex((row) => {
        const units = percentageUnits(row.share);
        return units <= 0 || units > TOTAL;
      });
      if (invalidShare !== -1 || rows.reduce((sum, row) => sum + percentageUnits(row.share), 0) !== TOTAL) {
        return {
          message: t("leases.tenant_share_error"),
          field: host.querySelector(`#lease-tenant-${invalidShare === -1 ? rows.length - 1 : invalidShare}-share`),
        };
      }
      return null;
    },
    payload() {
      if (lease && !changed) return {};
      return {
        tenants: rows.map((row) => ({
          ...(row.uuid ? { public_uuid: row.uuid } : {}),
          full_name: row.name.trim(), contact_email: row.email.trim() || null,
          contact_phone: row.phone.trim() || null, percentage: String(percentageUnits(row.share) / 10000),
        })),
      };
    },
  };
}
