/* Πίνακας κοινοχρήστων — Vanilla JS ES module (Carryover & Ενιαίες Δαπάνες) */
import { t } from '../i18n.js?v=2';
import { escapeHTML } from '../utils.js';
import { getDashboardData } from '../api.js';

const fmt = new Intl.NumberFormat('el-GR', { style: 'currency', currency: 'EUR' });

function money(value, blankIfZero = false) {
  if (value === '' || value === null || value === undefined) return '';
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  if (blankIfZero && Math.abs(n) < 0.005) return '';
  return fmt.format(n);
}

function formatSignedBalance(value, blankIfZero = false) {
  const n = Number(value || 0);
  if (!Number.isFinite(n)) return { text: '—', cls: '' };
  if (Math.abs(n) < 0.005) return { text: blankIfZero ? '' : money(0), cls: '' };
  if (n > 0.005) return { text: `+${money(n)}`, cls: 'bal-debt' };
  return { text: `−${money(Math.abs(n))}`, cls: 'bal-credit' };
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
    .util-table td.bal-debt { color: #b91c1c; font-weight: 600; }
    .util-table td.bal-credit { color: #15803d; font-weight: 600; }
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

  const [dash, purchasesData] = await Promise.all([
    getDashboardData(p.year, p.month, { signal: detail?.signal }).catch(() => ({ apartments: [] })),
    api('/api/oil/purchases').catch(() => []),
  ]);
  if (detail?.signal?.aborted) return;
  const evdoxouApt = (dash.apartments || []).find((a) => a.includes_utilities !== false) || (dash.apartments || [])[0];
  const buildingId = evdoxouApt?.building_id || 1;
  const buildingTitle = evdoxouApt?.building_name || '';
  const dashMap = new Map((dash.apartments || []).map((a) => [Number(a.apartment_id), a]));

  const header = document.createElement('div');
  header.className = 'page-header';
  header.innerHTML = `<div><h1>${escapeHTML(t('util_page_title'))}${buildingTitle ? ` — ${escapeHTML(buildingTitle)}` : ''}</h1><span class="period-label" data-period-label></span></div>`;
  const pdf = document.createElement('button');
  pdf.type = 'button';
  pdf.className = 'btn';
  pdf.textContent = t('util_pdf_btn');
  header.append(pdf);

  const settings = document.createElement('fieldset');
  settings.className = 'toolbar utilities-oil-setting';
  settings.innerHTML = `<legend>${escapeHTML(t('util_oil_legend'))}</legend>`;
  const purchaseSelect = document.createElement('select');
  purchaseSelect.setAttribute('aria-label', t('util_oil_aria'));
  settings.append(purchaseSelect);

  const mainTableWrap = document.createElement('div');
  mainTableWrap.style.overflowX = 'auto';
  const billsTableWrap = document.createElement('div');
  billsTableWrap.style.overflowX = 'auto';
  const notesDiv = document.createElement('div');
  notesDiv.className = 'util-notes';
  notesDiv.innerHTML = `
    <p><strong>${escapeHTML(t('util_explain_title'))}:</strong><br>${escapeHTML(t('util_explain_body'))}</p>
    <p id="oil-price-note" hidden><strong>${escapeHTML(t('util_note_title'))}:</strong><br>${escapeHTML(t('util_oil_price_note'))}</p>
  `;

  container.append(header, settings, mainTableWrap, billsTableWrap, notesDiv);

  const purchases = Array.isArray(purchasesData) ? purchasesData : (purchasesData.purchases || []);
  purchaseSelect.innerHTML = `<option value="">${escapeHTML(t('util_oil_none'))}</option>`;
  purchases.forEach((item) => {
    const label = `${formatDate(item.purchase_date)} — ${t('util_col_oil')} ${Number(item.liters || 0)} ${t('util_liters_unit')} (${Number(item.price_per_liter || 0).toFixed(2)} ${t('util_eur_per_liter')})`;
    purchaseSelect.add(new Option(label, String(item.id)));
  });

  async function loadBuilding() {
    const sheet = await api(`/api/utilities/sheet?building_id=${buildingId}&year=${p.year}&month=${p.month}`);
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
            <th colspan="2">${escapeHTML(t('ss_mini_apt'))}</th>
            <th>${escapeHTML(t('util_col_prev_bal'))}</th>
            ${hasOilCol ? `<th>${escapeHTML(t('util_col_oil'))}</th>` : ''}
            <th>${escapeHTML(t('util_col_utilities'))}</th>
            <th>${escapeHTML(t('util_col_payable'))}</th>
            <th>${escapeHTML(t('util_col_paid'))}</th>
            <th>${escapeHTML(t('util_col_rent_date'))}</th>
            <th>${escapeHTML(t('util_col_util_date'))}</th>
            <th>${escapeHTML(t('util_col_new_bal'))}</th>
          </tr>
        </thead>
        <tbody>
          ${rows.map((r) => {
            const dInfo = dashMap.get(Number(r.apartment_id)) || {};
            const isClosed = r.status === 'Κ';
            const isMuted = isClosed || Boolean(dInfo.is_owner_occupied);
            const aptLabel = isClosed ? `${r.apartment_name} (${t('util_apt_closed')})` : r.apartment_name;
            const prev = Number(r.previous_balance || 0);
            const prevFmt = formatSignedBalance(prev, true);
            const oilBal = Number(r.oil_purchase_balance || 0);
            const utilOnly = Number(r.general_tenant_charge || 0) + Number(r.heating_tenant_charge || 0) + Number(r.general_owner_charge || 0) + Number(r.heating_owner_charge || 0);
            const supplyTip = (r.supply_charges || [])
              .map((sc) => `${sc.supply_name}: ${money(Number(sc.tenant_charge || 0) + Number(sc.owner_charge || 0))}`)
              .join(' | ');
            const total = prev + utilOnly + (hasOilCol ? oilBal : 0);
            const totalCls = total < -0.005 ? 'bal-credit' : '';
            const paid = Number(r.paid_amount || 0);
            const nextBal = Number(r.next_month_balance || 0);
            const nextFmt = formatSignedBalance(nextBal, false);
            const nextCls = isMuted ? 'muted-owner' : nextFmt.cls;
            const utilDate = (r.payment_dates && r.payment_dates.length) ? formatDate(r.payment_dates[r.payment_dates.length - 1]) : '';
            return `
              <tr>
                <td>${escapeHTML(aptLabel)}</td>
                <td>${escapeHTML(r.tenant_name || '—')}</td>
                <td class="num ${prevFmt.cls}">${prevFmt.text}</td>
                ${hasOilCol ? `<td class="num">${money(oilBal, true)}</td>` : ''}
                <td class="num" title="${escapeHTML(supplyTip)}">${money(utilOnly)}</td>
                <td class="num bold ${totalCls}">${money(total)}</td>
                <td class="num pay-col">${isMuted && paid === 0 ? '' : money(paid)}</td>
                <td class="center pay-col">${dInfo.rent_payment_date || ''}</td>
                <td class="center pay-col">${utilDate}</td>
                <td class="num ${nextCls}">${isMuted ? money(nextBal) : nextFmt.text}</td>
              </tr>`;
          }).join('')}
        </tbody>
      </table>`;

    const supplyBreakdown = Array.isArray(sheet.supply_breakdown) ? sheet.supply_breakdown : [];
    const oilRow = hasOilCol
      ? `<tr><td>${escapeHTML(t('util_col_oil'))} ${Number(incOil.liters)} ${escapeHTML(t('util_liters_unit'))}</td><td>${formatDate(incOil.purchase_date)}</td><td class="amt">${money(incOil.total_cost)}</td></tr>`
      : '';
    let expensesSum = 0;
    const billRows = supplyBreakdown.map((s) => {
      const amt = Number(s.total_amount || 0);
      expensesSum += amt;
      return `<tr><td>${escapeHTML(s.supply_name)}</td><td>${String(p.month).padStart(2, '0')}/${p.year}</td><td class="amt">${money(amt)}</td></tr>`;
    }).join('');
    const grandTotal = expensesSum + (hasOilCol ? Number(incOil.total_cost || 0) : 0);
    billsTableWrap.innerHTML = `<table class="util-bills-table"><tbody>${oilRow}${billRows}<tr class="total-row"><td>${escapeHTML(t('util_total_label'))}</td><td></td><td class="amt">${money(grandTotal)}</td></tr></tbody></table>`;
  }

  purchaseSelect.addEventListener('change', async () => {
    await api('/api/utilities/settings', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ building_id: buildingId, billing_year: p.year, billing_month: p.month, included_oil_purchase_id: purchaseSelect.value ? Number(purchaseSelect.value) : null }),
    });
    await loadBuilding();
    window.refreshHeaderKpis?.(true);
  });

  pdf.addEventListener('click', () => window.open(`/api/pdf/utilities-table?building_id=${buildingId}&year=${p.year}&month=${p.month}`, '_blank', 'noopener'));
  await loadBuilding();
}

export default renderUtilitiesTable;
document.addEventListener('periodChanged', (e) => {
  const c = document.querySelector('#mainContent, main');
  if (c && document.querySelector('.util-table')) renderUtilitiesTable(c, e.detail || {}).catch(() => {});
});
