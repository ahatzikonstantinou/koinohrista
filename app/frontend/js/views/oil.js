const fmt = new Intl.NumberFormat('el-GR', { style: 'currency', currency: 'EUR' });

function money(v) { return fmt.format(Number(v || 0)); }

function fmtDate(iso) {
  if (!iso) return '—';
  const p = String(iso).split('-');
  return p.length === 3 ? `${p[2]}/${p[1]}/${p[0]}` : String(iso);
}

function period() {
  const s = window.appState || window.AppState || {};
  return { year: Number(s.year || new Date().getFullYear()), month: Number(s.month || new Date().getMonth() + 1) };
}

function purchaseLabel(p) {
  if (!p) return '—';
  return `${fmtDate(p.purchase_date)} · ${Math.round(Number(p.liters || 0))} λ (${Number(p.price_per_liter || 0).toFixed(3)} €/λ)`;
}

async function api(url, options) {
  const r = await fetch(url, options);
  if (!r.ok) {
    let msg = await r.text();
    try { const j = JSON.parse(msg); if (j.detail) msg = j.detail; } catch (_) {}
    throw new Error(msg || `HTTP ${r.status}`);
  }
  return r.status === 204 ? null : r.json();
}

function addOilStyles() {
  if (document.querySelector('#oil-view-styles')) return;
  const s = document.createElement('style');
  s.id = 'oil-view-styles';
  s.textContent = `
    .oil-form .form-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(195px, 1fr)); gap:12px 16px; align-items:end; margin-bottom:12px; }
    .oil-form label { display:flex; flex-direction:column; gap:4px; font-size:0.85rem; }
    .oil-form input, .oil-form select { width:100%; box-sizing:border-box; }
    .oil-progress-card { max-width:620px; margin-bottom:16px; }
    .oil-prog-row { padding:10px 12px; border:1px solid #e2e8f0; border-radius:8px; background:#f8fafc; margin-bottom:10px; }
    .oil-prog-head { display:flex; justify-content:space-between; align-items:center; gap:10px; font-size:0.9rem; margin-bottom:4px; }
    .oil-prog-sub { display:flex; justify-content:space-between; font-size:0.82rem; color:#475569; margin-bottom:5px; }
    .oil-bar { height:8px; background:#e2e8f0; border-radius:999px; overflow:hidden; }
    .oil-bar > div { height:100%; transition:width .25s; }
    .oil-table { border-collapse:collapse; width:100%; font-size:0.86rem; }
    .oil-table th, .oil-table td { border:1px solid #cbd5e1; padding:7px 10px; white-space:nowrap; }
    .oil-table thead tr.sub-row th { background:#f8fafc; color:#334155; font-weight:600; border-bottom:2px solid #94a3b8; }
    .num { text-align:right; font-variant-numeric:tabular-nums; } .center { text-align:center; }
    tr.row-highlight td { outline:2px solid #2563eb; background-color:#eff6ff !important; }
    .badge-paid { background:#dcfce7; color:#166534; padding:2px 8px; border-radius:999px; font-size:0.78rem; font-weight:700; }
    .badge-pend { background:#fef3c7; color:#92400e; padding:2px 8px; border-radius:999px; font-size:0.78rem; font-weight:700; }
    .badge-pay { background:#dbeafe; color:#1e40af; padding:2px 8px; border-radius:999px; font-size:0.78rem; font-weight:700; }
    .help-circle { width:32px; height:32px; border-radius:50%; font-weight:700; padding:0; display:inline-flex; align-items:center; justify-content:center; }
    dialog.oil-help-dlg { border:1px solid #94a3b8; border-radius:10px; padding:18px; max-width:500px; width:92%; }
    dialog.oil-help-dlg::backdrop { background:rgba(15,23,42,.45); }
    .ms-wrap { position:relative; display:inline-block; }
    .ms-menu { position:absolute; right:0; top:calc(100% + 4px); z-index:40; background:#fff; border:1px solid #cbd5e1; border-radius:8px; box-shadow:0 10px 25px rgba(0,0,0,.15); padding:8px 12px; min-width:270px; max-height:280px; overflow-y:auto; }
    .ms-item { display:flex; align-items:center; gap:8px; padding:5px 0; font-size:0.85rem; cursor:pointer; }
  `;
  document.head.append(s);
}

