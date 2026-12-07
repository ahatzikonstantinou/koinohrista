/* Τρέχουσα κατάσταση ενοικίων, εγγυήσεις, ανανέωση & ιστορικό μισθωτηρίων — Vanilla JS ES module */
import { t } from "../i18n.js?v=2";
import { getDashboardData } from "../api.js";
import { escapeHTML } from "../utils.js";

const qs = (root, selector) => root.querySelector(selector);
const qsa = (root, selector) => [...root.querySelectorAll(selector)];

function fmtTpl(key, vars = {}) {
  let s = t(key);
  Object.entries(vars).forEach(([k, v]) => {
    s = s.replace(`{${k}}`, String(v));
  });
  return s;
}

async function request(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  if (!response.ok) {
    let msg = `HTTP ${response.status}`;
    try {
      const data = await response.json();
      msg = data.detail || data.message || msg;
    } catch (_) {
      try { msg = (await response.text()) || msg; } catch (_) {}
    }
    throw new Error(msg);
  }
  if (response.status === 204) return null;
  return response.json();
}

function getPeriod() {
  const s = window.appState || window.AppState?.state || window.AppState || {};
  return {
    year: Number(s.year || s.selectedYear || new Date().getFullYear()),
    month: Number(s.month || s.selectedMonth || new Date().getMonth() + 1),
  };
}

function money(v) {
  return new Intl.NumberFormat("el-GR", { style: "currency", currency: "EUR" }).format(Number(v || 0));
}

function formatDate(d) {
  if (!d) return "—";
  const parts = String(d).split("-");
  return parts.length === 3 ? `${parts[2]}/${parts[1]}/${parts[0]}` : d;
}

function nextDayISO(iso) {
  if (!iso) return "";
  const dt = new Date(`${iso}T00:00:00`);
  if (Number.isNaN(dt.getTime())) return "";
  dt.setDate(dt.getDate() + 1);
  return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")}`;
}

function salutationText(gender, name) {
  if (!name) return "—";
  if (gender === "κυρία") return `την κυρία ${name}`;
  if (gender === "κύριος") {
    const accusative = String(name).replace(/ς(?=\s|$)/g, "");
    return `τον κύριο ${accusative}`;
  }
  return "";
}

function depositStatusLabel(status) {
  if (status === "transferred") return t("ten_deposit_status_transferred");
  if (status === "settled") return t("ten_deposit_status_settled");
  return t("ten_deposit_status_held");
}

function renderDepositCell(lease) {
  const amt = Number(lease.deposit_amount || 0);
  const ded = Number(lease.deposit_deducted_amount || 0);
  const ret = Number(lease.deposit_returned_amount || 0);
  const oilRef = Number(lease.oil_refund_amount || 0);
  if (amt <= 0 && ded <= 0 && ret <= 0 && oilRef <= 0) return "—";
  const st = lease.deposit_status || "held";
  const pillCls = st === "settled" ? "dep-settled" : st === "transferred" ? "dep-transferred" : "dep-held";
  const extras = [];
  if (ded > 0) extras.push(`${t("ten_deposit_deducted")}: ${money(ded)}`);
  if (ret > 0) extras.push(`${t("ten_deposit_returned")}: ${money(ret)}`);
  if (oilRef > 0) extras.push(`${t("ten_oil_refund_short")}: ${money(oilRef)}`);
  return `
    <div><strong>${money(amt)}</strong> <span class="dep-pill ${pillCls}">${escapeHTML(depositStatusLabel(st))}</span></div>
    ${extras.length ? `<div class="muted" style="font-size:0.75rem">${escapeHTML(extras.join(" · "))}</div>` : ""}`;
}

function renderFinalBalance(val) {
  if (val == null || val === "") return "—";
  const n = Number(val);
  if (Math.abs(n) < 0.005) return `<span class="muted">${money(0)}</span>`;
  const color = n > 0 ? "#b91c1c" : "#15803d";
  const prefix = n > 0 ? "+" : "";
  return `<strong style="color:${color}">${prefix}${money(n)}</strong>`;
}

