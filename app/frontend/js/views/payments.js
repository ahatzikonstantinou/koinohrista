/* Πληρωμές ενοικιαστών και ιστορικό αποδείξεων — Vanilla JS ES module */
import { t } from '../i18n.js?v=2';

const fmt = new Intl.NumberFormat('el-GR', { style: 'currency', currency: 'EUR' });

function money(value, blankIfZero = false) {
  if (value === '' || value === null || value === undefined) return '';
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  if (blankIfZero && Math.abs(n) < 0.005) return '';
  return fmt.format(n);
}

function formatDate(d) {
  if (!d) return '';
  const p = String(d).split('-');
  return p.length === 3 ? `${p[2]}/${p[1]}/${p[0]}` : String(d);
}

function period(detail = {}) {
  return {
    year: Number(detail.year ?? window.appState?.year ?? new Date().getFullYear()),
    month: Number(detail.month ?? window.appState?.month ?? new Date().getMonth() + 1),
  };
}

async function api(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    let msg = await response.text();
    try { const j = JSON.parse(msg); if (j.detail) msg = j.detail; } catch (_) {}
    throw new Error(msg || `HTTP ${response.status}`);
  }
  return response.status === 204 ? null : response.json();
}

function addPaymentsStyles() {
  if (document.querySelector('#payments-excel-styles')) return;
  const style = document.createElement('style');
  style.id = 'payments-excel-styles';
  style.textContent = `
    .payment-form .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px 16px; align-items: end; margin-bottom: 12px; }
    .payment-form label { display: flex; flex-direction: column; gap: 4px; font-size: 0.85rem; }
    .payment-form input, .payment-form select { width: 100%; box-sizing: border-box; }
    .input-with-btn { display: flex; align-items: stretch; gap: 6px; width: 100%; }
    .input-with-btn input { flex: 1; min-width: 0; height: auto; }
    .input-with-btn button { flex: 0 0 auto; white-space: nowrap; padding: 0 10px; min-height: 0; line-height: 1; }
    .pay-table { border-collapse: collapse; width: 100%; font-size: 0.85rem; }
    .pay-table th, .pay-table td { border: 1px solid #cbd5e1; padding: 6px 9px; white-space: nowrap; }
    .pay-table thead tr.grp-row th { text-align: center; font-weight: 700; letter-spacing: 0.03em; border-bottom: 2px solid #64748b; }
    .grp-prop { background: #e2e8f0; color: #1e293b; } .grp-rent { background: #dbeafe; color: #1e3a8a; }
    .grp-util { background: #fef3c7; color: #78350f; } .grp-meta { background: #f1f5f9; color: #334155; }
    .grp-help { background: #e2e8f0; color: #475569; }
    .pay-table thead tr.sub-row th { background: #f8fafc; color: #334155; font-weight: 600; border-bottom: 2px solid #94a3b8; }
    .sec-start { border-left: 2.5px solid #475569 !important; }
    .num { text-align: right; font-variant-numeric: tabular-nums; } .center { text-align: center; }
    .helper-col { background-color: #f1f5f9; color: #475569; } .pay-table.hide-helpers .helper-col { display: none; }
    .badge-yes { background: #dcfce7; color: #166534; font-weight: 400; } .badge-no { background: #f1f5f9; color: #64748b; }
    .rec-link { background: none; border: none; color: #166534; font-weight: 400; text-decoration: underline; cursor: pointer; padding: 0; font: inherit; }
    tr.row-highlight td { outline: 2px solid #2563eb; background-color: #eff6ff !important; }
    dialog.rec-dialog { border: 1px solid #94a3b8; border-radius: 8px; padding: 18px; max-width: 420px; width: 92%; }
    dialog.rec-dialog::backdrop { background: rgba(15, 23, 42, 0.45); }
  `;
  document.head.append(style);
}

const SOURCE_META = {
  open_banking: { icon: '🏛️', tip: 'Πηγή: Open Banking (Τράπεζα)' },
  excel_import: { icon: '📊', tip: 'Πηγή: Εισαγωγή από Excel' },
  manual:       { icon: '🖐️', tip: 'Πηγή: Χειροκίνητη καταχώρηση' },
};

function sourceBadgeHtml(source, amountVal) {
  const formatted = money(amountVal, true);
  if (!formatted) return '';
  const meta = SOURCE_META[source] || { icon: '💳', tip: `Πηγή: ${source || 'Άλλη'}` };
  const translatedTip = typeof t === 'function' ? t(meta.tip) : meta.tip;
  return `<span class="pay-src-wrap"><button type="button" class="pay-src-btn" data-tip="${translatedTip}" aria-label="${translatedTip}">${meta.icon}</button>${formatted}</span>`;
}

