/* Κεντρική επισκόπηση περιόδου — Vanilla JS ES module */

const fmt = new Intl.NumberFormat('el-GR', { style: 'currency', currency: 'EUR' });

function money(value, blankIfZero = false) {
  if (value === '' || value === null || value === undefined) return '';
  const number = Number(value);
  if (!Number.isFinite(number)) return '—';
  if (blankIfZero && Math.abs(number) < 0.005) return '';
  return fmt.format(number);
}

function periodFromDetail(detail = {}) {
  return {
    year: detail.year ?? window.appState?.year ?? new Date().getFullYear(),
    month: detail.month ?? window.appState?.month ?? new Date().getMonth() + 1,
  };
}

async function api(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const text = await response.text();
    throw new Error(text || `HTTP ${response.status}`);
  }
  return response.status === 204 ? null : response.json();
}

function addDashboardStyles() {
  if (document.querySelector('#dashboard-excel-styles')) return;
  const style = document.createElement('style');
  style.id = 'dashboard-excel-styles';
  style.textContent = `
    .dashboard-properties {
      border-collapse: collapse;
      width: 100%;
      font-size: 0.86rem;
    }
    .dashboard-properties th,
    .dashboard-properties td {
      border: 1px solid #cbd5e1;
      padding: 7px 10px;
      white-space: nowrap;
    }
    .dashboard-properties thead tr.group-row th {
      text-align: center;
      font-weight: 700;
      letter-spacing: 0.04em;
      padding: 8px 10px;
      border-bottom: 2px solid #64748b;
    }
    .grp-lease     { background: #e2e8f0; color: #1e293b; }
    .grp-rent      { background: #dbeafe; color: #1e3a8a; }
    .grp-utilities { background: #fef3c7; color: #78350f; }
    .grp-oil       { background: #ffedd5; color: #7c2d12; }
    .grp-actions   { background: #f1f5f9; color: #334155; }
    .grp-supplies  { background: #e0e7ff; color: #1e1b4b; }

    .dashboard-properties thead tr.sub-row th {
      background: #f8fafc;
      color: #334155;
      font-weight: 600;
      border-bottom: 2px solid #94a3b8;
    }

    .sec-start {
      border-left: 2.5px solid #475569 !important;
    }
    .dashboard-properties tbody tr:last-child td {
      border-bottom: 2px solid #475569;
    }

    .num { text-align: right; font-variant-numeric: tabular-nums; }
    .center { text-align: center; }

    /* Γκριζαρισμένη γραμμή για κλειστά ή ιδιοκατοικούμενα διαμερίσματα */
    tr.row-muted td {
      background-color: #e2e8f0;
      color: #475569;
    }
    td.cell-debt {
      background-color: #fee2e2 !important;
      color: #991b1b !important;
      font-weight: 700;
    }
    td.cell-paid {
      background-color: #dcfce7 !important;
      color: #166534 !important;
      font-weight: 600;
    }
    td.cell-credit {
      background-color: #e0f2fe !important;
      color: #075985 !important;
      font-weight: 600;
    }
    td.cell-closed-badge {
      background-color: #cbd5e1 !important;
      color: #334155 !important;
      font-weight: 700;
    }
    td.cell-open-badge {
      background-color: #dcfce7 !important;
      color: #166534 !important;
      font-weight: 700;
    }
  `;
  document.head.append(style);
}

function td(label, value, classes = []) {
  const cell = document.createElement('td');
  cell.dataset.label = label;
  if (classes.length) cell.className = classes.filter(Boolean).join(' ');
  cell.textContent = value;
  return cell;
}