function addTenantsStyles() {
  if (document.querySelector("#tenants-excel-styles")) return;
  const style = document.createElement("style");
  style.id = "tenants-excel-styles";
  style.textContent = `
    .tenants-table { border-collapse: collapse; width: 100%; font-size: 0.86rem; }
    .tenants-table th, .tenants-table td { border: 1px solid #cbd5e1; padding: 7px 9px; white-space: nowrap; }
    .tenants-table thead th { background: #f8fafc; color: #1e293b; font-weight: 600; border-bottom: 2px solid #94a3b8; }
    .tenants-table tr.row-muted td { background-color: #e2e8f0; color: #475569; }
    .tenants-table td.num, .tenants-table th.num { text-align: right; font-variant-numeric: tabular-nums; }
    .tenants-table td.center, .tenants-table th.center { text-align: center; }
    .badge-open { background: #dcfce7; color: #166534; font-weight: 700; }
    .badge-closed { background: #cbd5e1; color: #334155; font-weight: 700; }
    .dep-pill { display: inline-block; padding: 1px 7px; border-radius: 999px; font-size: 0.72rem; font-weight: 600; }
    .dep-held { background: #dbeafe; color: #1e40af; }
    .dep-transferred { background: #ede9fe; color: #5b21b6; }
    .dep-settled { background: #dcfce7; color: #166534; }
    .ten-deposit-fieldset { border: 1px solid #cbd5e1; border-radius: 8px; padding: 10px 12px; margin-top: 10px; background: #f8fafc; }
    .ten-deposit-fieldset legend { font-weight: 600; font-size: 0.86rem; padding: 0 6px; color: #334155; }
    .ten-actions { display: flex; flex-wrap: wrap; gap: 4px; justify-content: center; }
    dialog.ten-dialog { border: 1px solid #cbd5e1; border-radius: 12px; padding: 18px 20px; max-width: 540px; width: calc(100% - 24px); box-shadow: 0 18px 40px rgba(15,23,42,0.22); }
    dialog.ten-dialog::backdrop { background: rgba(15, 23, 42, 0.45); }
    .ten-dialog-info { background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 8px; padding: 10px 12px; margin: 10px 0; font-size: 0.86rem; }
  `;
  document.head.append(style);
}

function validateLeaseOverlap(historyList, candidate, excludeId = null) {
  if (candidate.end_date && candidate.end_date < candidate.start_date) {
    return t("ten_err_end_before_start");
  }
  for (const item of historyList) {
    if (excludeId && Number(item.id) === Number(excludeId)) continue;
    if (Number(item.apartment_id) !== Number(candidate.apartment_id)) continue;

    if (!candidate.end_date && !item.end_date) {
      return fmtTpl("ten_err_open_exists", { name: item.tenant_name, date: formatDate(item.start_date) });
    }
    const startsBeforeItemEnds = !item.end_date || candidate.start_date <= item.end_date;
    const itemStartsBeforeNewEnds = !candidate.end_date || item.start_date <= candidate.end_date;
    if (startsBeforeItemEnds && itemStartsBeforeNewEnds) {
      const endTxt = item.end_date ? formatDate(item.end_date) : t("ten_status_open");
      return fmtTpl("ten_err_overlap", { name: item.tenant_name, start: formatDate(item.start_date), end: endTxt });
    }
  }
  return null;
}

