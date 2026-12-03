/* Πίνακας κοινοχρήστων Ευδόξου — Vanilla JS ES module (100% ταύτιση με Excel) */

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
  if (!response.ok) throw new Error((await response.text()) || `HTTP ${response.status}`);
  return response.status === 204 ? null : response.json();
}

function addUtilitiesStyles() {
  if (document.querySelector('#utilities-excel-styles')) return;
  const style = document.createElement('style');
  style.id = 'utilities-excel-styles';
  style.textContent = `
    .util-table { border-collapse: collapse; width: 100%; font-size: 0.87rem; margin-bottom: 18px; }
    .util-table th, .util-table td { border: 1px solid #94a3b8; padding: 6px 9px; white-space: nowrap; }
    .util-table thead th { background: #64748b; color: #fff; font-weight: 600; text-align: center; }
    .util-table td.num, .util-table th.num { text-align: right; font-variant-numeric: tabular-nums; }
    .util-table td.center { text-align: center; }
    .util-table td.bold { font-weight: 700; }
    .util-table td.neg { color: #b91c1c; }
    .util-table td.muted-owner { color: #94a3b8; }
    .util-table td.pay-col { background: #5b7bb2; color: #fff; }
    .util-bills-table { border-collapse: collapse; width: 100%; max-width: 720px; font-size: 0.87rem; }
    .util-bills-table td { border: 1px solid #94a3b8; padding: 6px 9px; }
    .util-bills-table td.amt { background: #5b7bb2; color: #fff; text-align: right; width: 120px; font-variant-numeric: tabular-nums; }
    .util-bills-table tr.total-row td { font-weight: 700; border-top: 2px solid #334155; }
    .util-notes { margin-top: 14px; font-size: 0.84rem; color: #334155; line-height: 1.5; }
  `;
  document.head.append(style);
}