export function renderDashboard(container, data = {}) {
  addDashboardStyles();

  const kpis = document.createElement('div');
  kpis.className = 'kpi-grid dashboard-kpis';

  const cards = [
    ['Σύνολο Ανεξόφλητων Ενοικίων', data.unpaid_rent ?? 0],
    ['Σύνολο Ανεξόφλητων Κοινοχρήστων', data.unpaid_utilities ?? 0],
    ['Σύνολο Ανεξόφλητων Κοινών Παροχών', data.shared_supplies_unpaid ?? 0],
    ['Συνολικές Εκκρεμότητες Πετρελαίου', data.oil_pending ?? 0],
  ];

  cards.forEach(([label, value]) => {
    const card = document.createElement('article');
    card.className = 'card kpi-card';
    const title = document.createElement('h3');
    title.textContent = label;
    const amount = document.createElement('strong');
    amount.className = 'kpi-value';
    amount.textContent = money(value);
    card.append(title, amount);
    kpis.append(card);
  });

  const title = document.createElement('h2');
  title.textContent = 'Συγκεντρωτικός Πίνακας Ιδιοκτησιών';

  const wrap = document.createElement('div');
  wrap.className = 'table-wrapper';
  wrap.style.overflowX = 'auto';

  const table = document.createElement('table');
  table.className = 'responsive-table dashboard-properties';
  table.innerHTML = `
    <thead>
      <tr class="group-row">
        <th colspan="6" class="grp-lease">ΜΙΣΘΩΜΑ</th>
        <th colspan="3" class="grp-rent sec-start">ΕΝΟΙΚΙΟ</th>
        <th colspan="2" class="grp-utilities sec-start">ΚΟΙΝΟΧΡΗΣΤΑ</th>
        <th colspan="3" class="grp-supplies sec-start">ΚΟΙΝΕΣ ΠΑΡΟΧΕΣ</th>
        <th colspan="6" class="grp-oil sec-start">ΠΕΤΡΕΛΑΙΟ</th>
        <th class="grp-actions sec-start">ΑΠΟΔΕΙΞΗ / ΕΙΔΟΠΟΙΗΣΗ</th>
      </tr>
      <tr class="sub-row">
        <th>Οδός</th>
        <th>Διαμέρισμα</th>
        <th class="center">Κατάσταση</th>
        <th>Ένοικος</th>
        <th class="center">Έναρξη Μίσθωσης</th>
        <th class="center">Λήξη Μίσθωσης</th>

        <th class="num sec-start">Μηνιαίο Ποσό</th>
        <th class="num">Πληρωμές Τρέχοντος Μήνα</th>
        <th class="num">Ανεξόφλητο Υπόλοιπο</th>

        <th class="num sec-start">Τρέχον Υπόλοιπο</th>
        <th class="num">Ανεξόφλητα</th>

        <th class="num sec-start">Χρέωση</th>
        <th class="num">Πληρωμές</th>
        <th class="num">Ανεξόφλητο</th>

        <th class="center sec-start">Αγορά</th>
        <th class="num">Χρέωση</th>
        <th class="num">Πληρωμές</th>
        <th class="num">Ανεξόφλητο</th>
        <th class="num">Αχρησιμοποίητες Προκαταβολές</th>
        <th class="num">Συμμετοχή σε Υπόλοιπο Δεξαμενής</th>

        <th class="center sec-start">Μετάβαση</th>
      </tr>
    </thead>
  `;

  const tbody = document.createElement('tbody');
  const rows = data.apartments ?? [];

  rows.forEach((row) => {
    const tr = document.createElement('tr');
    const isClosed = row.status === 'Κ';
    const isMuted = isClosed || Boolean(row.is_owner_occupied);
    const hasUtilities = row.includes_utilities !== false;
    if (isMuted) tr.classList.add('row-muted');

    const monthlyRent = Number(row.monthly_rent || 0);
    const rentPaid = Number(row.rent_paid || 0);
    const rentUnpaid = Number(row.rent_unpaid || 0);
    const utilBal = Number(row.utilities_balance || 0);
    const utilUnpaid = Number(row.utilities_unpaid || 0);
    const oilUnpaid = Number(row.oil_unpaid || 0);
    const oilUnused = Number(row.oil_unused_advances || 0);
    const ssUnpaid = Number(row.shared_supplies_unpaid || 0);
    
    const statusClass = isClosed ? 'cell-closed-badge' : 'cell-open-badge';
    const rentUnpaidClass = !isMuted && monthlyRent > 0
      ? (rentUnpaid > 0.005 ? 'cell-debt' : 'cell-paid')
      : '';
    const utilBalClass = !isClosed && hasUtilities && utilBal < -0.005 ? 'cell-credit' : '';
    const utilUnpaidClass = !isMuted && hasUtilities && utilUnpaid > 0.005 ? 'cell-debt' : '';
    const oilUnpaidClass = !isMuted && oilUnpaid > 0.005 ? 'cell-debt' : '';
    const oilUnusedClass = oilUnused > 0.005 ? 'cell-credit' : '';
    const ssUnpaidClass = !isMuted && ssUnpaid > 0.005 ? 'cell-debt' : '';

    tr.append(
      td('Οδός', row.building_name ?? '—'),
      td('Διαμέρισμα', row.apartment_name ?? '—'),
      td('Κατάσταση', row.status ?? '—', ['center', statusClass]),
      td('Ένοικος', row.tenant_name ?? '—'),
      td('Έναρξη Μίσθωσης', row.start_date || '', ['center']),
      td('Λήξη Μίσθωσης', row.end_date || '', ['center']),

      td('Μηνιαίο Ποσό', isMuted ? '' : money(monthlyRent), ['num', 'sec-start']),
      td('Πληρωμές Τρέχοντος Μήνα', isMuted ? '' : money(rentPaid), ['num']),
      td('Ανεξόφλητο Υπόλοιπο', isMuted ? '' : money(rentUnpaid), ['num', rentUnpaidClass]),

      td('Τρέχον Υπόλοιπο', isClosed || !hasUtilities ? '' : money(utilBal), ['num', 'sec-start', utilBalClass]),
      td('Ανεξόφλητα', isMuted || !hasUtilities ? '' : money(utilUnpaid, true), ['num', utilUnpaidClass]),

      td('Χρέωση Κοινών Παροχών', money(row.shared_supplies_charge, true), ['num', 'sec-start']),
      td('Πληρωμές Κοινών Παροχών', money(row.shared_supplies_paid, true), ['num']),
      td('Ανεξόφλητο Κοινών Παροχών', money(ssUnpaid, true), ['num', ssUnpaidClass]),

      td('Αγορά', row.oil_purchase || '', ['center', 'sec-start']),
      td('Χρέωση', money(row.oil_charge, true), ['num']),
      td('Πληρωμές', money(row.oil_paid, true), ['num']),
      td('Ανεξόφλητο', money(oilUnpaid, true), ['num', oilUnpaidClass]),
      td('Αχρησιμοποίητες Προκαταβολές', money(oilUnused, true), ['num', oilUnusedClass]),
      td('Συμμετοχή σε Υπόλοιπο Δεξαμενής', money(row.oil_tank_share, true), ['num']),
    );

    const actionCell = document.createElement('td');
    actionCell.dataset.label = 'Μετάβαση';
    actionCell.className = 'center sec-start';
    const goBtn = document.createElement('button');
    goBtn.type = 'button';
    goBtn.className = 'btn btn-secondary';
    goBtn.textContent = 'Απόδειξη / Ειδοποίηση';
    goBtn.addEventListener('click', () => {
      sessionStorage.setItem('selectedApartmentId', String(row.apartment_id));
      location.hash = '#/pliromes';
    });

    actionCell.append(goBtn);
    tr.append(actionCell);
    tbody.append(tr);
  });

  if (!rows.length) {
    const tr = document.createElement('tr');
    const cell = td('Ιδιοκτησίες', 'Δεν υπάρχουν εγγραφές για την επιλεγμένη περίοδο.', ['center']);
    cell.colSpan = 18;
    tr.append(cell);
    tbody.append(tr);
  }

  table.append(tbody);
  wrap.append(table);
  container.replaceChildren(kpis, title, wrap);
}

export async function initDashboard(container = document.querySelector('#dashboard-view, #dashboard, main'), detail = {}) {
  if (!container) return;
  const period = periodFromDetail(detail);
  try {
    const data = await api(`/api/dashboard?year=${period.year}&month=${period.month}`);
    renderDashboard(container, data);
  } catch (error) {
    container.replaceChildren();
    const alert = document.createElement('div');
    alert.className = 'alert alert-error';
    alert.textContent = `Αποτυχία φόρτωσης επισκόπησης: ${error.message}`;
    container.append(alert);
  }
}

export default initDashboard;

document.addEventListener('periodChanged', (event) => {
  const container = document.querySelector('#dashboard-view, #dashboard, main');
  if (container && document.querySelector('.dashboard-kpis')) {
    initDashboard(container, event.detail || {}).catch(() => {});
  }
});