export async function initTenants(root = document.querySelector("#mainContent, main")) {
  if (!root) return;
  addTenantsStyles();

  root.innerHTML = `
    <section class="page tenants-page">
      <header class="page-header">
        <div><p class="eyebrow">${escapeHTML(t("ten_eyebrow"))}</p><h1>${escapeHTML(t("ten_title"))}</h1></div>
        <span class="period-label" data-period-label></span>
      </header>
      <article class="card table-card">
        <h2>${escapeHTML(t("ten_current_title"))} (<span data-period-label></span>)</h2>
        <div id="current-leases" style="overflow-x:auto"></div>
      </article>
      <article class="card table-card">
        <h2>${escapeHTML(t("ten_history_title"))}</h2>
        <form id="lease-form" class="form-card">
          <input type="hidden" name="lease_id" value="">
          <div class="form-grid">
            <label>${escapeHTML(t("ten_building"))}<select id="lease-building-select" required></select></label>
            <label>${escapeHTML(t("ten_apartment"))}<select name="apartment_id" id="lease-apartment-select" required></select></label>
            <label>${escapeHTML(t("ten_gender"))}<select name="salutation_gender"><option value="κύριος">${escapeHTML(t("ten_gender_mr"))}</option><option value="κυρία">${escapeHTML(t("ten_gender_ms"))}</option></select></label>
            <label>${escapeHTML(t("ten_tenant"))}<input name="tenant_name" type="text" required></label>
            <label>${escapeHTML(t("ten_rent"))}<input name="monthly_rent" type="number" min="0" step="0.01" required></label>
            <label>${escapeHTML(t("ten_start_date"))}<input name="start_date" type="date" required></label>
            <label>${escapeHTML(t("ten_end_date"))}<input name="end_date" type="date"></label>
            <label>${escapeHTML(t("ten_opening_balance"))}<input name="opening_balance" type="number" step="0.01" value="0"></label>
            <label>${escapeHTML(t("ten_notes"))}<input name="notes" type="text" placeholder="${escapeHTML(t("ten_notes_ph"))}"></label>
          </div>
          <fieldset class="ten-deposit-fieldset">
            <legend>${escapeHTML(t("ten_deposit_section"))}</legend>
            <div class="form-grid">
              <label>${escapeHTML(t("ten_deposit_amount"))}<input name="deposit_amount" type="number" min="0" step="0.01" value="0"></label>
              <label>${escapeHTML(t("ten_deposit_status"))}
                <select name="deposit_status">
                  <option value="held">${escapeHTML(t("ten_deposit_status_held"))}</option>
                  <option value="transferred">${escapeHTML(t("ten_deposit_status_transferred"))}</option>
                  <option value="settled">${escapeHTML(t("ten_deposit_status_settled"))}</option>
                </select>
              </label>
              <label>${escapeHTML(t("ten_deposit_deducted"))}<input name="deposit_deducted_amount" type="number" min="0" step="0.01" value="0"></label>
              <label>${escapeHTML(t("ten_deposit_returned"))}<input name="deposit_returned_amount" type="number" min="0" step="0.01" value="0"></label>
              <label>${escapeHTML(t("ten_deposit_deduction_notes"))}<input name="deposit_deduction_notes" type="text"></label>
            </div>
          </fieldset>
          <div style="display:flex; gap:8px; margin-top:10px;">
            <button class="primary" type="submit" id="submit-lease-btn">${escapeHTML(t("ten_add_lease"))}</button>
            <button type="button" class="secondary" id="cancel-edit-lease" hidden>${escapeHTML(t("ten_cancel"))}</button>
          </div>
        </form>
        <div id="lease-history" style="overflow-x:auto; margin-top:14px"></div>
      </article>
      <dialog id="renew-lease-dialog" class="ten-dialog">
        <h3 style="margin-top:0">${escapeHTML(t("ten_renew_title"))}</h3>
        <p class="muted" style="font-size:0.84rem;margin-top:-6px">${escapeHTML(t("ten_renew_summary"))}</p>
        <div id="renew-lease-info" class="ten-dialog-info"></div>
        <form id="renew-lease-form">
          <input type="hidden" name="lease_id" value="">
          <div class="form-grid">
            <label>${escapeHTML(t("ten_renew_old_end"))}<input name="old_end_date" type="date" required></label>
            <label>${escapeHTML(t("ten_renew_new_start"))}<input name="new_start_date" type="date" required></label>
            <label>${escapeHTML(t("ten_renew_new_end"))}<input name="new_end_date" type="date"></label>
            <label>${escapeHTML(t("ten_renew_new_rent"))}<input name="monthly_rent" type="number" min="0" step="0.01" required></label>
            <label>${escapeHTML(t("ten_renew_add_deposit"))}<input name="additional_deposit" type="number" min="0" step="0.01" value="0"></label>
            <label>${escapeHTML(t("ten_notes"))}<input name="notes" type="text"></label>
          </div>
          <label style="display:flex;align-items:center;gap:8px;margin:10px 0;font-size:0.86rem;cursor:pointer">
            <input type="checkbox" name="carry_balance" checked style="width:auto;margin:0">
            <span>${escapeHTML(t("ten_renew_carry_balance"))}</span>
          </label>
          <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px">
            <button type="button" class="secondary" id="cancel-renew-btn">${escapeHTML(t("ten_cancel"))}</button>
            <button type="submit" class="primary">${escapeHTML(t("ten_renew_confirm"))}</button>
          </div>
        </form>
      </dialog>
    </section>
  `;

  let apartmentsList = [];
  let cachedHistory = [];
  const bSelect = qs(root, "#lease-building-select");
  const aSelect = qs(root, "#lease-apartment-select");
  const renewDialog = qs(root, "#renew-lease-dialog");
  const renewForm = qs(root, "#renew-lease-form");

  function syncApartmentDropdown() {
    const selectedBuilding = bSelect.value;
    aSelect.replaceChildren();
    apartmentsList
      .filter((a) => String(a.building_id) === selectedBuilding)
      .forEach((a) => {
        aSelect.add(new Option(a.apartment_name, String(a.apartment_id)));
      });
  }

  async function loadMetadata() {
    const p = getPeriod();
    const [dash, bells] = await Promise.all([
      getDashboardData(p.year, p.month).catch(() => ({ apartments: [] })),
      request("/api/doorbells").catch(() => []),
    ]);
    const ownerMap = new Map((Array.isArray(bells) ? bells : []).map((b) => [Number(b.id), b.owner_name]));
    apartmentsList = (dash.apartments || []).map((a) => ({
      ...a,
      owner_name: ownerMap.get(Number(a.apartment_id)) || "—",
    }));

    const buildings = new Map();
    apartmentsList.forEach((a) => buildings.set(String(a.building_id), a.building_name));
    bSelect.replaceChildren();
    buildings.forEach((name, id) => bSelect.add(new Option(name, id)));
    syncApartmentDropdown();
  }

  bSelect.addEventListener("change", syncApartmentDropdown);

  function resolveAptInfo(item) {
    const aptId = Number(item.apartment_id ?? 0);
    const aptObj = apartmentsList.find((a) => Number(a.apartment_id) === aptId) || {};
    return {
      aptId,
      buildingName: aptObj.building_name || "—",
      apartmentName: aptObj.apartment_name || (aptId ? `#${aptId}` : "—"),
      ownerName: aptObj.owner_name || "—",
    };
  }

  function openRenewDialog(lease) {
    const info = resolveAptInfo(lease);
    const cur = getPeriod();
    const lastDay = String(new Date(cur.year, cur.month, 0).getDate()).padStart(2, "0");
    const defaultOldEnd = lease.end_date || `${cur.year}-${String(cur.month).padStart(2, "0")}-${lastDay}`;
    const defaultNewStart = nextDayISO(defaultOldEnd);
    const remDeposit = Math.max(
      0,
      Number(lease.deposit_amount || 0) - Number(lease.deposit_deducted_amount || 0) - Number(lease.deposit_returned_amount || 0)
    );

    qs(root, "#renew-lease-info").innerHTML = `
      <div><strong>${escapeHTML(info.buildingName)} · ${escapeHTML(info.apartmentName)}</strong> — ${escapeHTML(lease.tenant_name)}</div>
      <div style="margin-top:4px">${escapeHTML(t("ten_renew_avail_deposit"))}: <strong>${money(remDeposit)}</strong> · ${escapeHTML(t("ten_renew_curr_balance"))}: ${renderFinalBalance(lease.final_end_balance)}</div>
    `;
    renewForm.reset();
    renewForm.elements.lease_id.value = String(lease.id);
    renewForm.elements.old_end_date.value = defaultOldEnd;
    renewForm.elements.new_start_date.value = defaultNewStart;
    renewForm.elements.new_end_date.value = "";
    renewForm.elements.monthly_rent.value = Number(lease.monthly_rent || 0).toFixed(2);
    renewForm.elements.additional_deposit.value = "0.00";
    renewForm.elements.carry_balance.checked = true;
    renewForm.elements.notes.value = lease.notes || "";
    renewDialog.showModal();
  }

  renewForm.elements.old_end_date.addEventListener("change", () => {
    const nxt = nextDayISO(renewForm.elements.old_end_date.value);
    if (nxt) renewForm.elements.new_start_date.value = nxt;
  });

  qs(root, "#cancel-renew-btn").addEventListener("click", () => renewDialog.close());

  renewForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(renewForm);
    const leaseId = Number(fd.get("lease_id"));
    try {
      const res = await request(`/api/leases/${leaseId}/renew`, {
        method: "POST",
        body: JSON.stringify({
          old_end_date: fd.get("old_end_date") || null,
          new_start_date: fd.get("new_start_date"),
          new_end_date: fd.get("new_end_date") || null,
          monthly_rent: Number(fd.get("monthly_rent") || 0),
          additional_deposit: Number(fd.get("additional_deposit") || 0),
          carry_balance: Boolean(renewForm.elements.carry_balance.checked),
          notes: String(fd.get("notes") || "").trim() || null,
        }),
      });
      renewDialog.close();
      alert(fmtTpl("ten_renew_success", {
        deposit: money(res.transferred_deposit),
        balance: money(res.carried_balance),
      }));
      await refresh();
      window.refreshHeaderKpis?.(true);
    } catch (err) {
      alert(err.message);
    }
  });

  async function refresh() {
    const p = getPeriod();
    const asOf = `${p.year}-${String(p.month).padStart(2, "0")}-01`;
    let current = [], history = [];
    try {
      [current, history] = await Promise.all([
        request(`/api/leases/current?as_of=${encodeURIComponent(asOf)}`),
        request("/api/leases/history"),
      ]);
      cachedHistory = history || [];
    } catch (error) {
      qs(root, "#current-leases").innerHTML = `<p class="error">${escapeHTML(error.message)}</p>`;
      return;
    }

    const currentByApt = new Map((current || []).map((x) => [Number(x.apartment_id), x]));
    const rowsSource = apartmentsList.length
      ? apartmentsList.map((apt) => currentByApt.get(Number(apt.apartment_id)) || { apartment_id: apt.apartment_id, status: "Κ" })
      : current;

    const genderByName = new Map();
    cachedHistory.forEach((h) => {
      if (h.tenant_name && h.salutation_gender) {
        genderByName.set(h.tenant_name.trim(), h.salutation_gender);
      }
    });

    qs(root, "#current-leases").innerHTML = `
      <table class="responsive-table tenants-table">
        <thead>
          <tr>
            <th>${escapeHTML(t("ten_street"))}</th><th>${escapeHTML(t("ten_apartment"))}</th><th class="center">${escapeHTML(t("ten_status_col"))}</th>
            <th>${escapeHTML(t("ten_tenant"))}</th><th class="center">${escapeHTML(t("ten_start_short"))}</th><th class="center">${escapeHTML(t("ten_end_short"))}</th>
            <th class="num">${escapeHTML(t("ten_rent_col"))}</th><th>${escapeHTML(t("ten_deposit_col"))}</th><th>${escapeHTML(t("ten_owner"))}</th>
            <th>${escapeHTML(t("ten_salutation"))}</th><th>${escapeHTML(t("ten_notes"))}</th>
          </tr>
        </thead>
        <tbody>
          ${rowsSource.map((x) => {
            const info = resolveAptInfo(x);
            const hasLease = Boolean(x.tenant_name && x.status !== "Κ");
            const status = hasLease ? "Α" : "Κ";
            const tenantName = hasLease ? x.tenant_name : info.ownerName;
            const isOwnerOcc = Boolean(x.is_owner_occupied) || (info.ownerName !== "—" && tenantName === info.ownerName);
            const isMuted = status === "Κ" || isOwnerOcc;
            const gender = x.salutation_gender || genderByName.get(String(tenantName).trim()) || "";
            return `
              <tr class="${isMuted ? "row-muted" : ""}">
                <td data-label="${escapeHTML(t("ten_street"))}">${escapeHTML(info.buildingName)}</td>
                <td data-label="${escapeHTML(t("ten_apartment"))}">${escapeHTML(info.apartmentName)}</td>
                <td data-label="${escapeHTML(t("ten_status_col"))}" class="center ${status === "Κ" ? "badge-closed" : "badge-open"}">${status}</td>
                <td data-label="${escapeHTML(t("ten_tenant"))}">${escapeHTML(tenantName)}</td>
                <td data-label="${escapeHTML(t("ten_start_short"))}" class="center">${hasLease ? formatDate(x.start_date) : ""}</td>
                <td data-label="${escapeHTML(t("ten_end_short"))}" class="center">${hasLease && x.end_date ? formatDate(x.end_date) : ""}</td>
                <td data-label="${escapeHTML(t("ten_rent_col"))}" class="num">${!hasLease || isOwnerOcc ? "" : money(x.monthly_rent)}</td>
                <td data-label="${escapeHTML(t("ten_deposit_col"))}">${hasLease ? renderDepositCell(x) : "—"}</td>
                <td data-label="${escapeHTML(t("ten_owner"))}">${escapeHTML(info.ownerName)}</td>
                <td data-label="${escapeHTML(t("ten_salutation"))}">${!hasLease || isOwnerOcc ? "" : escapeHTML(salutationText(gender, tenantName))}</td>
                <td data-label="${escapeHTML(t("ten_notes"))}">${escapeHTML(x.notes || "")}</td>
              </tr>`;
          }).join("")}
        </tbody>
      </table>`;

    qs(root, "#lease-history").innerHTML = `
      <table class="responsive-table tenants-table">
        <thead>
          <tr>
            <th>${escapeHTML(t("ten_gender"))}</th><th>${escapeHTML(t("ten_tenant"))}</th><th>${escapeHTML(t("ten_street"))}</th><th>${escapeHTML(t("ten_apartment"))}</th>
            <th class="center">${escapeHTML(t("ten_start_short"))}</th><th class="center">${escapeHTML(t("ten_end_short"))}</th>
            <th class="num">${escapeHTML(t("ten_rent_col"))}</th><th>${escapeHTML(t("ten_deposit_col"))}</th>
            <th class="num">${escapeHTML(t("ten_final_balance_col"))}</th><th>${escapeHTML(t("ten_notes"))}</th><th class="center">${escapeHTML(t("ten_actions"))}</th>
          </tr>
        </thead>
        <tbody>
          ${cachedHistory.map((x) => {
            const info = resolveAptInfo(x);
            const isOwnerOcc = Boolean(x.is_owner_occupied) || (info.ownerName !== "—" && x.tenant_name === info.ownerName);
            return `
              <tr class="${isOwnerOcc ? "row-muted" : ""}">
                <td data-label="${escapeHTML(t("ten_gender"))}">${escapeHTML(x.salutation_gender || "")}</td>
                <td data-label="${escapeHTML(t("ten_tenant"))}">${escapeHTML(x.tenant_name ?? "—")}</td>
                <td data-label="${escapeHTML(t("ten_street"))}">${escapeHTML(info.buildingName)}</td>
                <td data-label="${escapeHTML(t("ten_apartment"))}">${escapeHTML(info.apartmentName)}</td>
                <td data-label="${escapeHTML(t("ten_start_short"))}" class="center">${formatDate(x.start_date)}</td>
                <td data-label="${escapeHTML(t("ten_end_short"))}" class="center">${x.end_date ? formatDate(x.end_date) : escapeHTML(t("ten_status_open"))}</td>
                <td data-label="${escapeHTML(t("ten_rent_col"))}" class="num">${money(x.monthly_rent)}</td>
                <td data-label="${escapeHTML(t("ten_deposit_col"))}">${renderDepositCell(x)}</td>
                <td data-label="${escapeHTML(t("ten_final_balance_col"))}" class="num">${renderFinalBalance(x.final_end_balance)}</td>
                <td data-label="${escapeHTML(t("ten_notes"))}">${escapeHTML(x.notes || "")}</td>
                <td data-label="${escapeHTML(t("ten_actions"))}" class="center">
                  <div class="ten-actions">
                    <button type="button" class="secondary edit-lease" data-id="${x.id}">${escapeHTML(t("ten_edit"))}</button>
                    <button type="button" class="secondary renew-lease" data-id="${x.id}">${escapeHTML(t("ten_renew"))}</button>
                    <button type="button" class="secondary end-lease" data-id="${x.id}" ${x.end_date ? "disabled" : ""}>${escapeHTML(t("ten_end"))}</button>
                    <button type="button" class="danger delete-lease" data-id="${x.id}">${escapeHTML(t("ten_delete"))}</button>
                  </div>
                </td>
              </tr>`;
          }).join("")}
        </tbody>
      </table>`;

    qsa(root, ".edit-lease").forEach((btn) => btn.addEventListener("click", () => {
      const lease = cachedHistory.find((item) => Number(item.id) === Number(btn.dataset.id));
      if (!lease) return;
      const aptObj = apartmentsList.find((a) => Number(a.apartment_id) === Number(lease.apartment_id));
      if (aptObj) {
        bSelect.value = String(aptObj.building_id);
        syncApartmentDropdown();
      }
      form.elements.lease_id.value = String(lease.id);
      form.elements.apartment_id.value = String(lease.apartment_id);
      form.elements.salutation_gender.value = lease.salutation_gender || "κύριος";
      form.elements.tenant_name.value = lease.tenant_name || "";
      form.elements.monthly_rent.value = lease.monthly_rent ?? 0;
      form.elements.start_date.value = lease.start_date || "";
      form.elements.end_date.value = lease.end_date || "";
      form.elements.opening_balance.value = Number(lease.opening_balance ?? 0).toFixed(2);
      form.elements.deposit_amount.value = Number(lease.deposit_amount ?? 0).toFixed(2);
      form.elements.deposit_status.value = lease.deposit_status || "held";
      form.elements.deposit_deducted_amount.value = Number(lease.deposit_deducted_amount ?? 0).toFixed(2);
      form.elements.deposit_returned_amount.value = Number(lease.deposit_returned_amount ?? 0).toFixed(2);
      form.elements.deposit_deduction_notes.value = lease.deposit_deduction_notes || "";
      form.elements.notes.value = lease.notes || "";
      qs(root, "#submit-lease-btn").textContent = t("ten_save_changes");
      qs(root, "#cancel-edit-lease").hidden = false;
      form.scrollIntoView({ behavior: "smooth", block: "center" });
    }));

    qsa(root, ".renew-lease").forEach((btn) => btn.addEventListener("click", () => {
      const lease = cachedHistory.find((item) => Number(item.id) === Number(btn.dataset.id));
      if (lease) openRenewDialog(lease);
    }));

    qsa(root, ".delete-lease").forEach((btn) => btn.addEventListener("click", async () => {
      if (!confirm(t("ten_confirm_delete"))) return;
      try {
        await request(`/api/leases/${btn.dataset.id}`, { method: "DELETE" });
        await refresh();
        window.refreshHeaderKpis?.(true);
      } catch (err) { alert(err.message); }
    }));

    qsa(root, ".end-lease").forEach((btn) => btn.addEventListener("click", async () => {
      const lease = cachedHistory.find((item) => Number(item.id) === Number(btn.dataset.id));
      const cur = getPeriod();
      const lastDay = String(new Date(cur.year, cur.month, 0).getDate()).padStart(2, "0");
      const endDate = prompt(t("ten_prompt_end_date"), `${cur.year}-${String(cur.month).padStart(2, "0")}-${lastDay}`);
      if (!endDate) return;
      if (lease) {
        const errMsg = validateLeaseOverlap(cachedHistory, { ...lease, end_date: endDate }, lease.id);
        if (errMsg) { alert(errMsg); return; }
      }
      try {
        await request(`/api/leases/${btn.dataset.id}`, { method: "PUT", body: JSON.stringify({ end_date: endDate }) });
        await refresh();
        window.refreshHeaderKpis?.(true);
      } catch (err) { alert(err.message); }
    }));
  }

  const form = qs(root, "#lease-form");
  function resetLeaseForm() {
    const cur = getPeriod();
    form.reset();
    form.elements.lease_id.value = "";
    syncApartmentDropdown();
    form.elements.start_date.value = `${cur.year}-${String(cur.month).padStart(2, "0")}-01`;
    form.elements.opening_balance.value = "0";
    form.elements.deposit_amount.value = "0";
    form.elements.deposit_status.value = "held";
    form.elements.deposit_deducted_amount.value = "0";
    form.elements.deposit_returned_amount.value = "0";
    qs(root, "#submit-lease-btn").textContent = t("ten_add_lease");
    qs(root, "#cancel-edit-lease").hidden = true;
  }

  qs(root, "#cancel-edit-lease").addEventListener("click", resetLeaseForm);
  resetLeaseForm();

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const raw = Object.fromEntries(new FormData(form));
    const leaseId = raw.lease_id ? Number(raw.lease_id) : null;
    const payload = {
      apartment_id: Number(raw.apartment_id),
      salutation_gender: raw.salutation_gender || null,
      tenant_name: raw.tenant_name.trim(),
      monthly_rent: Number(raw.monthly_rent),
      start_date: raw.start_date,
      end_date: raw.end_date || null,
      opening_balance: Number(raw.opening_balance || 0),
      deposit_amount: Number(raw.deposit_amount || 0),
      deposit_status: raw.deposit_status || "held",
      deposit_deducted_amount: Number(raw.deposit_deducted_amount || 0),
      deposit_returned_amount: Number(raw.deposit_returned_amount || 0),
      deposit_deduction_notes: raw.deposit_deduction_notes?.trim() || null,
      notes: raw.notes?.trim() || null,
    };

    const overlapError = validateLeaseOverlap(cachedHistory, payload, leaseId);
    if (overlapError) {
      alert(overlapError);
      return;
    }

    try {
      await request(leaseId ? `/api/leases/${leaseId}` : "/api/leases", {
        method: leaseId ? "PUT" : "POST",
        body: JSON.stringify(payload),
      });
      resetLeaseForm();
      await refresh();
      window.refreshHeaderKpis?.(true);
    } catch (err) {
      alert(err.message);
    }
  });

  const onPeriod = () => refresh();
  document.addEventListener("periodChanged", onPeriod);
  root.addEventListener("periodChanged", onPeriod);

  await loadMetadata();
  await refresh();

  return () => {
    document.removeEventListener("periodChanged", onPeriod);
    root.removeEventListener("periodChanged", onPeriod);
  };
}

export const mount = initTenants;
export default initTenants;