export async function renderUtilitiesTable(container = document.querySelector('#mainContent, main'), detail = {}) {
  if (!container) return;
  addUtilitiesStyles();
  const p = period(detail);
  container.replaceChildren();

  const header = document.createElement('div');
  header.className = 'page-header';
  header.innerHTML = `<div><h1>Πίνακας Κοινοχρήστων — Ευδόξου 26</h1><span class="period-label" data-period-label></span></div>`;
  const pdf = document.createElement('button');
  pdf.type = 'button';
  pdf.className = 'btn';
  pdf.textContent = 'PDF Πίνακας Κοινοχρήστων';
  header.append(pdf);

  const settings = document.createElement('fieldset');
  settings.className = 'toolbar utilities-oil-setting';
  settings.innerHTML = `<legend>Αγορά πετρελαίου που ενσωματώνεται στον μήνα (προαιρετικό)</legend>`;
  const purchaseSelect = document.createElement('select');
  purchaseSelect.setAttribute('aria-label', 'Αγορά πετρελαίου');
  settings.append(purchaseSelect);

  const mainTableWrap = document.createElement('div');
  mainTableWrap.style.overflowX = 'auto';
  const billsTableWrap = document.createElement('div');
  billsTableWrap.style.overflowX = 'auto';
  const notesDiv = document.createElement('div');
  notesDiv.className = 'util-notes';
  notesDiv.innerHTML = `
    <p><strong>Επεξήγηση:</strong><br>Το ποσό που πληρώνει ο κάθε ένοικος είναι σημειωμένο με έντονη εκτύπωση</p>
    <p id="oil-price-note" hidden><strong>Σημείωση:</strong><br>Ενδέχεται την ημέρα της παραλαβής του πετρελαίου η τιμή του να έχει αλλάξει</p>
  `;

  container.append(header, settings, mainTableWrap, billsTableWrap, notesDiv);

  const [dash, purchasesData] = await Promise.all([
    api(`/api/dashboard?year=${p.year}&month=${p.month}`).catch(() => ({ apartments: [] })),
    api('/api/oil/purchases').catch(() => []),
  ]);
  const evdoxouApt = (dash.apartments || []).find((a) => a.building_name === 'Ευδόξου 26') || (dash.apartments || [])[0];
  const buildingId = evdoxouApt?.building_id || 1;
  const dashMap = new Map((dash.apartments || []).map((a) => [Number(a.apartment_id), a]));

  const purchases = Array.isArray(purchasesData) ? purchasesData : (purchasesData.purchases || []);
  purchaseSelect.innerHTML = '<option value="">— Καμία αγορά πετρελαίου —</option>';
  purchases.forEach((item) => {
    const label = `${formatDate(item.purchase_date)} — Πετρέλαιο ${Number(item.liters || 0)} λίτρα (${Number(item.price_per_liter || 0).toFixed(2)} €/λ)`;
    purchaseSelect.add(new Option(label, String(item.id)));
  });

    async function loadBuilding() {
    const [sheet, bills] = await Promise.all([
      api(`/api/utilities/sheet?building_id=${buildingId}&year=${p.year}&month=${p.month}`),
      api(`/api/bills?building_id=${buildingId}&year=${p.year}&month=${p.month}`),
    ]);
    const incOil = sheet.included_oil_purchase || null;
    purchaseSelect.value = incOil ? String(incOil.id) : '';
    const hasOilCol = Boolean(incOil);
    const oilNote = container.querySelector('#oil-price-note');
    if (oilNote) oilNote.hidden = !hasOilCol;
    const rows = sheet.apartments || [];

    mainTableWrap.innerHTML = `
      <table class="responsive-table util-table">
        <thead>
          <tr>
            <th colspan="2">Διαμέρισμα</th>
            <th>Από προηγούμενο μήνα</th>
            ${hasOilCol ? '<th>Πετρέλαιο</th>' : ''}
            <th>Κοινόχρηστα</th>
            <th>Σύνολο</th>
            <th>Πλήρωσε</th>
            <th>Ημερομηνία πληρωμής ενοικίου</th>
            <th>Ημερομηνία πληρωμής κοινοχρήστων</th>
            <th>Υπόλοιπο για επόμενο μήνα</th>
          </tr>
        </thead>
        <tbody>
          ${rows.map((r) => {
            const dInfo = dashMap.get(Number(r.apartment_id)) || {};
            const isClosed = r.status === 'Κ';
            const isMuted = isClosed || Boolean(dInfo.is_owner_occupied);
            const aptLabel = isClosed ? `${r.apartment_name} (κλειστό)` : r.apartment_name;
            const prev = Number(r.previous_balance || 0);
            const oilBal = Number(r.oil_purchase_balance || 0);
            const utilOnly = Number(r.general_tenant_charge || 0) + Number(r.heating_tenant_charge || 0) + Number(r.general_owner_charge || 0) + Number(r.heating_owner_charge || 0);
            const total = prev + utilOnly + (hasOilCol ? oilBal : 0);
            const paid = Number(r.paid_amount || 0);
            const nextBal = Number(r.next_month_balance || 0);
            const utilDate = (r.payment_dates && r.payment_dates.length) ? formatDate(r.payment_dates[r.payment_dates.length - 1]) : '';
            return `
              <tr>
                <td>${aptLabel}</td>
                <td>${r.tenant_name || '—'}</td>
                <td class="num ${prev < -0.005 ? 'neg' : ''}">${money(prev, true)}</td>
                ${hasOilCol ? `<td class="num">${money(oilBal, true)}</td>` : ''}
                <td class="num">${money(utilOnly)}</td>
                <td class="num bold ${total < -0.005 ? 'neg' : ''}">${money(total)}</td>
                <td class="num pay-col">${isMuted && paid === 0 ? '' : money(paid)}</td>
                <td class="center pay-col">${dInfo.rent_payment_date || ''}</td>
                <td class="center pay-col">${utilDate}</td>
                <td class="num ${isMuted ? 'muted-owner' : (nextBal < -0.005 ? 'neg' : '')}">${money(nextBal)}</td>
              </tr>`;
          }).join('')}
        </tbody>
      </table>`;

    const billRows = (bills || []).map((b) => `<tr><td>${b.description}</td><td>${formatDate(b.bill_date)}</td><td class="amt">${money(b.amount)}</td></tr>`).join('');
    const oilRow = hasOilCol ? `<tr><td>Πετρέλαιο ${Number(incOil.liters)} λίτρα</td><td>${formatDate(incOil.purchase_date)}</td><td class="amt">${money(incOil.total_cost)}</td></tr>` : '';
    const grandTotal = (bills || []).reduce((s, b) => s + Number(b.amount || 0), 0) + (hasOilCol ? Number(incOil.total_cost || 0) : 0);
    billsTableWrap.innerHTML = `<table class="util-bills-table"><tbody>${oilRow}${billRows}<tr class="total-row"><td>Σύνολο</td><td></td><td class="amt">${money(grandTotal)}</td></tr></tbody></table>`;
  }

  purchaseSelect.addEventListener('change', async () => {
    await api('/api/utilities/settings', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ building_id: buildingId, billing_year: p.year, billing_month: p.month, included_oil_purchase_id: purchaseSelect.value ? Number(purchaseSelect.value) : null }),
    });
    await loadBuilding();
  });

  pdf.addEventListener('click', () => window.open(`/api/pdf/utilities-table?building_id=${buildingId}&year=${p.year}&month=${p.month}`, '_blank', 'noopener'));
  await loadBuilding();
}

export default renderUtilitiesTable;
document.addEventListener('periodChanged', (e) => {
  const c = document.querySelector('#mainContent, main');
  if (c && document.querySelector('.util-table')) renderUtilitiesTable(c, e.detail || {}).catch(() => {});
});