export async function initOil(container = document.querySelector('#mainContent, main')) {
  if (!container) return;
  addOilStyles();

  const [buildings, apartments] = await Promise.all([api('/api/buildings'), api('/api/apartments')]);
  const bMap = new Map(buildings.map((b) => [Number(b.id), b]));
  const aMap = new Map(apartments.map((a) => [Number(a.id), a]));
  const utilBuildings = buildings.filter((b) => b.includes_utilities);
  const utilApartments = apartments.filter((a) => a.includes_utilities && bMap.get(Number(a.building_id))?.includes_utilities);

  container.innerHTML = `
    <section class="page oil-page">
      <div class="tabs">
        <button type="button" class="tab active" data-tab="purchases">Αγορές Πετρελαίου</button>
        <button type="button" class="tab" data-tab="allocations">Χρεώσεις Αγορών</button>
        <button type="button" class="tab" data-tab="payments">Πληρωμές & Προκαταβολές</button>
        <button type="button" class="tab" data-tab="tank">Υπόλοιπο Δεξαμενής</button>
      </div>
      <div id="oil-pane"></div>
    </section>`;

  const pane = container.querySelector('#oil-pane');
  let activeTab = 'purchases';
  let selectedAllocPurchaseId = null;

  function setTab(tab) {
    activeTab = tab;
    container.querySelectorAll('.tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
    renderActive();
  }
  container.querySelectorAll('.tab').forEach((b) => b.addEventListener('click', () => setTab(b.dataset.tab)));

  async function renderActive() {
    try {
      if (activeTab === 'purchases') await renderPurchases(pane);
      if (activeTab === 'allocations') await renderAllocations(pane);
      if (activeTab === 'payments') await renderPayments(pane);
      if (activeTab === 'tank') await renderTank(pane);
    } catch (err) {
      pane.innerHTML = `<div class="card"><p class="empty">Σφάλμα: ${err.message}</p></div>`;
    }
  }

  async function renderPurchases(target) {
    const purchases = await api('/api/oil/purchases');
    const cur = period();
    const defDate = `${cur.year}-${String(cur.month).padStart(2, '0')}-01`;

    target.innerHTML = `
      <div class="page-header"><div><h1>Αγορές Πετρελαίου</h1></div></div>
      <div class="card oil-progress-card">
        <h3 style="margin-top:0">Εξόφληση Αγορών</h3>
        ${purchases.length ? purchases.map((x) => {
          const paid = Number(x.paid_amount || 0), tot = Number(x.total_cost || 0), rem = Math.max(0, tot - paid);
          const pct = tot ? Math.min(100, (paid / tot) * 100) : 0, done = rem <= 0.01;
          return `<div class="oil-prog-row">
            <div class="oil-prog-head"><strong>${fmtDate(x.purchase_date)} · ${Math.round(Number(x.liters))} λ</strong>
              <span class="${done ? 'badge-paid' : 'badge-pend'}">${done ? 'Εξοφλημένη' : `Υπόλ: ${money(rem)}`}</span></div>
            <div class="oil-prog-sub"><span>Εισπράχθηκαν: <strong>${money(paid)}</strong> / Κόστος: <strong>${money(tot)}</strong></span><span>${pct.toFixed(0)}%</span></div>
            <div class="oil-bar"><div style="width:${pct}%;background:${done ? '#16a34a' : '#2563eb'}"></div></div></div>`;
        }).join('') : '<p class="muted">Δεν υπάρχουν αγορές πετρελαίου.</p>'}
      </div>

      <form id="pur-form" class="card oil-form">
        <h3 id="pur-form-title" style="margin-top:0">Καταχώρηση Αγοράς</h3>
        <div class="form-grid">
          <label>Κτήριο<select name="building_id" required>${utilBuildings.map((b) => `<option value="${b.id}">${b.name}</option>`).join('')}</select></label>
          <label>Ημερομηνία αγοράς<input name="purchase_date" type="date" value="${defDate}" required></label>
          <label>Ποσότητα (λίτρα)<input name="liters" type="number" min="1" step="1" required></label>
          <label>Εκατοστά πριν (cm)<input name="level_before_cm" type="number" min="0" step="0.1"></label>
          <label>Εκατοστά μετά (cm)<input name="level_after_cm" type="number" min="0" step="0.1"></label>
          <label>Τιμή λίτρου (€)<input name="price_per_liter" type="number" min="0" step="0.0001" placeholder="Αυτόματο"></label>
          <label>Συνολικό κόστος (€)<input name="total_cost" type="number" min="0.01" step="0.01" required></label>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="submit" id="pur-submit" class="btn">Αποθήκευση αγοράς</button>
          <button type="button" id="pur-cancel" class="btn btn-secondary" hidden>Ακύρωση επεξεργασίας</button>
        </div>
      </form>

      <div style="overflow-x:auto;margin-top:14px">
        <table class="responsive-table oil-table" id="pur-table">
          <thead><tr class="sub-row">
            <th>Ημ/νία</th><th>Κτήριο</th><th class="num">Λίτρα</th><th class="num">Εκατοστά πριν</th><th class="num">Εκατοστά μετά</th>
            <th class="num">Τιμή λίτρου</th><th class="num">Σύνολο</th><th class="center">Χρεώσεις</th><th class="center">Ενέργειες</th>
          </tr></thead>
          <tbody>${purchases.map((x) => `<tr data-pur-id="${x.id}">
            <td><strong>${fmtDate(x.purchase_date)}</strong></td><td>${bMap.get(Number(x.building_id))?.name || x.building_id}</td>
            <td class="num">${Math.round(Number(x.liters))}</td><td class="num">${x.level_before_cm ?? '—'}</td><td class="num">${x.level_after_cm ?? '—'}</td>
            <td class="num">${Number(x.price_per_liter || 0).toFixed(3)} €</td><td class="num"><strong>${money(x.total_cost)}</strong></td>
            <td class="center"><button type="button" class="btn btn-secondary goto-alloc" data-id="${x.id}">Χρεώσεις ενοίκων</button></td>
            <td class="center"><button type="button" class="btn btn-secondary edit-pur" data-id="${x.id}">Επεξεργασία</button>
              <button type="button" class="btn btn-danger del-pur" data-id="${x.id}" ${x.can_delete ? '' : 'disabled title="Υπάρχουν συνδεδεμένες εγγραφές"'}>Διαγραφή</button></td>
          </tr>`).join('')}</tbody>
        </table>
      </div>`;

    let editingPurId = null;
    const form = target.querySelector('#pur-form');
    target.querySelector('#pur-cancel').addEventListener('click', () => {
      editingPurId = null; form.reset(); form.elements.purchase_date.value = defDate;
      target.querySelector('#pur-form-title').textContent = 'Καταχώρηση Αγοράς';
      target.querySelector('#pur-submit').textContent = 'Αποθήκευση αγοράς';
      target.querySelector('#pur-cancel').hidden = true;
      target.querySelectorAll('#pur-table tr').forEach((r) => r.classList.remove('row-highlight'));
    });
    target.querySelectorAll('.edit-pur').forEach((b) => b.addEventListener('click', () => {
      const x = purchases.find((i) => String(i.id) === b.dataset.id); if (!x) return;
      editingPurId = x.id;
      form.elements.building_id.value = String(x.building_id); form.elements.purchase_date.value = x.purchase_date;
      form.elements.liters.value = Math.round(Number(x.liters)); form.elements.level_before_cm.value = x.level_before_cm ?? '';
      form.elements.level_after_cm.value = x.level_after_cm ?? ''; form.elements.price_per_liter.value = x.price_per_liter;
      form.elements.total_cost.value = x.total_cost;
      target.querySelector('#pur-form-title').textContent = `Επεξεργασία Αγοράς (${fmtDate(x.purchase_date)})`;
      target.querySelector('#pur-submit').textContent = 'Αποθήκευση αλλαγών';
      target.querySelector('#pur-cancel').hidden = false;
      target.querySelectorAll('#pur-table tr').forEach((r) => r.classList.toggle('row-highlight', r.dataset.purId === String(x.id)));
      form.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }));
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const d = Object.fromEntries(new FormData(form));
      const liters = Math.round(Number(d.liters)), total = Number(d.total_cost);
      const ppl = d.price_per_liter !== '' ? Number(d.price_per_liter) : Number((total / liters).toFixed(4));
      await api(editingPurId ? `/api/oil/purchases/${editingPurId}` : '/api/oil/purchases', {
        method: editingPurId ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          building_id: Number(d.building_id), purchase_date: d.purchase_date, liters, total_cost: total, price_per_liter: ppl,
          level_before_cm: d.level_before_cm !== '' ? Number(d.level_before_cm) : null,
          level_after_cm: d.level_after_cm !== '' ? Number(d.level_after_cm) : null,
        }),
      });
      await renderActive();
    });
    target.querySelectorAll('.goto-alloc').forEach((b) => b.addEventListener('click', () => { selectedAllocPurchaseId = Number(b.dataset.id); setTab('allocations'); }));
    target.querySelectorAll('.del-pur').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Να διαγραφεί η αγορά πετρελαίου;')) return;
      try { await api(`/api/oil/purchases/${b.dataset.id}`, { method: 'DELETE' }); await renderActive(); } catch (err) { alert(err.message); }
    }));
  }

  async function renderAllocations(target) {
    const purchases = await api('/api/oil/purchases');
    if (!purchases.length) {
      target.innerHTML = '<div class="page-header"><h1>Χρεώσεις Αγορών</h1></div><div class="card"><p class="muted">Δεν υπάρχουν αγορές πετρελαίου.</p></div>';
      return;
    }
    if (!selectedAllocPurchaseId || !purchases.some((x) => x.id === selectedAllocPurchaseId)) selectedAllocPurchaseId = purchases[0].id;
    const curPur = purchases.find((x) => x.id === selectedAllocPurchaseId);
    const allocs = await api(`/api/oil/purchases/${selectedAllocPurchaseId}/allocations`);
    const buildingApts = utilApartments.filter((a) => Number(a.building_id) === Number(curPur.building_id));

    target.innerHTML = `
      <div class="page-header">
        <div><h1>Χρεώσεις Αγορών (Στιγμιότυπα)</h1></div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <select id="alloc-pur-sel">${purchases.map((x) => `<option value="${x.id}" ${x.id === selectedAllocPurchaseId ? 'selected' : ''}>${purchaseLabel(x)}</option>`).join('')}</select>
          <button type="button" id="recalc-alloc-btn" class="btn btn-secondary">Επανυπολογισμός βάσει χιλιοστών</button>
        </div>
      </div>

      <form id="alloc-form" class="card oil-form">
        <h3 id="alloc-form-title" style="margin-top:0">Προσθήκη Χρέωσης Ενοίκου</h3>
        <div class="form-grid">
          <label>Διαμέρισμα<select name="apartment_id" required>${buildingApts.map((a) => `<option value="${a.id}">${a.name}</option>`).join('')}</select></label>
          <label>Ένοικος / Ιδιοκτήτης<input name="tenant_or_owner_name" type="text" required></label>
          <label>Ποσοστό %<input name="percentage" type="number" step="0.01" required></label>
          <label>Ποσό (€)<input name="amount" type="number" step="0.01" required></label>
          <label>Σημειώσεις<input name="notes" type="text"></label>
        </div>
        <div style="display:flex;gap:8px">
          <button type="submit" id="alloc-submit" class="btn">Καταχώρηση χρέωσης</button>
          <button type="button" id="alloc-cancel" class="btn btn-secondary" hidden>Ακύρωση επεξεργασίας</button>
        </div>
      </form>

      <div style="overflow-x:auto;margin-top:14px">
        <table class="responsive-table oil-table" id="alloc-table">
          <thead><tr class="sub-row">
            <th>Διαμέρισμα</th><th>Ένοικος / Ιδιοκτήτης</th><th class="num">Ποσοστό %</th><th class="num">Ποσό</th><th>Σημειώσεις</th><th class="center">Ενέργειες</th>
          </tr></thead>
          <tbody>${allocs.map((r) => `<tr data-alloc-id="${r.id}">
            <td>${aMap.get(Number(r.apartment_id))?.name || r.apartment_id}</td>
            <td><strong>${r.tenant_or_owner_name}</strong></td>
            <td class="num">${Number(r.percentage).toFixed(2)}%</td>
            <td class="num"><strong>${money(r.amount)}</strong></td>
            <td>${r.notes || ''}</td>
            <td class="center">
              <button type="button" class="btn btn-secondary edit-alloc" data-id="${r.id}">Επεξεργασία</button>
              <button type="button" class="btn btn-danger del-alloc" data-id="${r.id}">Διαγραφή</button>
            </td>
          </tr>`).join('')}</tbody>
          <tfoot><tr style="background:#f1f5f9;font-weight:700">
            <td colspan="2">Σύνολο (${purchaseLabel(curPur)})</td>
            <td class="num">${allocs.reduce((s, r) => s + Number(r.percentage || 0), 0).toFixed(2)}%</td>
            <td class="num">${money(allocs.reduce((s, r) => s + Number(r.amount || 0), 0))}</td>
            <td colspan="2"></td>
          </tr></tfoot>
        </table>
      </div>`;

    let editingAllocId = null;
    const form = target.querySelector('#alloc-form');
    target.querySelector('#alloc-pur-sel').addEventListener('change', (e) => { selectedAllocPurchaseId = Number(e.target.value); renderActive(); });
    target.querySelector('#recalc-alloc-btn').addEventListener('click', async () => {
      if (!confirm('Προσοχή: Θα αντικατασταθούν οι αποθηκευμένες χρεώσεις με νέο υπολογισμό (μόνο για διαμερίσματα με >0 χιλιοστά). Συνέχεια;')) return;
      await api(`/api/oil/purchases/${selectedAllocPurchaseId}/recalculate`, { method: 'POST' });
      await renderActive();
    });
    target.querySelector('#alloc-cancel').addEventListener('click', () => {
      editingAllocId = null; form.reset(); form.elements.apartment_id.disabled = false;
      target.querySelector('#alloc-form-title').textContent = 'Προσθήκη Χρέωσης Ενοίκου';
      target.querySelector('#alloc-submit').textContent = 'Καταχώρηση χρέωσης';
      target.querySelector('#alloc-cancel').hidden = true;
      target.querySelectorAll('#alloc-table tr').forEach((r) => r.classList.remove('row-highlight'));
    });
    target.querySelectorAll('.edit-alloc').forEach((b) => b.addEventListener('click', () => {
      const r = allocs.find((x) => String(x.id) === b.dataset.id); if (!r) return;
      editingAllocId = r.id;
      form.elements.apartment_id.value = String(r.apartment_id); form.elements.apartment_id.disabled = true;
      form.elements.tenant_or_owner_name.value = r.tenant_or_owner_name;
      form.elements.percentage.value = Number(r.percentage).toFixed(2);
      form.elements.amount.value = Number(r.amount).toFixed(2);
      form.elements.notes.value = r.notes || '';
      target.querySelector('#alloc-form-title').textContent = `Επεξεργασία Χρέωσης (${aMap.get(Number(r.apartment_id))?.name || ''})`;
      target.querySelector('#alloc-submit').textContent = 'Αποθήκευση αλλαγών';
      target.querySelector('#alloc-cancel').hidden = false;
      target.querySelectorAll('#alloc-table tr').forEach((tr) => tr.classList.toggle('row-highlight', tr.dataset.allocId === String(r.id)));
      form.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }));
    form.elements.percentage.addEventListener('input', () => {
      const pct = Number(form.elements.percentage.value || 0);
      if (curPur) form.elements.amount.value = (Number(curPur.total_cost) * pct / 100).toFixed(2);
    });
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const d = Object.fromEntries(new FormData(form));
      const payload = {
        tenant_or_owner_name: d.tenant_or_owner_name.trim(),
        percentage: Number(Number(d.percentage).toFixed(2)),
        amount: Number(Number(d.amount).toFixed(2)),
        notes: d.notes || null,
      };
      if (editingAllocId) {
        await api(`/api/oil/allocations/${editingAllocId}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
      } else {
        await api('/api/oil/allocations', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...payload, oil_purchase_id: selectedAllocPurchaseId, apartment_id: Number(form.elements.apartment_id.value) }) });
      }
      await renderActive();
    });
    target.querySelectorAll('.del-alloc').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Να διαγραφεί η χρέωση από την αγορά;')) return;
      await api(`/api/oil/allocations/${b.dataset.id}`, { method: 'DELETE' });
      await renderActive();
    }));
  }

  let selectedFilterPurIds = null; // null = όλες

  async function renderPayments(target) {
    const [payments, purchases] = await Promise.all([api('/api/oil/payments'), api('/api/oil/purchases')]);
    const pMap = new Map(purchases.map((x) => [Number(x.id), x]));
    const cur = period();
    const defDate = `${cur.year}-${String(cur.month).padStart(2, '0')}-01`;
    const purchaseOpts = purchases.map((x) => `<option value="${x.id}">${purchaseLabel(x)}</option>`).join('');
    const unlinkedAdvTotal = payments.filter((x) => x.payment_type === 'Προκαταβολή' && !x.oil_purchase_id).reduce((s, x) => s + Number(x.amount || 0), 0);

    if (selectedFilterPurIds === null) {
      selectedFilterPurIds = new Set(['unlinked', ...purchases.map((x) => String(x.id))]);
    }
    const filteredPayments = payments.filter((x) => selectedFilterPurIds.has(x.oil_purchase_id ? String(x.oil_purchase_id) : 'unlinked'));

    target.innerHTML = `
      <div class="page-header">
        <div><h1>Πληρωμές & Προκαταβολές Πετρελαίου</h1></div>
        <div class="ms-wrap">
          <button type="button" id="pur-filter-btn" class="btn btn-secondary">Φίλτρο Αγοράς (${selectedFilterPurIds.size}/${purchases.length + 1}) ▾</button>
          <div id="pur-filter-menu" class="ms-menu" hidden>
            <label class="ms-item" style="font-weight:700;border-bottom:1px solid #e2e8f0;padding-bottom:6px">
              <input type="checkbox" id="pur-filter-all" ${selectedFilterPurIds.size === purchases.length + 1 ? 'checked' : ''}> (Επιλογή όλων)
            </label>
            <label class="ms-item">
              <input type="checkbox" class="pur-filter-chk" value="unlinked" ${selectedFilterPurIds.has('unlinked') ? 'checked' : ''}> Ασύνδετες προκαταβολές
            </label>
            ${purchases.map((x) => `<label class="ms-item">
              <input type="checkbox" class="pur-filter-chk" value="${x.id}" ${selectedFilterPurIds.has(String(x.id)) ? 'checked' : ''}> ${purchaseLabel(x)}
            </label>`).join('')}
            <div style="border-top:1px solid #e2e8f0;margin-top:6px;padding-top:6px;text-align:right">
              <button type="button" id="pur-filter-ok" class="btn" style="padding:4px 12px;font-size:0.82rem">OK</button>
            </div>
          </div>
        </div>
      </div>

      <div class="card oil-progress-card">
        <h3 style="margin-top:0">Εισπράξεις ανά Αγορά</h3>
        <table class="oil-table" style="margin-bottom:8px">
          <thead><tr class="sub-row"><th>Αγορά Πετρελαίου</th><th class="num">Σύνολο Εισπράξεων</th><th class="num">Κόστος Αγοράς</th><th class="num">Υπόλοιπο</th></tr></thead>
          <tbody>
            ${purchases.map((x) => {
              const paid = Number(x.paid_amount || 0), tot = Number(x.total_cost || 0), rem = tot - paid;
              return `<tr><td>${fmtDate(x.purchase_date)} (${Math.round(Number(x.liters))} λ)</td>
                <td class="num" style="color:#166534"><strong>${money(paid)}</strong></td>
                <td class="num">${money(tot)}</td>
                <td class="num" style="color:${rem > 0.01 ? '#991b1b' : '#166534'}"><strong>${money(rem)}</strong></td></tr>`;
            }).join('')}
          </tbody>
        </table>
        <div class="oil-prog-sub" style="color:#92400e;margin:0">
          <span>Ασύνδετες προκαταβολές (χωρίς αγορά):</span><strong>${money(unlinkedAdvTotal)}</strong>
        </div>
      </div>

      <form id="oil-pay-form" class="card oil-form">
        <h3 id="oil-pay-title" style="margin-top:0">Καταχώρηση Πληρωμής / Προκαταβολής</h3>
        <div class="form-grid">
          <label>Τύπος<select name="payment_type"><option value="Πληρωμή">Πληρωμή</option><option value="Προκαταβολή">Προκαταβολή</option></select></label>
          <label>Διαμέρισμα<select name="apartment_id" required>${utilApartments.map((a) => `<option value="${a.id}">${a.name} (${bMap.get(Number(a.building_id))?.name || ''})</option>`).join('')}</select></label>
          <label>Ημερομηνία πληρωμής<input name="payment_date" type="date" value="${defDate}" required></label>
          <label>Ποσό (€)<input name="amount" type="number" min="0.01" step="0.01" required></label>
          <label>Αγορά πετρελαίου που αφορά<select name="oil_purchase_id"><option value="">— Ασύνδετη (χωρίς αγορά) —</option>${purchaseOpts}</select></label>
          <label>Παρατηρήσεις<input name="notes" type="text"></label>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="submit" id="oil-pay-submit" class="btn">Καταχώρηση</button>
          <button type="button" id="oil-pay-cancel" class="btn btn-secondary" hidden>Ακύρωση επεξεργασίας</button>
        </div>
      </form>

      <div style="overflow-x:auto;margin-top:14px">
        <table class="responsive-table oil-table" id="oil-pay-table">
          <thead><tr class="sub-row">
            <th>Τύπος</th><th>Οδός</th><th>Διαμέρισμα</th><th class="center">Ημερομηνία</th><th class="num">Ποσό</th>
            <th>Αγορά πετρελαίου που αφορά</th><th>Παρατηρήσεις</th><th class="center">Ενέργειες</th>
          </tr></thead>
          <tbody>${filteredPayments.map((x) => {
            const apt = aMap.get(Number(x.apartment_id));
            const bld = apt ? bMap.get(Number(apt.building_id)) : null;
            const isAdv = x.payment_type === 'Προκαταβολή';
            const isUnlinkedAdv = isAdv && !x.oil_purchase_id;
            const purCell = x.oil_purchase_id ? purchaseLabel(pMap.get(Number(x.oil_purchase_id)))
              : isUnlinkedAdv ? `<select class="quick-link-pur" data-id="${x.id}" style="padding:3px 6px;border:1px solid #f59e0b;border-radius:6px;background:#fffbeb;font-size:0.82rem"><option value="">⚡ Σύνδεση με αγορά...</option>${purchaseOpts}</select>` : '—';
            return `<tr data-opay-id="${x.id}">
              <td><span class="${isAdv ? 'badge-pend' : 'badge-pay'}">${x.payment_type}</span></td>
              <td>${bld?.name || '—'}</td><td>${apt?.name || x.apartment_id}</td><td class="center">${fmtDate(x.payment_date)}</td>
              <td class="num"><strong>${money(x.amount)}</strong></td><td>${purCell}</td><td>${x.notes || ''}</td>
              <td class="center"><button type="button" class="btn btn-secondary edit-opay" data-id="${x.id}">Επεξεργασία</button>
                <button type="button" class="btn btn-danger del-opay" data-id="${x.id}">Διαγραφή</button></td>
            </tr>`;
          }).join('')}</tbody>
        </table>
      </div>`;

    const fBtn = target.querySelector('#pur-filter-btn');
    const fMenu = target.querySelector('#pur-filter-menu');
    const fAll = target.querySelector('#pur-filter-all');
    const fChks = [...target.querySelectorAll('.pur-filter-chk')];

    fBtn.addEventListener('click', (e) => { e.stopPropagation(); fMenu.hidden = !fMenu.hidden; });
    fMenu.addEventListener('click', (e) => e.stopPropagation());

    fAll.addEventListener('change', () => {
      fChks.forEach((c) => { c.checked = fAll.checked; });
    });
    fChks.forEach((chk) => chk.addEventListener('change', () => {
      fAll.checked = fChks.every((c) => c.checked);
    }));
    target.querySelector('#pur-filter-ok').addEventListener('click', () => {
      selectedFilterPurIds = new Set(fChks.filter((c) => c.checked).map((c) => c.value));
      fMenu.hidden = true;
      renderActive();
    });

    let editingPayId = null;
    const form = target.querySelector('#oil-pay-form');
    target.querySelector('#oil-pay-cancel').addEventListener('click', () => {
      editingPayId = null; form.reset(); form.elements.payment_date.value = defDate;
      target.querySelector('#oil-pay-title').textContent = 'Καταχώρηση Πληρωμής / Προκαταβολής';
      target.querySelector('#oil-pay-submit').textContent = 'Καταχώρηση';
      target.querySelector('#oil-pay-cancel').hidden = true;
      target.querySelectorAll('#oil-pay-table tr').forEach((r) => r.classList.remove('row-highlight'));
    });
    target.querySelectorAll('.edit-opay').forEach((b) => b.addEventListener('click', () => {
      const x = payments.find((i) => String(i.id) === b.dataset.id); if (!x) return;
      editingPayId = x.id;
      form.elements.payment_type.value = x.payment_type; form.elements.apartment_id.value = String(x.apartment_id);
      form.elements.payment_date.value = x.payment_date; form.elements.amount.value = x.amount;
      form.elements.oil_purchase_id.value = x.oil_purchase_id ? String(x.oil_purchase_id) : '';
      form.elements.notes.value = x.notes || '';
      target.querySelector('#oil-pay-title').textContent = `Επεξεργασία ${x.payment_type}ς (${fmtDate(x.payment_date)})`;
      target.querySelector('#oil-pay-submit').textContent = 'Αποθήκευση αλλαγών';
      target.querySelector('#oil-pay-cancel').hidden = false;
      target.querySelectorAll('#oil-pay-table tr').forEach((r) => r.classList.toggle('row-highlight', r.dataset.opayId === String(x.id)));
      form.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }));
    target.querySelectorAll('.quick-link-pur').forEach((sel) => sel.addEventListener('change', async () => {
      if (!sel.value) return;
      await api(`/api/oil/payments/${sel.dataset.id}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ oil_purchase_id: Number(sel.value) }) });
      await renderActive();
    }));
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const d = Object.fromEntries(new FormData(form));
      await api(editingPayId ? `/api/oil/payments/${editingPayId}` : '/api/oil/payments', {
        method: editingPayId ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          payment_type: d.payment_type, apartment_id: Number(d.apartment_id), payment_date: d.payment_date,
          amount: Number(d.amount), oil_purchase_id: d.oil_purchase_id ? Number(d.oil_purchase_id) : null, notes: d.notes || null,
        }),
      });
      await renderActive();
    });
    target.querySelectorAll('.del-opay').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Να διαγραφεί η εγγραφή;')) return;
      await api(`/api/oil/payments/${b.dataset.id}`, { method: 'DELETE' });
      await renderActive();
    }));
  }

  async function renderTank(target) {
    const [balances, purchases] = await Promise.all([api('/api/oil/tank-balances'), api('/api/oil/purchases')]);
    const pMap = new Map(purchases.map((x) => [Number(x.id), x]));
    const cur = period();
    const defDate = `${cur.year}-${String(cur.month).padStart(2, '0')}-01`;
    const purchaseOpts = purchases.map((x) => `<option value="${x.id}">${purchaseLabel(x)}</option>`).join('');

    const measMap = new Map();
    balances.forEach((b) => {
      const lit = Math.round(Number(b.remaining_liters));
      const key = `${b.oil_purchase_id}|${b.measurement_date}|${b.remaining_cm}|${lit}|${b.remaining_value}`;
      if (!measMap.has(key)) {
        measMap.set(key, { key, oil_purchase_id: b.oil_purchase_id, measurement_date: b.measurement_date, remaining_cm: b.remaining_cm, remaining_liters: lit, remaining_value: b.remaining_value, items: [] });
      }
      measMap.get(key).items.push(b);
    });
    const measurements = [...measMap.values()];

    target.innerHTML = `
      <div class="page-header"><div><h1>Υπόλοιπο Δεξαμενής</h1></div>
        <button type="button" id="tank-help-btn" class="btn btn-secondary help-circle" title="Οδηγίες χρήσης">?</button></div>
      <h2 style="margin-bottom:8px">1. Καταμετρήσεις Υπολοίπου Δεξαμενής</h2>
      <form id="meas-form" class="card oil-form">
        <h3 id="meas-title" style="margin-top:0">Καταχώρηση / Επεξεργασία Μέτρησης</h3>
        <div class="form-grid">
          <label>Αγορά αναφοράς<select name="oil_purchase_id" required>${purchaseOpts}</select></label>
          <label>Ημερομηνία μέτρησης<input name="measurement_date" type="date" value="${defDate}" required></label>
          <label>Υπόλοιπο (εκατοστά)<input name="remaining_cm" type="number" min="0" step="0.1" required></label>
          <label>Υπόλοιπο (λίτρα, cm×20)<input name="remaining_liters" type="number" min="0" step="1" required></label>
          <label>Αξία βάσει τιμής αγοράς (€)<input name="remaining_value" type="number" min="0" step="0.01" required></label>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="submit" id="meas-submit" class="btn">Αποθήκευση μέτρησης</button>
          <button type="button" id="meas-cancel" class="btn btn-secondary" hidden>Ακύρωση επεξεργασίας</button>
        </div>
      </form>
      <div id="tank-tables-wrap"></div>`;

    target.querySelector('#tank-tables-wrap').innerHTML = `
      <div style="overflow-x:auto;margin-top:12px;margin-bottom:24px">
        <table class="responsive-table oil-table" id="meas-table">
          <thead><tr class="sub-row"><th>Αγορά</th><th class="center">Ημ/νία μέτρησης</th><th class="num">Υπόλοιπο (cm)</th><th class="num">Υπόλοιπο (λίτρα)</th><th class="num">Αξία βάσει τιμής αγοράς</th><th class="center">Ενέργειες</th></tr></thead>
          <tbody>${measurements.map((m) => `<tr data-mkey="${m.key}">
            <td>${purchaseLabel(pMap.get(Number(m.oil_purchase_id)))}</td><td class="center"><strong>${fmtDate(m.measurement_date)}</strong></td>
            <td class="num">${Number(m.remaining_cm)}</td><td class="num">${Math.round(Number(m.remaining_liters))}</td><td class="num"><strong>${money(m.remaining_value)}</strong></td>
            <td class="center"><button type="button" class="btn btn-secondary edit-meas" data-mkey="${m.key}">Επεξεργασία</button>
              <button type="button" class="btn btn-danger del-meas" data-mkey="${m.key}" ${m.items.length ? 'disabled title="Υπάρχουν συνδεδεμένες συμμετοχές ενοίκων"' : ''}>Διαγραφή</button></td>
          </tr>`).join('')}</tbody>
        </table>
      </div>
      <h2 style="margin-bottom:8px">2. Συμμετοχή Ενοίκων σε Υπόλοιπο Δεξαμενής</h2>
      <form id="part-form" class="card oil-form">
        <h3 id="part-title" style="margin-top:0">Καταχώρηση Συμμετοχής Ενοίκου</h3>
        <div class="form-grid">
          <label>Εγγραφή Υπολοίπου<select id="part-meas-sel" required>${measurements.map((m) => `<option value="${m.key}">${fmtDate(m.measurement_date)}, ${Math.round(Number(m.remaining_liters))} λίτρα, ${money(m.remaining_value)}</option>`).join('')}</select></label>
          <label>Διαμέρισμα<select name="apartment_id" required>${utilApartments.map((a) => `<option value="${a.id}">${a.name} (${bMap.get(Number(a.building_id))?.name || ''})</option>`).join('')}</select></label>
          <label>Ενοικιαστής<input name="tenant_name" type="text" required></label>
          <label>Ποσοστό %<input name="percentage" type="number" step="0.01" required></label>
          <label>Ποσό (€)<input name="charge_amount" type="number" step="0.01" required></label>
          <label>Ημ/νία εξόφλησης<input name="paid_date" type="date"></label>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="submit" id="part-submit" class="btn">Καταχώρηση συμμετοχής</button>
          <button type="button" id="part-cancel" class="btn btn-secondary" hidden>Ακύρωση επεξεργασίας</button>
        </div>
      </form>
      <div style="overflow-x:auto;margin-top:12px">
        <table class="responsive-table oil-table" id="part-table">
          <thead><tr class="sub-row"><th>Υπόλοιπο</th><th>Οδός</th><th>Διαμέρισμα</th><th>Ενοικιαστής</th><th class="num">Ποσοστό</th><th class="num">Ποσό</th><th class="center">Εξόφληση</th><th class="center">Ενέργειες</th></tr></thead>
          <tbody>${balances.map((x) => {
            const apt = aMap.get(Number(x.apartment_id)), bld = apt ? bMap.get(Number(apt.building_id)) : null;
            return `<tr data-part-id="${x.id}">
              <td>${fmtDate(x.measurement_date)}, ${Math.round(Number(x.remaining_liters))} λ, ${money(x.remaining_value)}</td>
              <td>${bld?.name || '—'}</td><td>${apt?.name || x.apartment_id}</td><td><strong>${x.tenant_name}</strong></td>
              <td class="num">${Number(x.percentage).toFixed(2)}%</td><td class="num"><strong>${money(x.charge_amount)}</strong></td><td class="center">${fmtDate(x.paid_date)}</td>
              <td class="center"><button type="button" class="btn btn-secondary edit-part" data-id="${x.id}">Επεξεργασία</button>
                <button type="button" class="btn btn-danger del-part" data-id="${x.id}">Διαγραφή</button></td>
            </tr>`;
          }).join('')}</tbody>
        </table>
      </div>`;

    target.querySelector('#tank-help-btn').addEventListener('click', () => {
      const dlg = document.createElement('dialog'); dlg.className = 'oil-help-dlg';
      dlg.innerHTML = `<h3 style="margin-top:0">Οδηγίες Υπολοίπου Δεξαμενής</h3>
        <p data-i18n-html="tank_help_body" style="font-size:0.9rem;line-height:1.55;color:#334155"><strong>1. Καταμέτρηση:</strong> Καταχωρείτε τη μέτρηση της δεξαμενής (1 cm = 20 λίτρα) συνδεδεμένη με την αντίστοιχη αγορά πετρελαίου.<br><br>
        <strong>2. Συμμετοχή ενοίκου:</strong> Όταν έρχεται νέος ένοικος, καταχωρείτε τη συμμετοχή του επιλέγοντας τη μέτρηση, το διαμέρισμα και το ποσοστό του. Η συμμετοχή εμφανίζεται στην απόδειξη έως ότου συμπληρωθεί η ημερομηνία εξόφλησης.</p>
        <div style="text-align:right;margin-top:12px"><button type="button" class="btn">Κλείσιμο</button></div>`;

      document.body.append(dlg); dlg.querySelector('button').addEventListener('click', () => { dlg.close(); dlg.remove(); }); dlg.showModal();
    });

    let editingMeas = null;
    const mForm = target.querySelector('#meas-form');
    function syncMeasCalc() {
      const cm = Number(mForm.elements.remaining_cm.value || 0);
      const liters = Math.round(cm * 20);
      mForm.elements.remaining_liters.value = liters || '';
      const pur = pMap.get(Number(mForm.elements.oil_purchase_id.value));
      mForm.elements.remaining_value.value = (liters * Number(pur?.price_per_liter || 0)).toFixed(2);
    }
    mForm.elements.remaining_cm.addEventListener('input', syncMeasCalc);
    mForm.elements.oil_purchase_id.addEventListener('change', syncMeasCalc);
    target.querySelector('#meas-cancel').addEventListener('click', () => {
      editingMeas = null; mForm.reset(); mForm.elements.measurement_date.value = defDate;
      target.querySelector('#meas-title').textContent = 'Καταχώρηση / Επεξεργασία Μέτρησης';
      target.querySelector('#meas-submit').textContent = 'Αποθήκευση μέτρησης';
      target.querySelector('#meas-cancel').hidden = true;
      target.querySelectorAll('#meas-table tr').forEach((r) => r.classList.remove('row-highlight'));
    });
    target.querySelectorAll('.edit-meas').forEach((b) => b.addEventListener('click', () => {
      const m = measMap.get(b.dataset.mkey); if (!m) return;
      editingMeas = m;
      mForm.elements.oil_purchase_id.value = String(m.oil_purchase_id); mForm.elements.measurement_date.value = m.measurement_date;
      mForm.elements.remaining_cm.value = m.remaining_cm; mForm.elements.remaining_liters.value = Math.round(Number(m.remaining_liters));
      mForm.elements.remaining_value.value = m.remaining_value;
      target.querySelector('#meas-title').textContent = `Επεξεργασία Μέτρησης (${fmtDate(m.measurement_date)})`;
      target.querySelector('#meas-submit').textContent = 'Αποθήκευση αλλαγών μέτρησης';
      target.querySelector('#meas-cancel').hidden = false;
      target.querySelectorAll('#meas-table tr').forEach((r) => r.classList.toggle('row-highlight', r.dataset.mkey === m.key));
      mForm.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }));

    mForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const d = Object.fromEntries(new FormData(mForm));
      const body = { oil_purchase_id: Number(d.oil_purchase_id), measurement_date: d.measurement_date, remaining_cm: Number(d.remaining_cm), remaining_liters: Math.round(Number(d.remaining_liters)), remaining_value: Number(d.remaining_value) };
      if (editingMeas && editingMeas.items.length) {
        for (const item of editingMeas.items) {
          await api(`/api/oil/tank-balances/${item.id}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...body, charge_amount: Number((body.remaining_value * Number(item.percentage || 0) / 100).toFixed(2)) }) });
        }
        await renderActive();
      } else {
        const key = `${body.oil_purchase_id}|${body.measurement_date}|${body.remaining_cm}|${body.remaining_liters}|${body.remaining_value}`;
        measMap.set(key, { key, ...body, items: [] });
        target.querySelector('#part-meas-sel').add(new Option(`${fmtDate(body.measurement_date)}, ${body.remaining_liters} λίτρα, ${money(body.remaining_value)}`, key, true, true));
        target.querySelector('#meas-cancel').click();
        target.querySelector('#part-form').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      }
    });

    let editingPartId = null;
    const pForm = target.querySelector('#part-form');
    const pMeasSel = target.querySelector('#part-meas-sel');
    function syncPartCalc() {
      const m = measMap.get(pMeasSel.value), pct = Number(pForm.elements.percentage.value || 0);
      if (m) pForm.elements.charge_amount.value = (Number(m.remaining_value || 0) * pct / 100).toFixed(2);
    }
    pMeasSel.addEventListener('change', syncPartCalc);
    pForm.elements.percentage.addEventListener('input', syncPartCalc);
    pForm.elements.apartment_id.addEventListener('change', () => {
      const apt = aMap.get(Number(pForm.elements.apartment_id.value));
      if (apt) { pForm.elements.percentage.value = Number(apt.heating_shares).toFixed(2); syncPartCalc(); }
    });
    if (pForm.elements.apartment_id.options.length) pForm.elements.apartment_id.dispatchEvent(new Event('change'));
    target.querySelector('#part-cancel').addEventListener('click', () => {
      editingPartId = null; pForm.reset();
      target.querySelector('#part-title').textContent = 'Καταχώρηση Συμμετοχής Ενοίκου';
      target.querySelector('#part-submit').textContent = 'Καταχώρηση συμμετοχής';
      target.querySelector('#part-cancel').hidden = true;
      target.querySelectorAll('#part-table tr').forEach((r) => r.classList.remove('row-highlight'));
    });
    target.querySelectorAll('.edit-part').forEach((b) => b.addEventListener('click', () => {
      const x = balances.find((i) => String(i.id) === b.dataset.id); if (!x) return;
      editingPartId = x.id;
      pMeasSel.value = `${x.oil_purchase_id}|${x.measurement_date}|${x.remaining_cm}|${Math.round(Number(x.remaining_liters))}|${x.remaining_value}`;
      pForm.elements.apartment_id.value = String(x.apartment_id); pForm.elements.tenant_name.value = x.tenant_name;
      pForm.elements.percentage.value = Number(x.percentage).toFixed(2); pForm.elements.charge_amount.value = x.charge_amount;
      pForm.elements.paid_date.value = x.paid_date || '';
      target.querySelector('#part-title').textContent = `Επεξεργασία Συμμετοχής (${x.tenant_name})`;
      target.querySelector('#part-submit').textContent = 'Αποθήκευση αλλαγών';
      target.querySelector('#part-cancel').hidden = false;
      target.querySelectorAll('#part-table tr').forEach((r) => r.classList.toggle('row-highlight', r.dataset.partId === String(x.id)));
      pForm.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }));
    pForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const m = measMap.get(pMeasSel.value); if (!m) { alert('Καταχωρήστε πρώτα μια μέτρηση δεξαμενής.'); return; }
      const d = Object.fromEntries(new FormData(pForm));
      await api(editingPartId ? `/api/oil/tank-balances/${editingPartId}` : '/api/oil/tank-balances', {
        method: editingPartId ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          oil_purchase_id: Number(m.oil_purchase_id), measurement_date: m.measurement_date,
          remaining_cm: Number(m.remaining_cm), remaining_liters: Math.round(Number(m.remaining_liters)), remaining_value: Number(m.remaining_value),
          apartment_id: Number(d.apartment_id), tenant_name: d.tenant_name.trim(),
          percentage: Number(Number(d.percentage).toFixed(2)), charge_amount: Number(d.charge_amount), paid_date: d.paid_date || null,
        }),
      });
      await renderActive();
    });
    target.querySelectorAll('.del-part').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Να διαγραφεί η συμμετοχή;')) return;
      await api(`/api/oil/tank-balances/${b.dataset.id}`, { method: 'DELETE' });
      await renderActive();
    }));
  }

  await renderActive();
}
export default initOil;
