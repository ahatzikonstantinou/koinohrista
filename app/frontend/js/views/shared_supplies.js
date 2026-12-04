const fmt = new Intl.NumberFormat('el-GR', { style: 'currency', currency: 'EUR' });
const money = (v, blank = false) => (v == null || v === '' || (blank && Math.abs(Number(v)) < 0.005)) ? '—' : fmt.format(Number(v));
const fmtDate = (iso) => (!iso ? '—' : String(iso).split('-').reverse().join('/'));

async function api(url, options) {
  const r = await fetch(url, options);
  if (!r.ok) {
    let msg = await r.text();
    try { const j = JSON.parse(msg); if (j.detail) msg = j.detail; } catch (_) {}
    throw new Error(msg || `HTTP ${r.status}`);
  }
  return r.status === 204 ? null : r.json();
}

function addStyles() {
  if (document.querySelector('#shared-supply-styles')) return;
  const s = document.createElement('style');
  s.id = 'shared-supply-styles';
  s.textContent = `
    .ss-tabs { display:flex; gap:8px; margin-bottom:14px; flex-wrap:wrap; }
    .ss-form .form-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(175px, 1fr)); gap:10px 14px; align-items:end; margin-bottom:12px; }
    .ss-form label { display:flex; flex-direction:column; gap:4px; font-size:0.84rem; }
    .ss-form input, .ss-form select { width:100%; box-sizing:border-box; }
    .ss-table { border-collapse:collapse; width:100%; font-size:0.83rem; }
    .ss-table th, .ss-table td { border:1px solid #cbd5e1; padding:6px 8px; white-space:nowrap; }
    .ss-table td { background:#ffffff; }
    .g-cat { background:#1e40af; color:#fff; text-align:center; }
    .g-sub { background:#dbeafe; color:#1e3a8a; text-align:center; }
    .g-leaf { background:#f1f5f9; color:#1e293b; text-align:center; border-bottom:2px solid #64748b !important; }
    .sec-start { border-left:2px solid #475569 !important; }
    .helper-cell { background:#f1f5f9 !important; color:#334155; }
    .num { text-align:right; font-variant-numeric:tabular-nums; } .center { text-align:center; }
    tr.row-highlight td { outline:2px solid #2563eb; background:#eff6ff !important; }
    .member-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(220px, 1fr)); gap:8px; margin:10px 0; }
    .member-item { display:flex; align-items:center; gap:8px; border:1px solid #cbd5e1; padding:6px 10px; border-radius:6px; background:#f8fafc; }
  `;
  document.head.append(s);
}