export async function initPayments(container = document.querySelector('#mainContent, main'), detail = {}) {
  if (!container) return;
  addPaymentsStyles();
  const p = period(detail);

  container.innerHTML = `
    <section class="page payments-page">
      <div class="page-header">
        <div>
          <p class="eyebrow">Διαχείριση</p>
          <h1 id="pay-page-title">Πληρωμές Ενοικιαστών</h1>
          <span class="period-label" data-period-label></span>
        </div>
        <div id="pay-header-actions" style="display:flex; gap:8px; flex-wrap:wrap">
          <button type="button" id="init-month-btn" class="btn">Δημιουργία εγγραφών μήνα</button>
          <button type="button" id="toggle-helpers-btn" class="btn btn-secondary">Εμφάνιση Helper στηλών</button>
        </div>
      </div>

      <div class="tabs">
        <button type="button" id="tab-pay" class="tab active">Πληρωμές Ενοικιαστών</button>
        <button type="button" id="tab-rec" class="tab">Ιστορικό Αποδείξεων</button>
        <button type="button" id="tab-bank" class="tab">Τραπεζική Σύνδεση & Κινήσεις</button>
      </div>

      <section id="pane-pay">
        <form id="pay-form" class="card payment-form">
          <div class="form-grid">
            <label>Οδός (Κτήριο)<select id="pay-building" required></select></label>
            <label>Διαμέρισμα<select name="apartment_id" id="pay-apartment" required></select></label>
            <label>Ημ/νία πληρωμής ενοικίου<input name="rent_payment_date" type="date"></label>
            <label>Πληρωμή ενοικίου (€)<input name="rent_amount_paid" type="number" step="0.01"></label>
            <label>Καταρχήν ποσό κοινοχρήστων (€)
              <div class="input-with-btn">
                <input name="utilities_initial_amount" id="pay-util-init" type="number" step="0.01">
                <button type="button" id="calc-util-init-btn" class="btn btn-secondary">Υπολογισμός</button>
              </div>
            </label>
            <label>Ημ/νία πληρωμής κοινοχρήστων<input name="utilities_payment_date" type="date"></label>
            <label>Πληρωμή κοινοχρήστων (€)<input name="utilities_amount_paid" type="number" step="0.01"></label>
            <label>Παρατηρήσεις<input name="notes" type="text"></label>
          </div>
          <div style="display:flex; gap:8px">
            <button type="submit" id="pay-submit-btn" class="btn">Καταχώρηση πληρωμής</button>
            <button type="button" id="pay-cancel-btn" class="btn btn-secondary" hidden>Ακύρωση επεξεργασίας</button>
          </div>
        </form>
        <div id="pay-table-wrap" style="overflow-x:auto; margin-top:14px"></div>
      </section>

      <section id="pane-rec" hidden>
        <form id="rec-edit-form" class="card payment-form" hidden>
          <h3>Επεξεργασία Απόδειξης</h3>
          <div class="form-grid">
            <label>Διαμέρισμα / Ένοικος<input id="rec-edit-label" type="text" disabled></label>
            <label>Ημερομηνία Απόδειξης<input name="issue_date" type="date" required></label>
            <label>Υπόλοιπο Κοινοχρήστων (€)
              <div class="input-with-btn">
                <input name="carryover_balance" id="rec-edit-bal" type="number" step="0.01" required>
                <button type="button" id="rec-edit-recalc" class="btn btn-secondary">Επαναϋπολογισμός</button>
              </div>
            </label>
            <label>Παρατηρήσεις<input name="notes" type="text"></label>
          </div>
          <div style="display:flex; gap:8px">
            <button type="submit" class="btn">Αποθήκευση απόδειξης</button>
            <button type="button" id="rec-edit-cancel" class="btn btn-secondary">Ακύρωση</button>
          </div>
        </form>
        <div id="rec-table-wrap" style="overflow-x:auto; margin-top:14px"></div>
      </section>

      <section id="pane-bank" hidden>
        <div id="bank-mock-slot"></div>
        <div class="card banking-toolbar">
          <div id="bank-conn-status"></div>
          <div class="banking-controls">
            <select id="bank-aspsp-select" aria-label="Επιλογή Τράπεζας">
              <option value="National Bank of Greece">Εθνική Τράπεζα (NBG)</option>
              <option value="Piraeus Bank">Τράπεζα Πειραιώς</option>
              <option value="Alpha Bank">Alpha Bank</option>
              <option value="Eurobank">Eurobank</option>
            </select>
            <button type="button" id="bank-connect-btn" class="btn">Σύνδεση Τράπεζας (PSD2)</button>
            <button type="button" id="bank-sync-btn" class="btn btn-secondary">Συγχρονισμός Κινήσεων</button>
          </div>
        </div>
        <div class="bank-filter-bar">
          <button type="button" class="btn bank-status-filter" data-status="pending_review">Εκκρεμείς</button>
          <button type="button" class="btn btn-secondary bank-status-filter" data-status="matched">Επιβεβαιωμένες</button>
          <button type="button" class="btn btn-secondary bank-status-filter" data-status="ignored">Αγνοημένες</button>
        </div>
        <div id="bank-tx-wrap" style="overflow-x:auto"></div>
      </section>

    </section>
  `;

  const tabPay = container.querySelector('#tab-pay');
  const tabRec = container.querySelector('#tab-rec');
  const panePay = container.querySelector('#pane-pay');
  const paneRec = container.querySelector('#pane-rec');
  const pageTitle = container.querySelector('#pay-page-title');
  const headerActions = container.querySelector('#pay-header-actions');
  const tabBank = container.querySelector('#tab-bank');
  const paneBank = container.querySelector('#pane-bank');

  function switchTab(target) {
    tabPay.className = target === 'pay' ? 'tab active' : 'tab';
    tabRec.className = target === 'rec' ? 'tab active' : 'tab';
    tabBank.className = target === 'bank' ? 'tab active' : 'tab';
    panePay.hidden = target !== 'pay';
    paneRec.hidden = target !== 'rec';
    paneBank.hidden = target !== 'bank';
    if (pageTitle) {
      pageTitle.textContent = target === 'pay' ? 'Πληρωμές Ενοικιαστών' : (target === 'rec' ? 'Ιστορικό Αποδείξεων' : 'Τραπεζική Σύνδεση & Κινήσεις');
    }
    if (headerActions) headerActions.style.display = target === 'pay' ? 'flex' : 'none';
    if (target === 'bank') loadBankingView();
  }
  tabBank.addEventListener('click', () => switchTab('bank'));
  tabPay.addEventListener('click', () => switchTab('pay'));
  tabRec.addEventListener('click', () => switchTab('rec'));

  let showHelpers = false;
  const toggleBtn = container.querySelector('#toggle-helpers-btn');
  toggleBtn.addEventListener('click', () => {
    showHelpers = !showHelpers;
    toggleBtn.textContent = showHelpers ? 'Απόκρυψη Helper στηλών' : 'Εμφάνιση Helper στηλών';
    container.querySelector('.pay-table')?.classList.toggle('hide-helpers', !showHelpers);
  });

  const dash = await api(`/api/dashboard?year=${p.year}&month=${p.month}`).catch(() => ({ apartments: [] }));
  const aptList = dash.apartments || [];
  const aptMap = new Map(aptList.map((a) => [Number(a.apartment_id), a]));

  const bSelect = container.querySelector('#pay-building');
  const aSelect = container.querySelector('#pay-apartment');
  const buildings = new Map();
  aptList.forEach((a) => buildings.set(String(a.building_id), a.building_name));
  buildings.forEach((name, id) => bSelect.add(new Option(name, id)));

  function syncAptSelect(preselectAptId = null) {
    aSelect.replaceChildren();
    aptList.filter((a) => String(a.building_id) === bSelect.value).forEach((a) => {
      aSelect.add(new Option(`${a.apartment_name} (${a.tenant_name})`, String(a.apartment_id)));
    });
    if (preselectAptId) aSelect.value = String(preselectAptId);
  }
  bSelect.addEventListener('change', () => syncAptSelect());

  const savedApt = sessionStorage.getItem('selectedApartmentId');
  if (savedApt && aptMap.has(Number(savedApt))) {
    bSelect.value = String(aptMap.get(Number(savedApt)).building_id);
    syncAptSelect(savedApt);
    sessionStorage.removeItem('selectedApartmentId');
  } else {
    syncAptSelect();
  }

  let utilChargeMap = new Map();
  let currentPaymentsCache = [];
  let currentReceiptsCache = [];

  container.querySelector('#calc-util-init-btn').addEventListener('click', () => {
    const uInfo = utilChargeMap.get(Number(aSelect.value));
    if (!uInfo) { alert('Δεν βρέθηκε υπολογισμός κοινοχρήστων.'); return; }
    container.querySelector('#pay-util-init').value = (Number(uInfo.previous_balance || 0) + Number(uInfo.monthly_charge || 0)).toFixed(2);
  });

  function openCreateReceiptDialog(pay) {
    if (!pay.rent_payment_date && !pay.utilities_payment_date) {
      alert('Δεν βρέθηκε ημερομηνία πληρωμής ενοικίου ή κοινοχρήστων στη γραμμή.');
      return;
    }
    const calcDefault = () => {
      const uInfo = utilChargeMap.get(Number(pay.apartment_id));
      if (!uInfo) return 0;
      const initAmt = (pay.utilities_initial_amount !== null && pay.utilities_initial_amount !== undefined)
        ? Number(pay.utilities_initial_amount)
        : (Number(uInfo.previous_balance || 0) + Number(uInfo.monthly_charge || 0));
      return Number((initAmt - Number(pay.utilities_amount_paid || 0)).toFixed(2));
    };

    const dlg = document.createElement('dialog');
    dlg.className = 'rec-dialog';
    const info = aptMap.get(Number(pay.apartment_id)) || {};
    dlg.innerHTML = `
      <h3>Δημιουργία Απόδειξης — ${info.apartment_name || ''}</h3>
      <p style="font-size:0.86rem; color:#475569">Εισάγετε το υπόλοιπο ποσό κοινοχρήστων (π.χ. αρνητικό αν ο ένοικος πλήρωσε έξοδο όπως απορροφητήρα).</p>
      <div class="payment-form">
        <label>Υπόλοιπο Κοινοχρήστων (€)
          <div class="input-with-btn">
            <input id="dlg-bal" type="number" step="0.01" value="${calcDefault().toFixed(2)}">
            <button type="button" id="dlg-recalc" class="btn btn-secondary">Επαναϋπολογισμός</button>
          </div>
        </label>
        <label style="margin-top:10px">Σημειώσεις / Παρατηρήσεις
          <input id="dlg-notes" type="text" placeholder="π.χ. Αφαίρεση 45€ αντικατάσταση απορροφητήρα">
        </label>
      </div>
      <div style="display:flex; gap:8px; justify-content:flex-end; margin-top:14px">
        <button type="button" id="dlg-cancel" class="btn btn-secondary">Ακύρωση</button>
        <button type="button" id="dlg-ok" class="btn">Καταχώρηση Απόδειξης</button>
      </div>`;
    document.body.append(dlg);
    dlg.querySelector('#dlg-recalc').addEventListener('click', () => { dlg.querySelector('#dlg-bal').value = calcDefault().toFixed(2); });
    dlg.querySelector('#dlg-cancel').addEventListener('click', () => { dlg.close(); dlg.remove(); });
    dlg.querySelector('#dlg-ok').addEventListener('click', async () => {
      try {
        const created = await api(`/api/payments/${pay.id}/create-receipt`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ carryover_balance: Number(dlg.querySelector('#dlg-bal').value || 0), notes: dlg.querySelector('#dlg-notes').value || null }),
        });
        dlg.close(); dlg.remove();
        await Promise.all([loadPayments(), loadReceipts()]);
        switchTab('rec');
        focusReceiptRow(created.id, false);
      } catch (err) {
        dlg.close(); dlg.remove();
        if (String(err.message).startsWith('DUPLICATE:')) {
          const dupId = Number(err.message.split(':')[1]);
          alert('Υπάρχει ήδη καταχωρημένη απόδειξη με την ίδια τελική ημερομηνία! Θα μεταφερθείτε στην υπάρχουσα εγγραφή.');
          switchTab('rec');
          focusReceiptRow(dupId, true);
        } else { alert(err.message); }
      }
    });
    dlg.showModal();
  }

  let editingPaymentId = null;
  const form = container.querySelector('#pay-form');
  const submitBtn = container.querySelector('#pay-submit-btn');
  const cancelBtn = container.querySelector('#pay-cancel-btn');

  function loadPaymentIntoForm(pay) {
    if (!pay) return;
    editingPaymentId = pay.id;
    const info = aptMap.get(Number(pay.apartment_id));
    if (info) { bSelect.value = String(info.building_id); syncAptSelect(pay.apartment_id); }
    form.elements.rent_payment_date.value = pay.rent_payment_date || '';
    form.elements.rent_amount_paid.value = Number(pay.rent_amount_paid || 0) || '';
    form.elements.utilities_initial_amount.value = (pay.utilities_initial_amount !== null && pay.utilities_initial_amount !== undefined) ? Number(pay.utilities_initial_amount) : '';
    form.elements.utilities_payment_date.value = pay.utilities_payment_date || '';
    form.elements.utilities_amount_paid.value = Number(pay.utilities_amount_paid || 0) || '';
    form.elements.notes.value = pay.notes || '';
    submitBtn.textContent = 'Αποθήκευση αλλαγών';
    cancelBtn.hidden = false;
    container.querySelectorAll('#pay-table-wrap tr').forEach((r) => r.classList.toggle('row-highlight', r.dataset.payId === String(pay.id)));
    form.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  function resetPayForm() {
    editingPaymentId = null;
    form.reset();
    syncAptSelect();
    submitBtn.textContent = 'Καταχώρηση πληρωμής';
    cancelBtn.hidden = true;
    container.querySelectorAll('#pay-table-wrap tr').forEach((r) => r.classList.remove('row-highlight'));
  }
  cancelBtn.addEventListener('click', resetPayForm);

  async function loadPayments() {
    const cur = period();
    const [payments, utilEvd, refCodes, paySources] = await Promise.all([
      api(`/api/payments?year=${cur.year}&month=${cur.month}`),
      api(`/api/utilities/sheet?building_id=1&year=${cur.year}&month=${cur.month}`).catch(() => ({ apartments: [] })),
      api(`/api/banking/reference-codes?year=${cur.year}&month=${cur.month}`).catch(() => ({})),
      api(`/api/banking/payment-sources?year=${cur.year}&month=${cur.month}`).catch(() => ({})),
    ]);

    const aptOrderMap = new Map(aptList.map((a, idx) => [Number(a.apartment_id), idx]));
    currentPaymentsCache = (payments || []).slice().sort((a, b) => {
      const infoA = aptMap.get(Number(a.apartment_id)) || {};
      const infoB = aptMap.get(Number(b.apartment_id)) || {};
      const bCmp = String(infoA.building_name || '').localeCompare(String(infoB.building_name || ''), 'el');
      if (bCmp !== 0) return bCmp;
      const ordA = aptOrderMap.has(Number(a.apartment_id)) ? aptOrderMap.get(Number(a.apartment_id)) : 9999;
      const ordB = aptOrderMap.has(Number(b.apartment_id)) ? aptOrderMap.get(Number(b.apartment_id)) : 9999;
      if (ordA !== ordB) return ordA - ordB;
      return Number(a.id) - Number(b.id);
    });

    utilChargeMap = new Map((utilEvd.apartments || []).map((u) => [Number(u.apartment_id), u]));
    const leaseDateStr = `01/${String(cur.month).padStart(2, '0')}/${cur.year}`;

    const wrap = container.querySelector('#pay-table-wrap');
    wrap.innerHTML = `
      <table class="responsive-table pay-table ${showHelpers ? '' : 'hide-helpers'}">
        <thead>
          <tr class="grp-row">
            <th colspan="4" class="grp-prop">ΑΚΙΝΗΤΟ & ΠΕΡΙΟΔΟΣ</th>
            <th colspan="2" class="grp-rent sec-start">ΠΛΗΡΩΜΗ ΕΝΟΙΚΙΟΥ</th>
            <th colspan="3" class="grp-util sec-start">ΚΟΙΝΟΧΡΗΣΤΑ</th>
            <th colspan="2" class="grp-meta sec-start">ΑΠΟΔΕΙΞΗ & ΣΗΜΕΙΩΣΕΙΣ</th>
            <th colspan="3" class="grp-help sec-start helper-col">HELPER ΣΤΗΛΕΣ</th>
            <th class="grp-meta sec-start">ΕΝΕΡΓΕΙΕΣ</th>
          </tr>
          <tr class="sub-row">
            <th>Έτος</th><th>Μήνας</th><th>Οδός</th><th>Διαμέρισμα</th>
            <th class="center sec-start">Ημερομηνία</th><th class="num">Ποσό</th>
            <th class="num sec-start">Καταρχήν Ποσό</th><th class="center">Ημερομηνία</th><th class="num">Πληρωμή</th>
            <th class="center sec-start">Εκτυπώθηκε απόδειξη</th><th>Παρατηρήσεις</th>
            <th class="num sec-start helper-col">Ενοίκιο διαμερίσματος</th><th class="center helper-col">Ημερομηνία Μίσθωσης</th>
            <th class="helper-col">Κωδικοί Αναφοράς Πληρωμής</th>
            <th class="center sec-start">Ενέργειες</th>
          </tr>
        </thead>
        <tbody>
          ${currentPaymentsCache.map((pay) => {
            const info = aptMap.get(Number(pay.apartment_id)) || {};
            const hasSnap = pay.utilities_initial_amount !== null && pay.utilities_initial_amount !== undefined;
            const printed = Boolean(pay.receipt_printed);
            const recCellHtml = printed
              ? `<button type="button" class="rec-link goto-rec-btn" data-pay-id="${pay.id}" data-apt="${pay.apartment_id}" data-rdate="${pay.rent_payment_date || ''}" data-udate="${pay.utilities_payment_date || ''}" title="Μετάβαση στην απόδειξη">Ναι ↗</button>`
              : 'Όχι';
            const codes = refCodes[Number(pay.apartment_id)] || {};
            const codesHtml = (codes.rent_code || codes.koin_code)
              ? `<span class="pay-ref-chips">
                  ${codes.rent_code ? `<button type="button" class="ref-mini-chip" data-copy-code="${codes.rent_code}" title="Αντιγραφή κωδικού ενοικίου">${codes.rent_code}</button>` : ''}
                  ${codes.koin_code ? `<button type="button" class="ref-mini-chip" data-copy-code="${codes.koin_code}" title="Αντιγραφή κωδικού κοινοχρήστων">${codes.koin_code}</button>` : ''}
                </span>`
              : '—';
            const src = paySources[Number(pay.id)] || pay.source || 'manual';
            const cleanNotes = (pay.notes || '').replace(/\[OB-TX#\d+\]\s*/g, '');            
            return `
              <tr data-pay-id="${pay.id}">
                <td>${pay.billing_year}</td><td>${pay.billing_month}</td>
                <td>${info.building_name || '—'}</td>
                <td>${info.apartment_name || `#${pay.apartment_id}`}</td>
                <td class="center sec-start">${formatDate(pay.rent_payment_date)}</td>
                <td class="num">${sourceBadgeHtml(src, pay.rent_amount_paid)}</td>
                <td class="num sec-start">${hasSnap ? money(pay.utilities_initial_amount) : ''}</td>
                <td class="center">${formatDate(pay.utilities_payment_date)}</td>
                <td class="num">${sourceBadgeHtml(src, pay.utilities_amount_paid)}</td>
                <td class="center sec-start ${printed ? 'badge-yes' : 'badge-no'}">${recCellHtml}</td>
                <td>${cleanNotes}</td>
                <td>${pay.notes || ''}</td>
                <td class="num sec-start helper-col">${money(info.monthly_rent)}</td>
                <td class="center helper-col">${leaseDateStr}</td>
                <td class="helper-col">${codesHtml}</td>
                <td class="center sec-start">
                  <button type="button" class="btn btn-secondary edit-pay-btn" data-id="${pay.id}">Επεξεργασία</button>
                  <button type="button" class="btn create-rec-btn" data-id="${pay.id}" ${printed ? 'disabled' : ''}>Δημιουργία Απόδειξης</button>
                  <button type="button" class="btn btn-secondary pdf-rec-btn" data-apt="${pay.apartment_id}">Απόδειξη PDF</button>
                  <button type="button" class="btn btn-secondary pdf-not-btn" data-apt="${pay.apartment_id}">Ειδοποίηση PDF</button>
                  <button type="button" class="btn btn-danger del-pay-btn" data-id="${pay.id}">Διαγραφή</button>
                </td>
              </tr>`;
          }).join('')}
        </tbody>
      </table>
      <div class="pay-source-legend">
        <span><strong>Υπόμνημα πηγής πληρωμής:</strong></span>
        <span>🖐️ Χειροκίνητη καταχώρηση</span>
        <span>🏛️ Open Banking (Τράπεζα)</span>
        <span>📊 Εισαγωγή από Excel</span>
      </div>`;


    wrap.querySelectorAll('.ref-mini-chip').forEach((btn) => btn.addEventListener('click', async () => {
      const code = btn.dataset.copyCode;
      await navigator.clipboard.writeText(code);
      const orig = btn.textContent;
      btn.textContent = 'Αντιγράφηκε ✓';
      setTimeout(() => { btn.textContent = orig; }, 1200);
    }));

    let tipTimer = null;
    const hideAllTips = () => {
      wrap.querySelectorAll('.pay-src-btn.show-tip').forEach((el) => el.classList.remove('show-tip'));
      if (tipTimer) { clearTimeout(tipTimer); tipTimer = null; }
    };
    wrap.querySelectorAll('.pay-src-btn').forEach((btn) => btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const wasOpen = btn.classList.contains('show-tip');
      hideAllTips();
      if (!wasOpen) {
        btn.classList.add('show-tip');
        tipTimer = setTimeout(hideAllTips, 2800);
      }
    }));
    document.addEventListener('click', hideAllTips, { once: true });
    
    wrap.querySelectorAll('.edit-pay-btn').forEach((b) => b.addEventListener('click', () => loadPaymentIntoForm(currentPaymentsCache.find((x) => String(x.id) === b.dataset.id))));
    wrap.querySelectorAll('.create-rec-btn').forEach((b) => b.addEventListener('click', () => openCreateReceiptDialog(currentPaymentsCache.find((x) => String(x.id) === b.dataset.id))));
    wrap.querySelectorAll('.goto-rec-btn').forEach((b) => b.addEventListener('click', () => {
      const rec = currentReceiptsCache.find((r) => String(r.tenant_payment_id) === b.dataset.payId)
        || currentReceiptsCache.find((r) => String(r.apartment_id) === b.dataset.apt && (r.issue_date === b.dataset.rdate || r.issue_date === b.dataset.udate));
      if (!rec) { alert('Δεν βρέθηκε αντίστοιχη απόδειξη για αυτή την περίοδο.'); return; }
      switchTab('rec');
      focusReceiptRow(rec.id, true);
    }));

    wrap.querySelectorAll('.pdf-rec-btn').forEach((b) => b.addEventListener('click', () => window.open(`/api/pdf/receipt/${b.dataset.apt}?year=${period().year}&month=${period().month}`, '_blank', 'noopener')));
    wrap.querySelectorAll('.pdf-not-btn').forEach((b) => b.addEventListener('click', () => window.open(`/api/pdf/notice/${b.dataset.apt}?year=${period().year}&month=${period().month}`, '_blank', 'noopener')));
    wrap.querySelectorAll('.del-pay-btn').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Να διαγραφεί η πληρωμή;')) return;
      await api(`/api/payments/${b.dataset.id}`, { method: 'DELETE' });
      await Promise.all([loadPayments(), loadReceipts()]);
    }));
  }


  let editingReceipt = null;
  const recForm = container.querySelector('#rec-edit-form');
  function focusReceiptRow(receiptId, openEdit = true) {
    const rec = currentReceiptsCache.find((r) => Number(r.id) === Number(receiptId));
    container.querySelectorAll('#rec-table-wrap tr').forEach((r) => r.classList.toggle('row-highlight', Number(r.dataset.recId) === Number(receiptId)));
    const rowEl = container.querySelector(`#rec-table-wrap tr[data-rec-id="${receiptId}"]`);
    if (rowEl) rowEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
    if (rec && openEdit) {
      editingReceipt = rec;
      const info = aptMap.get(Number(rec.apartment_id)) || {};
      container.querySelector('#rec-edit-label').value = `${info.building_name || ''} — ${info.apartment_name || ''} (${rec.tenant_name})`;
      recForm.elements.issue_date.value = rec.issue_date || '';
      recForm.elements.carryover_balance.value = Number(rec.carryover_balance || 0).toFixed(2);
      recForm.elements.notes.value = rec.notes || '';
      recForm.hidden = false;
      recForm.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  }

  container.querySelector('#rec-edit-recalc').addEventListener('click', () => {
    if (!editingReceipt) return;
    const uInfo = utilChargeMap.get(Number(editingReceipt.apartment_id));
    if (uInfo) container.querySelector('#rec-edit-bal').value = Number(uInfo.next_month_balance || 0).toFixed(2);
  });
  container.querySelector('#rec-edit-cancel').addEventListener('click', () => { editingReceipt = null; recForm.hidden = true; });
  recForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!editingReceipt) return;
    await api(`/api/receipts/${editingReceipt.id}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        issue_date: recForm.elements.issue_date.value,
        carryover_balance: Number(recForm.elements.carryover_balance.value || 0),
        notes: recForm.elements.notes.value || null,
      }),
    });
    editingReceipt = null; recForm.hidden = true;
    await loadReceipts();
  });

  async function loadReceipts() {
    const cur = period();
    currentReceiptsCache = (await api(`/api/receipts?year=${cur.year}&month=${cur.month}`)) || [];
    const wrap = container.querySelector('#rec-table-wrap');
    wrap.innerHTML = `
      <table class="responsive-table pay-table">
        <thead>
          <tr class="grp-row">
            <th colspan="4" class="grp-prop">ΑΚΙΝΗΤΟ & ΠΕΡΙΟΔΟΣ</th>
            <th colspan="4" class="grp-util sec-start">ΣΤΟΙΧΕΙΑ ΑΠΟΔΕΙΞΗΣ</th>
            <th class="grp-meta sec-start">ΕΝΕΡΓΕΙΕΣ</th>
          </tr>
          <tr class="sub-row">
            <th>Έτος</th><th>Μήνας</th><th>Οδός</th><th>Διαμέρισμα</th>
            <th class="sec-start">Ενοικιαστής</th><th class="center">Ημερομηνία</th><th class="num">Υπόλοιπο Κοινοχρήστων</th><th>Παρατηρήσεις</th>
            <th class="center sec-start">Ενέργειες</th>
          </tr>
        </thead>
        <tbody>
          ${currentReceiptsCache.map((r) => {
            const info = aptMap.get(Number(r.apartment_id)) || {};
            const bal = Number(r.carryover_balance || 0);
            return `
              <tr data-rec-id="${r.id}">
                <td>${r.billing_year}</td><td>${r.billing_month}</td>
                <td>${info.building_name || '—'}</td><td>${info.apartment_name || `#${r.apartment_id}`}</td>
                <td class="sec-start">${r.tenant_name || '—'}</td><td class="center">${formatDate(r.issue_date)}</td>
                <td class="num" style="${bal < -0.005 ? 'color:#166534;font-weight:600' : (bal > 0.005 ? 'color:#991b1b;font-weight:600' : '')}">${money(bal)}</td>
                <td>${r.notes || ''}</td>
                <td class="center sec-start">
                  <button type="button" class="btn btn-secondary goto-pay-btn" data-rec-id="${r.id}">Μετάβαση στην Πληρωμή</button>
                  <button type="button" class="btn btn-secondary edit-rec-btn" data-rec-id="${r.id}">Επεξεργασία</button>
                  <button type="button" class="btn pdf-rec-btn" data-apt="${r.apartment_id}">PDF Απόδειξη</button>
                  <button type="button" class="btn btn-danger del-rec-btn" data-id="${r.id}">Διαγραφή</button>
                </td>
              </tr>`;
          }).join('')}
        </tbody>
      </table>`;

    wrap.querySelectorAll('.goto-pay-btn').forEach((b) => b.addEventListener('click', () => {
      const rec = currentReceiptsCache.find((x) => String(x.id) === b.dataset.recId);
      if (!rec) return;
      const pay = currentPaymentsCache.find((x) => rec.tenant_payment_id && Number(x.id) === Number(rec.tenant_payment_id))
        || currentPaymentsCache.find((x) => Number(x.apartment_id) === Number(rec.apartment_id) && (x.rent_payment_date === rec.issue_date || x.utilities_payment_date === rec.issue_date));
      if (!pay) { alert(`Δεν βρέθηκε αντίστοιχη εγγραφή στις Πληρωμές Ενοικιαστών (${formatDate(rec.issue_date)}).`); return; }
      switchTab('pay');
      loadPaymentIntoForm(pay);
    }));
    wrap.querySelectorAll('.edit-rec-btn').forEach((b) => b.addEventListener('click', () => focusReceiptRow(b.dataset.recId, true)));
    wrap.querySelectorAll('.pdf-rec-btn').forEach((b) => b.addEventListener('click', () => window.open(`/api/pdf/receipt/${b.dataset.apt}?year=${period().year}&month=${period().month}`, '_blank', 'noopener')));
    wrap.querySelectorAll('.del-rec-btn').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Να διαγραφεί η απόδειξη;')) return;
      await api(`/api/receipts/${b.dataset.id}`, { method: 'DELETE' });
      await Promise.all([loadPayments(), loadReceipts()]);
    }));
  }

  container.querySelector('#init-month-btn').addEventListener('click', async () => {
    const cur = period();
    const existingAptIds = new Set(currentPaymentsCache.map((item) => Number(item.apartment_id)));
    const activeApts = aptList.filter((a) => a.status === 'Α' && !existingAptIds.has(Number(a.apartment_id)));
    if (!activeApts.length) { alert('Όλα τα ενεργά διαμερίσματα έχουν ήδη εγγραφή για τον επιλεγμένο μήνα.'); return; }
    for (const apt of activeApts) {
      const uInfo = utilChargeMap.get(Number(apt.apartment_id));
      const snapVal = (apt.includes_utilities !== false && uInfo) ? Number((Number(uInfo.previous_balance || 0) + Number(uInfo.monthly_charge || 0)).toFixed(2)) : null;
      await api('/api/payments', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ apartment_id: Number(apt.apartment_id), billing_year: cur.year, billing_month: cur.month, rent_amount_paid: 0, utilities_initial_amount: snapVal, utilities_amount_paid: 0 }),
      });
    }
    await loadPayments();
  });

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const cur = period();
    const fd = new FormData(form);
    const initRaw = fd.get('utilities_initial_amount');
    await api(editingPaymentId ? `/api/payments/${editingPaymentId}` : '/api/payments', {
      method: editingPaymentId ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        apartment_id: Number(fd.get('apartment_id')), billing_year: cur.year, billing_month: cur.month,
        rent_payment_date: fd.get('rent_payment_date') || null, rent_amount_paid: fd.get('rent_amount_paid') ? Number(fd.get('rent_amount_paid')) : 0,
        utilities_initial_amount: (initRaw !== null && String(initRaw).trim() !== '') ? Number(initRaw) : null,
        utilities_payment_date: fd.get('utilities_payment_date') || null, utilities_amount_paid: fd.get('utilities_amount_paid') ? Number(fd.get('utilities_amount_paid')) : 0,
        notes: fd.get('notes') || null,
      }),
    });
    resetPayForm();
    await loadPayments();
  });

  const formatAmt = (val) => (typeof window.formatCurrency === 'function' ? window.formatCurrency(val) : money(val));

  let bankTxFilter = 'pending_review';
  container.querySelectorAll('.bank-status-filter').forEach((btn) => btn.addEventListener('click', () => {
    bankTxFilter = btn.dataset.status;
    container.querySelectorAll('.bank-status-filter').forEach((b) => {
      b.className = b.dataset.status === bankTxFilter ? 'btn bank-status-filter' : 'btn btn-secondary bank-status-filter';
    });
    loadBankingView();
  }));

  async function loadBankingView() {
    const [cfg, conns, txs] = await Promise.all([
      api('/api/banking/config').catch(() => ({ mock_enabled: false })),
      api('/api/banking/connections').catch(() => []),
      api(`/api/banking/transactions?status=${bankTxFilter}`).catch(() => []),
    ]);

    const mockSlot = container.querySelector('#bank-mock-slot');
    if (cfg.mock_enabled && mockSlot && !mockSlot.dataset.mounted) {
      mockSlot.dataset.mounted = '1';
      const { mountBankingMockPanel } = await import('./banking_mock.js');
      mountBankingMockPanel(mockSlot, { aptList, onSimulated: loadBankingView });
    }

    const statusEl = container.querySelector('#bank-conn-status');
    statusEl.innerHTML = conns.length
      ? `<span class="bank-status-pill">● ${conns[0].aspsp_name} (${conns[0].iban || 'Συνδεδεμένος'}) — Λήξη: ${formatDate(conns[0].consent_expires_at?.slice(0, 10))}</span>`
      : `<span class="bank-status-pill disconnected">○ Καμία ενεργή τραπεζική σύνδεση</span>`;

    const wrap = container.querySelector('#bank-tx-wrap');
    if (!txs.length) {
      wrap.innerHTML = `<div class="card"><p>Δεν βρέθηκαν κινήσεις σε αυτή την κατηγορία.</p></div>`;
      return;
    }

    const isPending = bankTxFilter === 'pending_review';
    wrap.innerHTML = `
      <table class="responsive-table pay-table">
        <thead>
          <tr class="sub-row">
            <th>Ημ/νία</th><th>Αποστολέας</th><th>Αιτιολογία</th><th class="num">Ποσό</th>
            <th>Αντιστοίχιση</th><th class="center">Βεβαιότητα</th><th class="center">Ενέργεια</th>
          </tr>
        </thead>
        <tbody>
          ${txs.map((tx) => {
            const confCls = tx.confidence_score >= 85 ? 'conf-high' : (tx.confidence_score >= 60 ? 'conf-med' : 'conf-low');
            const aptInfo = aptMap.get(Number(tx.matched_apartment_id));
            const matchHtml = isPending
              ? `<select class="tx-apt-sel" data-tx="${tx.id}">
                  ${aptList.map((a) => `<option value="${a.apartment_id}" ${Number(a.apartment_id) === Number(tx.matched_apartment_id) ? 'selected' : ''}>${a.building_name} — ${a.apartment_name} (${a.tenant_name})</option>`).join('')}
                </select>
                <select class="tx-type-sel" data-tx="${tx.id}">
                  <option value="rent" ${tx.matched_type !== 'utilities' ? 'selected' : ''}>Ενοίκιο</option>
                  <option value="utilities" ${tx.matched_type === 'utilities' ? 'selected' : ''}>Κοινόχρηστα</option>
                </select>`
              : (aptInfo ? `${aptInfo.building_name} — ${aptInfo.apartment_name} (${tx.matched_type === 'utilities' ? 'Κοινόχρηστα' : 'Ενοίκιο'})` : '—');
            const hasReceipt = Boolean(tx.receipt_printed);
            const revokeTip = hasReceipt ? 'Έχει εκδοθεί απόδειξη — διαγράψτε πρώτα την απόδειξη' : '';
            const actionHtml = isPending
              ? `<button type="button" class="btn confirm-tx-btn" data-id="${tx.id}" data-year="${tx.matched_year}" data-month="${tx.matched_month}">Επιβεβαίωση Είσπραξης</button>
                 <button type="button" class="btn btn-secondary ignore-tx-btn" data-id="${tx.id}">Αγνόηση</button>`
              : (tx.status === 'matched'
                ? `<span class="badge-yes" style="margin-right:6px">Επιβεβαιώθηκε ✓</span>
                   <button type="button" class="btn btn-danger unconfirm-tx-btn" data-id="${tx.id}" ${hasReceipt ? 'disabled' : ''} title="${revokeTip}">Ανάκληση</button>`
                : `<button type="button" class="btn btn-secondary restore-tx-btn" data-id="${tx.id}">Επαναφορά</button>`);
            return `
              <tr>
                <td>${formatDate(tx.booking_date)}</td>
                <td>${tx.debtor_name || '—'}</td>
                <td>${tx.remittance_info || '—'}</td>
                <td class="num">${formatAmt(tx.amount)}</td>
                <td>${matchHtml}</td>
                <td class="center"><span class="confidence-badge ${confCls}">${tx.confidence_score}%</span></td>
                <td class="center">${actionHtml}</td>
              </tr>`;
          }).join('')}
        </tbody>
      </table>`;

    wrap.querySelectorAll('.confirm-tx-btn').forEach((btn) => btn.addEventListener('click', async () => {
      const id = btn.dataset.id;
      await api(`/api/banking/transactions/${id}/confirm`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          apartment_id: Number(wrap.querySelector(`.tx-apt-sel[data-tx="${id}"]`).value),
          matched_type: wrap.querySelector(`.tx-type-sel[data-tx="${id}"]`).value,
          year: Number(btn.dataset.year),
          month: Number(btn.dataset.month),
        }),
      });
      await Promise.all([loadBankingView(), loadPayments()]);
    }));

    wrap.querySelectorAll('.ignore-tx-btn').forEach((btn) => btn.addEventListener('click', async () => {
      await api(`/api/banking/transactions/${btn.dataset.id}/ignore`, { method: 'POST' });
      await loadBankingView();
    }));

    wrap.querySelectorAll('.restore-tx-btn').forEach((btn) => btn.addEventListener('click', async () => {
      await api(`/api/banking/transactions/${btn.dataset.id}/restore`, { method: 'POST' });
      await loadBankingView();
    }));

    wrap.querySelectorAll('.unconfirm-tx-btn').forEach((btn) => btn.addEventListener('click', async () => {
      if (!confirm('Να ανακληθεί η επιβεβαιωμένη είσπραξη και να αφαιρεθεί το ποσό από τις πληρωμές;')) return;
      await api(`/api/banking/transactions/${btn.dataset.id}/unconfirm`, { method: 'POST' });
      await Promise.all([loadBankingView(), loadPayments()]);
    }));

  }

  container.querySelector('#bank-connect-btn').addEventListener('click', async () => {
    const res = await api('/api/banking/connect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ aspsp_name: container.querySelector('#bank-aspsp-select').value, aspsp_country: 'GR' }),
    });
    if (res?.url) window.location.href = res.url;
  });

  container.querySelector('#bank-sync-btn').addEventListener('click', async () => {
    const res = await api('/api/banking/sync', { method: 'POST' });
    alert(`Νέες κινήσεις: ${res.synced_new || 0}`);
    await loadBankingView();
  });

  await Promise.all([loadPayments(), loadReceipts()]);
}

export default initPayments;
document.addEventListener('periodChanged', (e) => {
  if (!location.hash.startsWith('#/pliromes')) return;
  const c = document.querySelector('#mainContent, main');
  if (c) initPayments(c, e.detail || {}).catch(() => {});
});
