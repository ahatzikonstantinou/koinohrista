/* Τρέχουσα κατάσταση ενοικίων και ιστορικό μισθωτηρίων — Vanilla JS ES module */

const qs = (root, selector) => root.querySelector(selector);
const qsa = (root, selector) => [...root.querySelectorAll(selector)];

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

function salutationText(gender, name) {
  if (!name) return "—";
  if (gender === "κυρία") return `την κυρία ${name}`;
  if (gender === "κύριος") {
    const accusative = String(name).replace(/ς(?=\s|$)/g, "");
    return `τον κύριο ${accusative}`;
  }
  return "";
}

function renderRefCodeCell(code) {
  if (!code) return "—";
  return `
    <span class="ref-code-wrap">
      <code class="ref-code-badge">${code}</code>
      <button type="button" class="secondary btn-copy-code" data-copy-code="${code}" title="Αντιγραφή κωδικού">Αντιγραφή</button>
    </span>`;
}

function addTenantsStyles() {
  if (document.querySelector("#tenants-excel-styles")) return;
  const style = document.createElement("style");
  style.id = "tenants-excel-styles";
  style.textContent = `
    .tenants-table { border-collapse: collapse; width: 100%; font-size: 0.88rem; }
    .tenants-table th, .tenants-table td { border: 1px solid #cbd5e1; padding: 7px 10px; white-space: nowrap; }
    .tenants-table thead th { background: #f8fafc; color: #1e293b; font-weight: 600; border-bottom: 2px solid #94a3b8; }
    .tenants-table tr.row-muted td { background-color: #e2e8f0; color: #475569; }
    .tenants-table td.num, .tenants-table th.num { text-align: right; font-variant-numeric: tabular-nums; }
    .tenants-table td.center, .tenants-table th.center { text-align: center; }
    .badge-open { background: #dcfce7; color: #166534; font-weight: 700; }
    .badge-closed { background: #cbd5e1; color: #334155; font-weight: 700; }
  `;
  document.head.append(style);
}