export async function initSharedSupplies(container = document.querySelector('#mainContent, main')) {
  if (!container) return;
  addStyles();
  const s = window.appState || window.AppState || {};
  const defDate = `${s.year || new Date().getFullYear()}-${String(s.month || new Date().getMonth() + 1).padStart(2, '0')}-01`;

  let buildings = [], apartments = [], supplyTypes = [], meterTypes = [], supplies = [];
  let selectedSupplyId = null, activeTab = 'bills', editingBillId = null, editingSupplyId = null;

  async function loadAll() {
    [buildings, apartments, supplyTypes, meterTypes, supplies] = await Promise.all([
      api('/api/buildings'), api('/api/apartments'), api('/api/supply-types'),
      api('/api/meter-types'), api('/api/shared-supplies'),
    ]);
    if (!selectedSupplyId || !supplies.some((x) => x.id === selectedSupplyId)) {
      selectedSupplyId = supplies[0]?.id || null;
    }
  }

  function renderShell() {
    container.innerHTML = `
      <section class="page gas-page">
        <div class="page-header">
          <div><p class="eyebrow">Κοινόχρηστα</p><h1>Κοινές Παροχές & Μετρητές</h1></div>
          <div>
            <button type="button" id="ss-help-btn" class="btn btn-secondary" style="border-radius:50%;width:34px;height:34px;padding:0;font-weight:700" title="Επεξήγηση υπολογισμού">?</button>
          </div>
        </div>
        <div class="tabs">
          <button type="button" class="tab ${activeTab === 'bills' ? 'active' : ''}" data-tab="bills">Λογαριασμοί & Κατανομή</button>
          <button type="button" class="tab ${activeTab === 'setup' ? 'active' : ''}" data-tab="setup">Ρολόγια, Παροχές & Μετρητές</button>
        </div>
        <div id="ss-body"></div>
      </section>`;
    container.querySelectorAll('[data-tab]').forEach((b) => b.addEventListener('click', () => {
      activeTab = b.dataset.tab; renderShell();
    }));
    container.querySelector('#ss-help-btn').addEventListener('click', () => {
      const dlg = document.createElement('dialog');
      dlg.style.cssText = 'border:1px solid #94a3b8;border-radius:10px;padding:18px;max-width:520px;width:92%';
      dlg.innerHTML = `<h3 style="margin-top:0">Επεξήγηση Επιμερισμού & Μετρήσεων</h3>
        <p data-i18n-html="ss_help_body" style="font-size:0.9rem;line-height:1.58;color:#334155">
          • <strong>Λογαριασμοί «Έναντι»:</strong> Η κατανάλωση υπολογίζεται από την <strong>αμέσως προηγούμενη μέτρηση</strong> (ανεξαρτήτως αν ο προηγούμενος λογαριασμός ήταν Έναντι ή Εκκαθαριστικός).<br><br>
          • <strong>«Εκκαθαριστικοί» λογαριασμοί:</strong> Η κατανάλωση υπολογίζεται από τον <strong>προηγούμενο Εκκαθαριστικό λογαριασμό</strong>, ώστε να αποτυπώνεται η συνολική πραγματική κατανάλωση της εκκαθαριστικής περιόδου.<br><br>
          • <strong>Αναλογία:</strong> Το ποσό του λογαριασμού μοιράζεται στα συμμετέχοντα διαμερίσματα ανάλογα με το ποσοστό της κατανάλωσής τους (ή βάσει σταθερών ποσοστών, αν η παροχή δεν έχει μετρητή).
        </p>
        <div style="text-align:right;margin-top:12px"><button type="button" class="btn">Κλείσιμο</button></div>`;

      document.body.append(dlg);
      dlg.querySelector('button').addEventListener('click', () => { dlg.close(); dlg.remove(); });
      dlg.showModal();
    });
    if (activeTab === 'bills') renderBillsTab(); else renderSetupTab();
  }

  async function renderBillsTab() {
    const body = container.querySelector('#ss-body');
    if (!supplies.length) {
      body.innerHTML = '<div class="card"><p>Δεν υπάρχει ακόμα κοινή παροχή. Μεταβείτε στην καρτέλα «Ρολόγια, Παροχές & Μετρητές» για να δημιουργήσετε μία.</p></div>';
      return;
    }
    const sup = supplies.find((x) => x.id === selectedSupplyId) || supplies[0];
    selectedSupplyId = sup.id;
    const bills = await api(`/api/shared-supplies/${sup.id}/bills`);
    const members = sup.members || [];
    const n = members.length;

    body.innerHTML = `
      <div class="card" style="margin-bottom:12px;display:flex;gap:12px;align-items:center;flex-wrap:wrap">
        <label style="font-weight:600">Επιλογή Ρολογιού / Παροχής:
          <select id="ss-select" style="margin-left:8px;padding:6px 10px">
            ${supplies.map((x) => `<option value="${x.id}" ${x.id === sup.id ? 'selected' : ''}>${x.name} (${x.supply_type_name} — ${x.meter_type_name})</option>`).join('')}
          </select>
        </label>
        <span style="font-size:0.85rem;color:#475569">Μονάδα: <strong>${sup.unit_name}</strong> | Διαμερίσματα: <strong>${members.map((m) => m.apartment_name).join(', ')}</strong></span>
      </div>
      <form id="ss-bill-form" class="card ss-form">
        <h3 id="ss-bill-title" style="margin-top:0">Καταχώρηση Λογαριασμού (${sup.name})</h3>
        <div class="form-grid">
          <label>Τύπος<select name="bill_type"><option value="Έναντι">Έναντι</option><option value="Εκκαθαριστικός">Εκκαθαριστικός</option></select></label>
          <label>Ημ/νία Μέτρησης<input name="bill_date" type="date" value="${defDate}" required></label>
          <label>Από<input name="period_from" type="date"></label><label>Έως<input name="period_to" type="date"></label>
          <label>Έκδοση<input name="issue_date" type="date"></label><label>Λήξη<input name="due_date" type="date"></label>
          <label>Ποσό (€)<input name="amount" type="number" step="0.01" value="0" required></label>
          ${sup.uses_readings ? members.map((m) => `<label>Ένδειξη ${m.apartment_name} (${sup.unit_name})<input name="m_${m.apartment_id}" type="number" step="0.01" value="0" required></label>`).join('') : ''}
          ${members.map((m) => `<label>Πληρωμή ${m.apartment_name}<input name="p_${m.apartment_id}" type="date"></label>`).join('')}
        </div>
        <div style="display:flex;gap:8px">
          <button type="submit" id="ss-bill-sub" class="btn">Αποθήκευση</button>
          <button type="button" id="ss-bill-can" class="btn btn-secondary" hidden>Ακύρωση</button>
        </div>
      </form>
      <div style="overflow-x:auto;margin-top:14px">
        <table class="ss-table">
          <thead>
            <tr>
              <th colspan="4" class="g-cat">ΠΕΡΙΟΔΟΣ</th>
              ${sup.uses_readings ? `<th colspan="${n * 2}" class="g-cat sec-start">ΜΕΤΡΗΣΕΙΣ (${sup.unit_name})</th>` : ''}
              <th colspan="3" class="g-cat sec-start">ΛΟΓΑΡΙΑΣΜΟΣ</th>
              <th colspan="${n * 2}" class="g-cat sec-start">ΑΝΑΛΟΓΙΑ</th>
              <th colspan="${n}" class="g-cat sec-start">ΠΛΗΡΩΜΗ</th>
              <th rowspan="3" class="g-leaf sec-start">Ενέργειες</th>
            </tr>
            <tr>
              <th rowspan="2" class="g-leaf">Τύπος</th><th rowspan="2" class="g-leaf">Ημερομηνία</th>
              <th rowspan="2" class="g-leaf">Από</th><th rowspan="2" class="g-leaf">Έως</th>
              ${sup.uses_readings ? `<th colspan="${n}" class="g-sub sec-start">Ένδειξη μετρητή (${sup.unit_name})</th><th colspan="${n}" class="g-sub">Κατανάλωση από προηγούμενη μέτρηση (${sup.unit_name})</th>` : ''}
              <th rowspan="2" class="g-leaf sec-start">Έκδοση</th><th rowspan="2" class="g-leaf">Λήξη</th><th rowspan="2" class="g-leaf">Ποσό</th>
              <th colspan="${n}" class="g-sub sec-start">%</th><th colspan="${n}" class="g-sub">€</th>
              <th colspan="${n}" class="g-sub sec-start">Ημ/νία εξόφλησης</th>
            </tr>
            <tr>
              ${sup.uses_readings ? members.map((m, i) => `<th class="g-leaf${i === 0 ? ' sec-start' : ''}">${m.apartment_name}</th>`).join('') + members.map((m) => `<th class="g-leaf">${m.apartment_name}</th>`).join('') : ''}
              ${members.map((m, i) => `<th class="g-leaf${i === 0 ? ' sec-start' : ''}">${m.apartment_name}</th>`).join('')}
              ${members.map((m) => `<th class="g-leaf">${m.apartment_name}</th>`).join('')}
              ${members.map((m, i) => `<th class="g-leaf${i === 0 ? ' sec-start' : ''}">${m.apartment_name}</th>`).join('')}
            </tr>
          </thead>
          <tbody>${bills.map((b) => {
            const byApt = Object.fromEntries((b.breakdown || []).map((x) => [x.apartment_id, x]));
            return `<tr data-bid="${b.id}">
              <td><strong>${b.bill_type}</strong></td><td class="center">${fmtDate(b.bill_date)}</td>
              <td class="center">${fmtDate(b.period_from)}</td><td class="center">${fmtDate(b.period_to)}</td>
              ${sup.uses_readings ? members.map((m, i) => `<td class="num helper-cell${i === 0 ? ' sec-start' : ''}">${Number(byApt[m.apartment_id]?.meter_reading || 0).toFixed(2)}</td>`).join('') +
                members.map((m) => `<td class="num">${Number(byApt[m.apartment_id]?.consumption || 0).toFixed(2)}</td>`).join('') : ''}
              <td class="center sec-start">${fmtDate(b.issue_date)}</td><td class="center">${fmtDate(b.due_date)}</td>
              <td class="num"><strong>${money(b.amount, true)}</strong></td>
              ${members.map((m, i) => `<td class="num helper-cell${i === 0 ? ' sec-start' : ''}">${Number(byApt[m.apartment_id]?.percentage || 0).toFixed(2)}%</td>`).join('')}
              ${members.map((m) => `<td class="num"><strong>${money(byApt[m.apartment_id]?.amount, true)}</strong></td>`).join('')}
              ${members.map((m, i) => `<td class="center${i === 0 ? ' sec-start' : ''}">${fmtDate(byApt[m.apartment_id]?.paid_date)}</td>`).join('')}
              <td class="center sec-start">
                <button type="button" class="btn btn-secondary edit-b" data-id="${b.id}">Επεξεργασία</button>
                <button type="button" class="btn btn-danger del-b" data-id="${b.id}">Διαγραφή</button>
              </td>
            </tr>`;
          }).join('')}</tbody>
        </table>
      </div>`;

    body.querySelector('#ss-select').addEventListener('change', (e) => {
      selectedSupplyId = Number(e.target.value); editingBillId = null; renderBillsTab();
    });
    const form = body.querySelector('#ss-bill-form');
    const resetB = () => {
      editingBillId = null; form.reset(); form.elements.bill_date.value = defDate; form.elements.amount.value = '0';
      body.querySelector('#ss-bill-title').textContent = `Καταχώρηση Λογαριασμού (${sup.name})`;
      body.querySelector('#ss-bill-sub').textContent = 'Αποθήκευση'; body.querySelector('#ss-bill-can').hidden = true;
      body.querySelectorAll('tr').forEach((r) => r.classList.remove('row-highlight'));
    };
    body.querySelector('#ss-bill-can').addEventListener('click', resetB);

    body.querySelectorAll('.edit-b').forEach((btn) => btn.addEventListener('click', () => {
      const b = bills.find((x) => String(x.id) === btn.dataset.id); if (!b) return;
      editingBillId = b.id;
      ['bill_type', 'bill_date', 'period_from', 'period_to', 'issue_date', 'due_date'].forEach((k) => { form.elements[k].value = b[k] || ''; });
      form.elements.amount.value = b.amount ?? 0;
      (b.breakdown || []).forEach((x) => {
        if (form.elements[`m_${x.apartment_id}`]) form.elements[`m_${x.apartment_id}`].value = x.meter_reading ?? 0;
        if (form.elements[`p_${x.apartment_id}`]) form.elements[`p_${x.apartment_id}`].value = x.paid_date || '';
      });
      body.querySelector('#ss-bill-title').textContent = `Επεξεργασία Λογαριασμού (${fmtDate(b.bill_date)})`;
      body.querySelector('#ss-bill-sub').textContent = 'Αποθήκευση αλλαγών'; body.querySelector('#ss-bill-can').hidden = false;
      body.querySelectorAll('tr').forEach((tr) => tr.classList.toggle('row-highlight', tr.dataset.bid === String(b.id)));
    }));

    body.querySelectorAll('.del-b').forEach((btn) => btn.addEventListener('click', async () => {
      if (!confirm('Να διαγραφεί ο λογαριασμός;')) return;
      await api(`/api/shared-supply-bills/${btn.dataset.id}`, { method: 'DELETE' });
      renderBillsTab();
    }));

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      const payload = {
        bill_type: fd.get('bill_type'), bill_date: fd.get('bill_date'),
        period_from: fd.get('period_from') || null, period_to: fd.get('period_to') || null,
        issue_date: fd.get('issue_date') || null, due_date: fd.get('due_date') || null,
        amount: Number(fd.get('amount') || 0),
        readings: members.map((m) => ({
          apartment_id: m.apartment_id,
          meter_reading: Number(fd.get(`m_${m.apartment_id}`) || 0),
          paid_date: fd.get(`p_${m.apartment_id}`) || null,
        })),
      };
      await api(editingBillId ? `/api/shared-supply-bills/${editingBillId}` : `/api/shared-supplies/${sup.id}/bills`, {
        method: editingBillId ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      });
      resetB(); renderBillsTab();
    });
  }

  function renderSetupTab() {
    const body = container.querySelector('#ss-body');
    const bId = Number(s.buildingId || buildings[0]?.id || 0);
    const bApts = apartments.filter((a) => a.building_id === bId);
    body.innerHTML = `
      <div class="card ss-form" style="margin-bottom:14px">
        <h3 style="margin-top:0">${editingSupplyId ? 'Επεξεργασία' : 'Νέο'} Ρολόι / Κοινή Παροχή</h3>
        <form id="sup-form">
          <div class="form-grid">
            <label>Κτήριο<select name="building_id" id="sup-bld">${buildings.map((b) => `<option value="${b.id}" ${b.id === bId ? 'selected' : ''}>${b.name}</option>`).join('')}</select></label>
            <label>Όνομα Παροχής<input name="name" placeholder="π.χ. Γεώτρηση Κήπου" required></label>
            <label>Τύπος Παροχής<select name="supply_type_id">${supplyTypes.map((t) => `<option value="${t.id}">${t.name}</option>`).join('')}</select></label>
            <label>Τύπος Μετρητή<select name="meter_type_id">${meterTypes.map((m) => `<option value="${m.id}">${m.name} (${m.unit_name})</option>`).join('')}</select></label>
          </div>
          <div style="font-size:0.85rem;font-weight:600">Συμμετέχοντα Διαμερίσματα (επιλέξτε ≥ 2 & προαιρετικό σταθερό %):</div>
          <div id="sup-members" class="member-grid">
            ${bApts.map((a) => `<div class="member-item"><input type="checkbox" name="chk_${a.id}" value="${a.id}"><span>${a.name}</span><input type="number" step="0.01" name="pct_${a.id}" placeholder="%" style="width:70px;margin-left:auto"></div>`).join('')}
          </div>
          <button type="submit" class="btn">Αποθήκευση Παροχής</button>
          <button type="button" id="sup-cancel" class="btn btn-secondary" ${editingSupplyId ? '' : 'hidden'}>Ακύρωση</button>
        </form>
        <table class="ss-table" style="margin-top:12px">
          <thead><tr><th>Όνομα</th><th>Τύπος Παροχής</th><th>Μετρητής</th><th>Διαμερίσματα</th><th>Ενέργειες</th></tr></thead>
          <tbody>${supplies.map((x) => `<tr>
            <td><strong>${x.name}</strong></td><td>${x.supply_type_name}</td><td>${x.meter_type_name} (${x.unit_name})</td>
            <td>${x.members.map((m) => m.apartment_name).join(', ')}</td>
            <td class="center">
              <button type="button" class="btn btn-secondary edit-sup" data-id="${x.id}">Επεξεργασία</button>
              <button type="button" class="btn btn-danger del-sup" data-id="${x.id}" ${x.can_delete ? '' : 'disabled title="Υπάρχουν λογαριασμοί"'}>Διαγραφή</button>
            </td>
          </tr>`).join('')}</tbody>
        </table>
      </div>
      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px">
        <div class="card ss-form">
          <h3 id="st-title" style="margin-top:0">Τύποι Παροχής</h3>
          <form id="st-form" style="display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap">
            <input type="hidden" name="id">
            <input name="name" placeholder="π.χ. Γεώτρηση, Κήπος..." required style="flex:1;min-width:150px">
            <button type="submit" id="st-sub" class="btn">Προσθήκη</button>
            <button type="button" id="st-can" class="btn btn-secondary" hidden>Ακύρωση</button>
          </form>
          <table class="ss-table"><tbody>${supplyTypes.map((t) => `<tr data-stid="${t.id}"><td>${t.name}</td><td class="center" style="width:190px">
            <button type="button" class="btn btn-secondary edit-st" data-id="${t.id}">Επεξεργασία</button>
            <button type="button" class="btn btn-danger del-st" data-id="${t.id}" ${t.can_delete ? '' : 'disabled'}>Διαγραφή</button>
          </td></tr>`).join('')}</tbody></table>
        </div>
        <div class="card ss-form">
          <h3 id="mt-title" style="margin-top:0">Τύποι Μετρητών</h3>
          <form id="mt-form" class="form-grid">
            <input type="hidden" name="id">
            <label>Όνομα<input name="name" placeholder="π.χ. Παροχόμετρο" required></label>
            <label>Μονάδα<input name="unit_name" placeholder="π.χ. κυβικά/ώρα" required></label>
            <label>Μετράει ενδείξεις;<select name="uses_readings"><option value="1">Ναι (Ενδείξεις)</option><option value="0">Όχι (Σταθερό %)</option></select></label>
            <div style="display:flex;gap:6px;align-items:end">
              <button type="submit" id="mt-sub" class="btn">Προσθήκη</button>
              <button type="button" id="mt-can" class="btn btn-secondary" hidden>Ακύρωση</button>
            </div>
          </form>
          <table class="ss-table"><tbody>${meterTypes.map((m) => `<tr data-mtid="${m.id}"><td>${m.name}</td><td>${m.unit_name}</td><td class="center" style="width:130px">
            <button type="button" class="btn btn-secondary edit-mt" data-id="${m.id}">Επεξεργασία</button>
            <button type="button" class="btn btn-danger del-mt" data-id="${m.id}" ${m.can_delete ? '' : 'disabled'}>Διαγραφή</button>
          </td></tr>`).join('')}</tbody></table>
        </div>
      </div>`;

    body.querySelector('#sup-bld').addEventListener('change', (e) => {
      const selB = Number(e.target.value);
      body.querySelector('#sup-members').innerHTML = apartments.filter((a) => a.building_id === selB)
        .map((a) => `<div class="member-item"><input type="checkbox" name="chk_${a.id}" value="${a.id}"><span>${a.name}</span><input type="number" step="0.01" name="pct_${a.id}" placeholder="%" style="width:70px;margin-left:auto"></div>`).join('');
    });
    body.querySelector('#sup-cancel').addEventListener('click', () => { editingSupplyId = null; renderSetupTab(); });
    body.querySelectorAll('.edit-sup').forEach((b) => b.addEventListener('click', () => {
      const x = supplies.find((i) => String(i.id) === b.dataset.id); if (!x) return;
      editingSupplyId = x.id; renderSetupTab();
      const f = body.querySelector('#sup-form');
      f.elements.building_id.value = x.building_id; f.elements.name.value = x.name;
      f.elements.supply_type_id.value = x.supply_type_id; f.elements.meter_type_id.value = x.meter_type_id;
      x.members.forEach((m) => {
        if (f.elements[`chk_${m.apartment_id}`]) f.elements[`chk_${m.apartment_id}`].checked = true;
        if (f.elements[`pct_${m.apartment_id}`]) f.elements[`pct_${m.apartment_id}`].value = m.fixed_percentage || '';
      });
    }));
    body.querySelectorAll('.del-sup').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Διαγραφή κοινής παροχής;')) return;
      await api(`/api/shared-supplies/${b.dataset.id}`, { method: 'DELETE' }); await loadAll(); renderSetupTab();
    }));

    body.querySelector('#sup-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const selB = Number(fd.get('building_id'));
      const members = apartments.filter((a) => a.building_id === selB && fd.get(`chk_${a.id}`))
        .map((a, i) => ({ apartment_id: a.id, fixed_percentage: Number(fd.get(`pct_${a.id}`) || 0), sort_order: i + 1 }));
      if (members.length < 2) {
        alert('Επιλέξτε τουλάχιστον 2 διαμερίσματα για να δημιουργήσετε κοινή παροχή.');
        return;
      }
      try {
        const payload = { building_id: selB, name: fd.get('name'), supply_type_id: Number(fd.get('supply_type_id')), meter_type_id: Number(fd.get('meter_type_id')), members };
        await api(editingSupplyId ? `/api/shared-supplies/${editingSupplyId}` : '/api/shared-supplies', {
          method: editingSupplyId ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
        });
        editingSupplyId = null; await loadAll(); renderSetupTab();
      } catch (err) {
        alert(err.message);
      }
    });

    /* --- CRUD Τύποι Παροχής --- */
    const stForm = body.querySelector('#st-form');
    const stCan = body.querySelector('#st-can');
    function resetStForm() {
      stForm.reset();
      stForm.elements.id.value = '';
      body.querySelector('#st-sub').textContent = 'Προσθήκη';
      stCan.hidden = true;
      body.querySelectorAll('[data-stid]').forEach((r) => r.classList.remove('row-highlight'));
    }
    stCan.addEventListener('click', resetStForm);
    body.querySelectorAll('.edit-st').forEach((b) => b.addEventListener('click', () => {
      const item = supplyTypes.find((x) => String(x.id) === b.dataset.id);
      if (!item) return;
      stForm.elements.id.value = item.id;
      stForm.elements.name.value = item.name;
      body.querySelector('#st-sub').textContent = 'Αποθήκευση';
      stCan.hidden = false;
      body.querySelectorAll('[data-stid]').forEach((r) => r.classList.toggle('row-highlight', r.dataset.stid === String(item.id)));
      stForm.elements.name.focus();
    }));
    stForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = new FormData(stForm);
      const id = fd.get('id');
      try {
        await api(id ? `/api/supply-types/${id}` : '/api/supply-types', {
          method: id ? 'PUT' : 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: fd.get('name') }),
        });
        await loadAll();
        renderSetupTab();
      } catch (err) { alert(err.message); }
    });
    body.querySelectorAll('.del-st').forEach((b) => b.addEventListener('click', async () => {
      await api(`/api/supply-types/${b.dataset.id}`, { method: 'DELETE' });
      await loadAll();
      renderSetupTab();
    }));

    /* --- CRUD Τύποι Μετρητών --- */
    const mtForm = body.querySelector('#mt-form');
    const mtCan = body.querySelector('#mt-can');
    function resetMtForm() {
      mtForm.reset();
      mtForm.elements.id.value = '';
      body.querySelector('#mt-sub').textContent = 'Προσθήκη';
      mtCan.hidden = true;
      body.querySelectorAll('[data-mtid]').forEach((r) => r.classList.remove('row-highlight'));
    }
    mtCan.addEventListener('click', resetMtForm);
    body.querySelectorAll('.edit-mt').forEach((b) => b.addEventListener('click', () => {
      const item = meterTypes.find((x) => String(x.id) === b.dataset.id);
      if (!item) return;
      mtForm.elements.id.value = item.id;
      mtForm.elements.name.value = item.name;
      mtForm.elements.unit_name.value = item.unit_name;
      mtForm.elements.uses_readings.value = item.uses_readings ? '1' : '0';
      body.querySelector('#mt-sub').textContent = 'Αποθήκευση';
      mtCan.hidden = false;
      body.querySelectorAll('[data-mtid]').forEach((r) => r.classList.toggle('row-highlight', r.dataset.mtid === String(item.id)));
      mtForm.elements.name.focus();
    }));
    mtForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = new FormData(mtForm);
      const id = fd.get('id');
      try {
        await api(id ? `/api/meter-types/${id}` : '/api/meter-types', {
          method: id ? 'PUT' : 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name: fd.get('name'),
            unit_name: fd.get('unit_name'),
            uses_readings: fd.get('uses_readings') === '1',
          }),
        });
        await loadAll();
        renderSetupTab();
      } catch (err) { alert(err.message); }
    });
    body.querySelectorAll('.del-mt').forEach((b) => b.addEventListener('click', async () => {
      await api(`/api/meter-types/${b.dataset.id}`, { method: 'DELETE' });
      await loadAll();
      renderSetupTab();
    }));
  }

  await loadAll();
  renderShell();
}
export default initSharedSupplies;
