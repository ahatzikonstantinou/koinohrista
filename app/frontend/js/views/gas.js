const fmt = new Intl.NumberFormat('el-GR', { style: 'currency', currency: 'EUR' });

function money(v, blankIfZero = false) {
  if (v === null || v === undefined || v === '') return '—';
  const n = Number(v);
  if (blankIfZero && Math.abs(n) < 0.005) return '—';
  return fmt.format(n);
}

function fmtDate(iso) {
  if (!iso) return '—';
  const p = String(iso).split('-');
  return p.length === 3 ? `${p[2]}/${p[1]}/${p[0]}` : String(iso);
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

function addGasStyles() {
  if (document.querySelector('#gas-excel-styles')) return;
  const s = document.createElement('style');
  s.id = 'gas-excel-styles';
  s.textContent = `
    .gas-form .form-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(185px, 1fr)); gap:12px 16px; align-items:end; margin-bottom:12px; }
    .gas-form label { display:flex; flex-direction:column; gap:4px; font-size:0.85rem; }
    .gas-form input, .gas-form select { width:100%; box-sizing:border-box; }
    .gas-table { border-collapse:collapse; width:100%; font-size:0.84rem; }
    .gas-table th, .gas-table td { border:1px solid #cbd5e1; padding:6px 8px; white-space:nowrap; }
    .gas-table thead th { text-align:center; font-weight:700; }
    .g-cat { background:#1e40af; color:#fff; border-bottom:1px solid #93c5fd !important; }
    .g-sub { background:#dbeafe; color:#1e3a8a; border-bottom:1px solid #93c5fd !important; }
    .g-leaf { background:#f1f5f9; color:#1e293b; border-bottom:2px solid #64748b !important; }
    .sec-start { border-left:2.5px solid #475569 !important; }
    .helper-cell { background:#f8fafc; color:#334155; }
    .num { text-align:right; font-variant-numeric:tabular-nums; } .center { text-align:center; }
    tr.row-highlight td { outline:2px solid #2563eb; background-color:#eff6ff !important; }
    .help-circle { width:32px; height:32px; border-radius:50%; font-weight:700; padding:0; display:inline-flex; align-items:center; justify-content:center; }
    dialog.gas-help-dlg { border:1px solid #94a3b8; border-radius:10px; padding:18px; max-width:520px; width:92%; }
    dialog.gas-help-dlg::backdrop { background:rgba(15,23,42,.45); }
  `;
  document.head.append(s);
}

export async function initGas(container = document.querySelector('#mainContent, main')) {
  if (!container) return;
  addGasStyles();
  const s = window.appState || window.AppState || {};
  const defDate = `${s.year || new Date().getFullYear()}-${String(s.month || new Date().getMonth() + 1).padStart(2, '0')}-01`;

  container.innerHTML = `
    <section class="page gas-page">
      <div class="page-header">
        <div><p class="eyebrow">Κοινόχρηστα</p><h1>Φυσικό Αέριο 4ου–5ου</h1></div>
        <button type="button" id="gas-help-btn" class="btn btn-secondary help-circle" title="Επεξήγηση επιμερισμού">?</button>
      </div>

      <form id="gas-form" class="card gas-form">
        <h3 id="gas-form-title" style="margin-top:0">Καταχώρηση Λογαριασμού</h3>
        <div class="form-grid">
          <label>Τύπος<select name="bill_type" required><option value="Έναντι">Έναντι</option><option value="Εκκαθαριστικός">Εκκαθαριστικός</option></select></label>
          <label>Ημερομηνία μέτρησης<input name="bill_date" type="date" value="${defDate}" required></label>
          <label>Περίοδος Από<input name="period_from" type="date"></label>
          <label>Περίοδος Έως<input name="period_to" type="date"></label>
          <label>Ωρωμετρητής 5ος<input name="meter_5th" type="number" step="0.01" required></label>
          <label>Ωρωμετρητής 4ος<input name="meter_4th" type="number" step="0.01" required></label>
          <label>Έκδοση λογαριασμού<input name="issue_date" type="date"></label>
          <label>Προθεσμία / Λήξη<input name="due_date" type="date"></label>
          <label>Ποσό λογαριασμού (€)<input name="amount" type="number" step="0.01" value="0" required></label>
          <label>Ημ/νία πληρωμής (5ος)<input name="payment_date" type="date"></label>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="submit" id="gas-submit" class="btn">Αποθήκευση λογαριασμού</button>
          <button type="button" id="gas-cancel" class="btn btn-secondary" hidden>Ακύρωση επεξεργασίας</button>
        </div>
      </form>

      <div id="gas-table-wrap" style="overflow-x:auto;margin-top:14px"></div>
    </section>`;

  container.querySelector('#gas-help-btn').addEventListener('click', () => {
    const dlg = document.createElement('dialog');
    dlg.className = 'gas-help-dlg';
    dlg.innerHTML = `<h3 style="margin-top:0">Επεξήγηση Επιμερισμού Φυσικού Αερίου</h3>
      <p style="font-size:0.9rem;line-height:1.58;color:#334155">
        Πρόκειται για <strong>έναν κοινό μετρητή (ρολόι)</strong> φυσικού αερίου που εξυπηρετεί δύο διαμερίσματα του <strong>4ου και 5ου ορόφου</strong>.<br><br>
        Σε κάθε διαμέρισμα έχει τοποθετηθεί από ένας <strong>ωρομετρητής</strong>, οπότε ο λογαριασμός επιμερίζεται <strong>κατά αναλογία με τις ώρες κατανάλωσης</strong> των ωρομετρητών τους:<br>
        • Στους λογαριασμούς <strong>«Έναντι»</strong> η κατανάλωση υπολογίζεται από την αμέσως προηγούμενη μέτρηση.<br>
        • Στους <strong>«Εκκαθαριστικούς»</strong> λογαριασμούς η κατανάλωση υπολογίζεται από τον προηγούμενο Εκκαθαριστικό λογαριασμό.
      </p>
      <div style="text-align:right;margin-top:12px"><button type="button" class="btn">Κλείσιμο</button></div>`;
    document.body.append(dlg);
    dlg.querySelector('button').addEventListener('click', () => { dlg.close(); dlg.remove(); });
    dlg.showModal();
  });

  let editingId = null;
  let billsCache = [];
  const form = container.querySelector('#gas-form');
  const titleEl = container.querySelector('#gas-form-title');
  const subBtn = container.querySelector('#gas-submit');
  const canBtn = container.querySelector('#gas-cancel');

  function resetForm() {
    editingId = null; form.reset(); form.elements.bill_date.value = defDate; form.elements.amount.value = '0';
    titleEl.textContent = 'Καταχώρηση Λογαριασμού'; subBtn.textContent = 'Αποθήκευση λογαριασμού'; canBtn.hidden = true;
    container.querySelectorAll('#gas-table-wrap tr').forEach((r) => r.classList.remove('row-highlight'));
  }
  canBtn.addEventListener('click', resetForm);

  async function refresh() {
    billsCache = await api('/api/gas');
    const wrap = container.querySelector('#gas-table-wrap');
    wrap.innerHTML = `
      <table class="responsive-table gas-table">
        <thead>
          <tr>
            <th colspan="8" class="g-cat">ΚΑΤΑΝΑΛΩΣΗ (ώρες)</th>
            <th colspan="3" class="g-cat sec-start">ΛΟΓΑΡΙΑΣΜΟΣ</th>
            <th colspan="4" class="g-cat sec-start">ΑΝΑΛΟΓΙΑ</th>
            <th class="g-cat sec-start">ΠΛΗΡΩΜΗ</th>
            <th rowspan="3" class="g-leaf sec-start">Ενέργειες</th>
          </tr>
          <tr>
            <th rowspan="2" class="g-leaf">Τύπος</th><th rowspan="2" class="g-leaf">Ημερομηνία</th>
            <th colspan="2" class="g-sub">Περίοδος</th><th colspan="2" class="g-sub">Ωρωμετρητής</th>
            <th colspan="2" class="g-sub">Από προηγούμενη μέτρηση</th>
            <th rowspan="2" class="g-leaf sec-start">Έκδοση</th><th rowspan="2" class="g-leaf">Λήξη</th><th rowspan="2" class="g-leaf">Ποσό</th>
            <th colspan="2" class="g-sub sec-start">%</th><th colspan="2" class="g-sub">€</th>
            <th rowspan="2" class="g-leaf sec-start">5ος</th>
          </tr>
          <tr>
            <th class="g-leaf">Από</th><th class="g-leaf">Έως</th>
            <th class="g-leaf">5ος</th><th class="g-leaf">4ος</th>
            <th class="g-leaf">5ος</th><th class="g-leaf">4ος</th>
            <th class="g-leaf sec-start">5ος</th><th class="g-leaf">4ος</th>
            <th class="g-leaf">5ος</th><th class="g-leaf">4ος</th>
          </tr>
        </thead>
        <tbody>${billsCache.map((r) => `<tr data-gas-id="${r.id}">
          <td><strong>${r.bill_type}</strong></td><td class="center">${fmtDate(r.bill_date)}</td>
          <td class="center">${fmtDate(r.period_from)}</td><td class="center">${fmtDate(r.period_to)}</td>
          <td class="num">${Number(r.meter_5th).toFixed(2)}</td><td class="num">${Number(r.meter_4th).toFixed(2)}</td>
          <td class="num helper-cell">${Number(r.hours_5th || 0).toFixed(2)}</td><td class="num helper-cell">${Number(r.hours_4th || 0).toFixed(2)}</td>
          <td class="center sec-start">${fmtDate(r.issue_date)}</td><td class="center">${fmtDate(r.due_date)}</td>
          <td class="num"><strong>${money(r.amount, true)}</strong></td>
          <td class="num sec-start helper-cell">${Number(r.percentage_5th || 0).toFixed(2)}%</td>
          <td class="num helper-cell">${Number(r.percentage_4th || 0).toFixed(2)}%</td>
          <td class="num helper-cell"><strong>${money(r.amount_5th, true)}</strong></td>
          <td class="num helper-cell"><strong>${money(r.amount_4th, true)}</strong></td>
          <td class="center sec-start">${fmtDate(r.payment_date)}</td>
          <td class="center sec-start">
            <button type="button" class="btn btn-secondary edit-gas" data-id="${r.id}">Επεξεργασία</button>
            <button type="button" class="btn btn-danger del-gas" data-id="${r.id}">Διαγραφή</button>
          </td>
        </tr>`).join('')}</tbody>
      </table>`;

    wrap.querySelectorAll('.edit-gas').forEach((b) => b.addEventListener('click', () => {
      const r = billsCache.find((x) => String(x.id) === b.dataset.id); if (!r) return;
      editingId = r.id;
      form.elements.bill_type.value = r.bill_type; form.elements.bill_date.value = r.bill_date || '';
      form.elements.period_from.value = r.period_from || ''; form.elements.period_to.value = r.period_to || '';
      form.elements.meter_5th.value = r.meter_5th; form.elements.meter_4th.value = r.meter_4th;
      form.elements.issue_date.value = r.issue_date || ''; form.elements.due_date.value = r.due_date || '';
      form.elements.amount.value = r.amount ?? 0; form.elements.payment_date.value = r.payment_date || '';
      titleEl.textContent = `Επεξεργασία Λογαριασμού (${fmtDate(r.bill_date)})`;
      subBtn.textContent = 'Αποθήκευση αλλαγών'; canBtn.hidden = false;
      wrap.querySelectorAll('tr').forEach((tr) => tr.classList.toggle('row-highlight', tr.dataset.gasId === String(r.id)));
      form.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }));
    wrap.querySelectorAll('.del-gas').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Να διαγραφεί ο λογαριασμός φυσικού αερίου;')) return;
      await api(`/api/gas/${b.dataset.id}`, { method: 'DELETE' });
      await refresh();
    }));
  }

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const d = Object.fromEntries(new FormData(form));
    ['meter_5th', 'meter_4th', 'amount'].forEach((k) => { d[k] = Number(d[k] || 0); });
    ['period_from', 'period_to', 'issue_date', 'due_date', 'payment_date'].forEach((k) => { if (!d[k]) d[k] = null; });
    await api(editingId ? `/api/gas/${editingId}` : '/api/gas', {
      method: editingId ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(d),
    });
    resetForm(); await refresh();
  });

  await refresh();
}
export default initGas;