function validateLeaseOverlap(historyList, candidate, excludeId = null) {
  if (candidate.end_date && candidate.end_date < candidate.start_date) {
    return "Η ημερομηνία λήξης δεν μπορεί να είναι προγενέστερη της έναρξης.";
  }
  for (const item of historyList) {
    if (excludeId && Number(item.id) === Number(excludeId)) continue;
    if (Number(item.apartment_id) !== Number(candidate.apartment_id)) continue;

    if (!candidate.end_date && !item.end_date) {
      return `Υπάρχει ήδη ανοιχτό μισθωτήριο για το διαμέρισμα (${item.tenant_name}, από ${formatDate(item.start_date)}).`;
    }
    const startsBeforeItemEnds = !item.end_date || candidate.start_date <= item.end_date;
    const itemStartsBeforeNewEnds = !candidate.end_date || item.start_date <= candidate.end_date;
    if (startsBeforeItemEnds && itemStartsBeforeNewEnds) {
      const endTxt = item.end_date ? formatDate(item.end_date) : "Ανοιχτό";
      return `Οι ημερομηνίες επικαλύπτονται με υπάρχον μισθωτήριο (${item.tenant_name}: ${formatDate(item.start_date)} – ${endTxt}).`;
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
        <div><p class="eyebrow">Διαχείριση</p><h1>Ένοικοι & Μισθωτήρια</h1></div>
        <span class="period-label" data-period-label></span>
      </header>
      <article class="card table-card">
        <h2>Τρέχουσα Κατάσταση (<span data-period-label></span>)</h2>
        <div id="current-leases" style="overflow-x:auto"></div>
      </article>
      <article class="card table-card">
        <h2>Ιστορικό Μισθωτηρίων</h2>
        <form id="lease-form" class="form-card">
          <input type="hidden" name="lease_id" value="">
          <div class="form-grid">
            <label>Οδός (Κτήριο)<select id="lease-building-select" required></select></label>
            <label>Διαμέρισμα<select name="apartment_id" id="lease-apartment-select" required></select></label>
            <label>Γένος<select name="salutation_gender"><option value="κύριος">κύριος</option><option value="κυρία">κυρία</option></select></label>
            <label>Ενοικιαστής<input name="tenant_name" type="text" required></label>
            <label>Μίσθωμα (€)<input name="monthly_rent" type="number" min="0" step="0.01" required></label>
            <label>Έναρξη μίσθωσης<input name="start_date" type="date" required></label>
            <label>Λήξη μίσθωσης<input name="end_date" type="date"></label>
            <label>Σημειώσεις<input name="notes" type="text" placeholder="π.χ. Ιδιοκατοίκηση"></label>
          </div>
          <div style="display:flex; gap:8px; margin-top:8px;">
            <button class="primary" type="submit" id="submit-lease-btn">Προσθήκη συμβολαίου</button>
            <button type="button" class="secondary" id="cancel-edit-lease" hidden>Ακύρωση</button>
          </div>
        </form>
        <div id="lease-history" style="overflow-x:auto; margin-top:14px"></div>
      </article>
    </section>
  `;

  let apartmentsList = [];
  let cachedHistory = [];
  const bSelect = qs(root, "#lease-building-select");
  const aSelect = qs(root, "#lease-apartment-select");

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
      request(`/api/dashboard?year=${p.year}&month=${p.month}`).catch(() => ({ apartments: [] })),
      request("/api/doorbells").catch(() => []),
    ]);
    const ownerMap = new Map((Array.isArray(bells) ? bells : []).map((b) => [Number(b.id), b.owner_name]));
    apartmentsList = (dash.apartments || []).map((a) => ({
      ...a,
      owner_name: ownerMap.get(Number(a.apartment_id)) || "Χατζηκωνσταντίνου Αντώνης",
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
      qs(root, "#current-leases").innerHTML = `<p class="error">${error.message}</p>`;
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
            <th>Οδός</th><th>Διαμέρισμα</th><th class="center">Ανοιχτό / Κλειστό</th>
            <th>Ενοικιαστής</th><th class="center">Έναρξη</th><th class="center">Λήξη</th>
            <th class="num">Ενοίκιο €</th><th>Κωδικός Πληρωμής</th><th>Ιδιοκτήτης</th><th>Προσφώνηση (αιτιατική)</th><th>Σημειώσεις</th>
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
                <td data-label="Οδός">${info.buildingName}</td>
                <td data-label="Διαμέρισμα">${info.apartmentName}</td>
                <td data-label="Κατάσταση" class="center ${status === "Κ" ? "badge-closed" : "badge-open"}">${status}</td>
                <td data-label="Ενοικιαστής">${tenantName}</td>
                <td data-label="Έναρξη" class="center">${hasLease ? formatDate(x.start_date) : ""}</td>
                <td data-label="Λήξη" class="center">${hasLease && x.end_date ? formatDate(x.end_date) : ""}</td>
                <td data-label="Ενοίκιο €" class="num">${!hasLease || isOwnerOcc ? "" : money(x.monthly_rent)}</td>
                <td data-label="Κωδικός Πληρωμής">${!hasLease || isOwnerOcc ? "" : renderRefCodeCell(x.rent_reference_code)}</td>
                <td data-label="Ιδιοκτήτης">${info.ownerName}</td>
                <td data-label="Προσφώνηση">${!hasLease || isOwnerOcc ? "" : salutationText(gender, tenantName)}</td>
                <td data-label="Σημειώσεις">${x.notes || ""}</td>
              </tr>`;
          }).join("")}
        </tbody>
      </table>`;

    qs(root, "#lease-history").innerHTML = `
      <table class="responsive-table tenants-table">
        <thead>
          <tr>
            <th>Γένος</th><th>Ενοικιαστής</th><th>Οδός</th><th>Διαμέρισμα</th>
            <th class="center">Έναρξη</th><th class="center">Λήξη</th>
            <th class="num">Ενοίκιο €</th><th>Κωδικός Πληρωμής</th><th>Σημειώσεις</th><th class="center">Ενέργειες</th>
          </tr>
        </thead>
        <tbody>
          ${cachedHistory.map((x) => {
            const info = resolveAptInfo(x);
            const isOwnerOcc = Boolean(x.is_owner_occupied) || (info.ownerName !== "—" && x.tenant_name === info.ownerName);
            return `
              <tr class="${isOwnerOcc ? "row-muted" : ""}">
                <td data-label="Γένος">${x.salutation_gender || ""}</td>
                <td data-label="Ενοικιαστής">${x.tenant_name ?? "—"}</td>
                <td data-label="Οδός">${info.buildingName}</td>
                <td data-label="Διαμέρισμα">${info.apartmentName}</td>
                <td data-label="Έναρξη" class="center">${formatDate(x.start_date)}</td>
                <td data-label="Λήξη" class="center">${x.end_date ? formatDate(x.end_date) : "Ανοιχτό"}</td>
                <td data-label="Ενοίκιο €" class="num">${money(x.monthly_rent)}</td>
                <td data-label="Κωδικός Πληρωμής">${isOwnerOcc ? "" : renderRefCodeCell(x.rent_reference_code)}</td>
                <td data-label="Σημειώσεις">${x.notes || ""}</td>
                <td data-label="Ενέργειες" class="center">
                  <button type="button" class="secondary edit-lease" data-id="${x.id}">Επεξεργασία</button>
                  <button type="button" class="secondary end-lease" data-id="${x.id}" ${x.end_date ? "disabled" : ""}>Λήξη</button>
                  <button type="button" class="danger delete-lease" data-id="${x.id}">Διαγραφή</button>
                </td>
              </tr>`;
          }).join("")}
        </tbody>
      </table>`;

    qsa(root, ".btn-copy-code").forEach((btn) => btn.addEventListener("click", async () => {
      const code = btn.dataset.copyCode;
      if (!code) return;
      await navigator.clipboard.writeText(code);
      const orig = btn.textContent;
      btn.textContent = "Αντιγράφηκε ✓";
      setTimeout(() => { btn.textContent = orig; }, 1500);
    }));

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
      form.elements.notes.value = lease.notes || "";
      qs(root, "#submit-lease-btn").textContent = "Αποθήκευση αλλαγών";
      qs(root, "#cancel-edit-lease").hidden = false;
      form.scrollIntoView({ behavior: "smooth", block: "center" });
    }));

    qsa(root, ".delete-lease").forEach((btn) => btn.addEventListener("click", async () => {
      if (!confirm("Να διαγραφεί το μισθωτήριο;")) return;
      try {
        await request(`/api/leases/${btn.dataset.id}`, { method: "DELETE" });
        await refresh();
      } catch (err) { alert(err.message); }
    }));

    qsa(root, ".end-lease").forEach((btn) => btn.addEventListener("click", async () => {
      const lease = cachedHistory.find((item) => Number(item.id) === Number(btn.dataset.id));
      const cur = getPeriod();
      const lastDay = String(new Date(cur.year, cur.month, 0).getDate()).padStart(2, "0");
      const endDate = prompt("Ημερομηνία λήξης (ΕΕΕΕ-ΜΜ-ΗΗ)", `${cur.year}-${String(cur.month).padStart(2, "0")}-${lastDay}`);
      if (!endDate) return;
      if (lease) {
        const errMsg = validateLeaseOverlap(cachedHistory, { ...lease, end_date: endDate }, lease.id);
        if (errMsg) { alert(errMsg); return; }
      }
      try {
        await request(`/api/leases/${btn.dataset.id}`, { method: "PUT", body: JSON.stringify({ end_date: endDate }) });
        await refresh();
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
    qs(root, "#submit-lease-btn").textContent = "Προσθήκη συμβολαίου";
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
