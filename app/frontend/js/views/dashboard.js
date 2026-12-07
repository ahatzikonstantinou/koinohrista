/* Κεντρική επισκόπηση περιόδου — Vanilla JS ES6 module */
import { t } from '../i18n.js?v=2';
import { appState } from '../state.js';
import { escapeHTML } from '../utils.js';
import { getDashboardData } from '../api.js';

const STORAGE_SPECIAL_MODE = 'koinohrista.dashSpecialMode';
const fmt = new Intl.NumberFormat('el-GR', { style: 'currency', currency: 'EUR' });

function money(value, blankIfZero = false) {
  if (value === '' || value === null || value === undefined) return '';
  const number = Number(value);
  if (!Number.isFinite(number)) return '—';
  if (blankIfZero && Math.abs(number) < 0.005) return '';
  return fmt.format(number);
}

function fmtDate(iso) {
  return !iso ? '' : String(iso).split('-').reverse().join('/');
}

function getSpecialMode() {
  try {
    return localStorage.getItem(STORAGE_SPECIAL_MODE) === 'loose' ? 'loose' : 'compact';
  } catch (_) {
    return 'compact';
  }
}

function setSpecialMode(mode) {
  try {
    localStorage.setItem(STORAGE_SPECIAL_MODE, mode === 'loose' ? 'loose' : 'compact');
  } catch (_) {}
}

function periodFromDetail(detail = {}) {
  return {
    year: detail.year ?? appState.year ?? new Date().getFullYear(),
    month: detail.month ?? appState.month ?? new Date().getMonth() + 1,
  };
}

async function api(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    let msg = await response.text();
    try {
      const parsed = JSON.parse(msg);
      if (parsed.detail) msg = parsed.detail;
    } catch (_) {}
    throw new Error(msg || `HTTP ${response.status}`);
  }
  return response.status === 204 ? null : response.json();
}

function navigateToParoxes(params) {
  try {
    sessionStorage.setItem('koinohrista.paroxesNav', JSON.stringify(params));
  } catch (_) {}
  location.hash = '#/paroxes';
}

function td(label, value, classes = []) {
  const cell = document.createElement('td');
  cell.dataset.label = label;
  if (classes.length) cell.className = classes.filter(Boolean).join(' ');
  cell.textContent = value;
  return cell;
}

function statusBadgeHtml(st) {
  if (st === 'settled') return `<span class="dash-badge dash-badge-settled">${escapeHTML(t('ss_status_settled'))}</span>`;
  if (st === 'partial') return `<span class="dash-badge dash-badge-partial">${escapeHTML(t('ss_status_partial'))}</span>`;
  return `<span class="dash-badge dash-badge-unpaid">${escapeHTML(t('ss_status_unpaid'))}</span>`;
}

function priorityBadgeHtml(p) {
  if (p === 'high') return `<span class="dash-badge dash-badge-high">${escapeHTML(t('ss_prio_high'))}</span>`;
  if (p === 'low') return `<span class="dash-badge dash-badge-low">${escapeHTML(t('ss_prio_low'))}</span>`;
  return `<span class="dash-badge dash-badge-normal">${escapeHTML(t('ss_prio_normal'))}</span>`;
}

function renderKpis(data) {
  const kpis = document.createElement('div');
  kpis.className = 'kpi-grid dashboard-kpis';
  const cards = [
    [t('dash_kpi_unpaid_rent'), Number(data.unpaid_rent || 0), 'debt'],
    [t('dash_kpi_unpaid_utilities'), Number(data.unpaid_utilities || 0), 'debt'],
    [t('dash_kpi_special_unpaid'), Number(data.special_tracking_unpaid || 0), 'debt'],
    [t('dash_kpi_special_advances'), Number(data.special_tracking_advances || 0), 'credit'],
  ];
  cards.forEach(([label, value, tone]) => {
    const card = document.createElement('article');
    card.className = 'card kpi-card';
    const h3 = document.createElement('h3');
    h3.textContent = label;
    const strong = document.createElement('strong');
    strong.className = 'kpi-value';
    if (tone === 'debt' && value > 0.005) strong.classList.add('has-debt');
    if (tone === 'credit' && value > 0.005) strong.classList.add('has-credit');
    strong.textContent = money(value);
    card.append(h3, strong);
    kpis.append(card);
  });
  return kpis;
}

function renderReserveFundBar(reserveList = []) {
  const visible = reserveList.filter((rf) => rf && rf.visible);
  if (!visible.length) return null;

  const bar = document.createElement('section');
  bar.className = 'dash-reserve-bar';
  bar.setAttribute('aria-label', t('dash_reserve_title'));

  visible.forEach((rf) => {
    const bal = Number(rf.balance || 0);
    const refunds = Number(rf.oil_refunds || 0);
    const item = document.createElement('div');
    item.className = 'dash-reserve-item';
    item.innerHTML = `
      <div class="dash-reserve-head">
        <span class="dash-reserve-title">${escapeHTML(t('dash_reserve_title'))} — <strong>${escapeHTML(rf.building_name)}</strong></span>
        <span class="dash-reserve-bal ${bal < -0.005 ? 'balance-negative' : 'balance-positive'}">${escapeHTML(money(bal))}</span>
      </div>
      <div class="dash-reserve-meta">
        <span>${escapeHTML(t('dash_reserve_initial'))}: ${escapeHTML(money(rf.initial_reserve_fund))}</span>
        <span>+ ${escapeHTML(t('dash_reserve_collected'))}: ${escapeHTML(money(rf.utilities_collected))}</span>
        <span>− ${escapeHTML(t('dash_reserve_expenses'))}: ${escapeHTML(money(rf.paid_building_expenses))}</span>
        ${refunds > 0.005 ? `<span>− ${escapeHTML(t('dash_reserve_refunds'))}: ${escapeHTML(money(refunds))}</span>` : ''}
      </div>
    `;
    bar.append(item);
  });
  return bar;
}

function buildExpandRowHtml(sp) {
  const items = sp.items || [];
  const advs = sp.advance_items || [];
  const blocks = [];

  if (items.length) {
    blocks.push(`
      <div class="dash-expand-block">
        <h4>${escapeHTML(t('dash_sp_items_title'))}</h4>
        <table class="dash-mini-table">
          <thead>
            <tr>
              <th>${escapeHTML(t('dash_sp_col_expense'))}</th>
              <th class="center">${escapeHTML(t('dash_sp_col_period'))}</th>
              <th class="num">${escapeHTML(t('dash_col_sp_charged'))}</th>
              <th class="num">${escapeHTML(t('dash_col_sp_collected'))}</th>
              <th class="num">${escapeHTML(t('dash_col_sp_balance'))}</th>
              <th class="center">${escapeHTML(t('dash_col_status'))}</th>
            </tr>
          </thead>
          <tbody>
            ${items
              .map(
                (it) => `<tr>
                  <td>${escapeHTML(it.title)}</td>
                  <td class="center">${escapeHTML(it.period)}</td>
                  <td class="num">${escapeHTML(money(it.charged))}</td>
                  <td class="num">${escapeHTML(money(it.collected))}</td>
                  <td class="num">${escapeHTML(money(it.balance))}</td>
                  <td class="center">${statusBadgeHtml(it.status)}</td>
                </tr>`
              )
              .join('')}
          </tbody>
        </table>
      </div>
    `);
  }

  if (advs.length) {
    blocks.push(`
      <div class="dash-expand-block">
        <h4>${escapeHTML(t('dash_sp_advances_title'))}</h4>
        <table class="dash-mini-table">
          <thead>
            <tr>
              <th>${escapeHTML(t('dash_sp_col_supply'))}</th>
              <th class="num">${escapeHTML(t('dash_sp_col_paid_total'))}</th>
              <th class="num">${escapeHTML(t('dash_sp_col_absorbed'))}</th>
              <th class="num">${escapeHTML(t('dash_sp_col_available'))}</th>
            </tr>
          </thead>
          <tbody>
            ${advs
              .map(
                (a) => `<tr>
                  <td>${escapeHTML(a.supply_name)}</td>
                  <td class="num">${escapeHTML(money(a.total_paid))}</td>
                  <td class="num">${escapeHTML(money(a.absorbed))}</td>
                  <td class="num"><strong>${escapeHTML(money(a.available))}</strong></td>
                </tr>`
              )
              .join('')}
          </tbody>
        </table>
      </div>
    `);
  }
  return `<div class="dash-expand-box">${blocks.join('')}</div>`;
}

function buildPropertiesTable(data, mode, expandedRows, onToggleMode, onToggleAll, onToggleRow) {
  const rows = data.apartments ?? [];
  const spCols = data.special_tracking_columns ?? [];
  const isLoose = mode === 'loose';
  const hasSpCols = spCols.length > 0;

  const expandableIds = rows
    .filter((r) => {
      const sp = r.special_tracking || {};
      return (sp.items && sp.items.length > 0) || (sp.advance_items && sp.advance_items.length > 0);
    })
    .map((r) => r.apartment_id);
  const allExpanded = expandableIds.length > 0 && expandableIds.every((id) => expandedRows.has(id));

  const table = document.createElement('table');
  table.className = 'responsive-table dashboard-properties';

  const modeBtnIcon = isLoose ? '⊟' : '⊞';
  const modeBtnTitle = isLoose ? t('dash_toggle_to_compact') : t('dash_toggle_to_loose');
  const expandAllIcon = allExpanded ? '▾' : '▸';
  const expandAllTitle = allExpanded ? t('dash_collapse_all') : t('dash_expand_all');

  const specialColSpan = isLoose ? (hasSpCols ? spCols.length * 3 + 1 : 2) : 4;
  const totalCols = 6 + 3 + 4 + specialColSpan + 1;
  const rs = isLoose && hasSpCols ? ' rowspan="2"' : '';

  const thead = document.createElement('thead');
  thead.innerHTML = `
    <tr class="group-row">
      <th colspan="6"${rs} class="grp-lease">${escapeHTML(t('dash_grp_lease'))}</th>
      <th colspan="3"${rs} class="grp-rent sec-start">${escapeHTML(t('dash_grp_rent'))}</th>
      <th colspan="4"${rs} class="grp-utilities sec-start">${escapeHTML(t('dash_grp_regular_utils'))}</th>
      <th colspan="${specialColSpan}" class="grp-special sec-start">
        <div class="dash-grp-inner">
          <button type="button" class="dash-mode-btn" id="dashModeToggle" title="${escapeHTML(modeBtnTitle)}" aria-label="${escapeHTML(modeBtnTitle)}">${modeBtnIcon}</button>
          <span class="dash-grp-title-wrap">
            <span>${escapeHTML(t('dash_grp_special'))}</span>
            ${
              !isLoose && expandableIds.length
                ? `<button type="button" class="dash-expand-all-btn" id="dashExpandAll" title="${escapeHTML(expandAllTitle)}" aria-label="${escapeHTML(expandAllTitle)}">${expandAllIcon}</button>`
                : ''
            }
          </span>
        </div>
      </th>
      <th colspan="1"${rs} class="grp-actions sec-start">${escapeHTML(t('dash_grp_actions'))}</th>
    </tr>
    ${
      isLoose && hasSpCols
        ? `<tr class="sub-group-row">
            ${spCols
              .map(
                (c, idx) =>
                  `<th colspan="3" class="grp-special-sub ${idx === 0 ? 'sec-start' : 'sec-sub'}">${escapeHTML(c.title)} <small>(${escapeHTML(c.period)})</small></th>`
              )
              .join('')}
            <th rowspan="2" class="num grp-special-sub sec-sub">${escapeHTML(t('dash_col_sp_advances'))}</th>
          </tr>`
        : ''
    }
    <tr class="sub-row">
      <th>${escapeHTML(t('dash_col_street'))}</th>
      <th>${escapeHTML(t('dash_col_apt'))}</th>
      <th class="center">${escapeHTML(t('dash_col_status'))}</th>
      <th>${escapeHTML(t('dash_col_tenant'))}</th>
      <th class="center">${escapeHTML(t('dash_col_start'))}</th>
      <th class="center">${escapeHTML(t('dash_col_end'))}</th>

      <th class="num sec-start">${escapeHTML(t('dash_col_rent_monthly'))}</th>
      <th class="num">${escapeHTML(t('dash_col_rent_paid'))}</th>
      <th class="num">${escapeHTML(t('dash_col_rent_unpaid'))}</th>

      <th class="num sec-start">${escapeHTML(t('dash_col_util_prev'))}</th>
      <th class="num">${escapeHTML(t('dash_col_util_month'))}</th>
      <th class="num">${escapeHTML(t('dash_col_util_paid'))}</th>
      <th class="num">${escapeHTML(t('dash_col_util_bal'))}</th>

      ${
        !isLoose
          ? `<th class="num sec-start">${escapeHTML(t('dash_col_sp_charged'))}</th>
             <th class="num">${escapeHTML(t('dash_col_sp_collected'))}</th>
             <th class="num">${escapeHTML(t('dash_col_sp_balance'))}</th>
             <th class="num">${escapeHTML(t('dash_col_sp_advances'))}</th>`
          : hasSpCols
          ? spCols
              .map(
                (_, idx) =>
                  `<th class="num ${idx === 0 ? 'sec-start' : 'sec-sub'}">${escapeHTML(t('dash_col_sp_charged_short'))}</th>
                   <th class="num">${escapeHTML(t('dash_col_sp_collected_short'))}</th>
                   <th class="num">${escapeHTML(t('dash_col_sp_balance_short'))}</th>`
              )
              .join('')
          : `<th class="center sec-start">—</th>
             <th class="num">${escapeHTML(t('dash_col_sp_advances'))}</th>`
      }

      <th class="center sec-start">${escapeHTML(t('dash_col_action'))}</th>
    </tr>
  `;

  thead.querySelector('#dashModeToggle')?.addEventListener('click', onToggleMode);
  thead.querySelector('#dashExpandAll')?.addEventListener('click', () => onToggleAll(expandableIds, !allExpanded));

  const tbody = document.createElement('tbody');

  rows.forEach((row) => {
    const tr = document.createElement('tr');
    const isClosed = row.status === 'Κ';
    const isMuted = isClosed || Boolean(row.is_owner_occupied);
    const hasUtilities = row.includes_utilities !== false;
    if (isMuted) tr.classList.add('row-muted');

    const monthlyRent = Number(row.monthly_rent || 0);
    const rentPaid = Number(row.rent_paid || 0);
    const rentUnpaid = Number(row.rent_unpaid || 0);

    const utilPrev = Number(row.utilities_previous_balance || 0);
    const utilMonth = Number(row.utilities_monthly_charge || 0);
    const utilPaid = Number(row.utilities_paid || 0);
    const utilBal = Number(row.utilities_balance || 0);

    const sp = row.special_tracking || { charged: 0, collected: 0, balance: 0, advances: 0, items: [], advance_items: [] };
    const spCharged = Number(sp.charged || 0);
    const spCollected = Number(sp.collected || 0);
    const spBalance = Number(sp.balance || 0);
    const spAdvances = Number(sp.advances || 0);
    const hasExpandDetails = (sp.items && sp.items.length > 0) || (sp.advance_items && sp.advance_items.length > 0);
    const isExpanded = !isLoose && hasExpandDetails && expandedRows.has(row.apartment_id);

    const statusClass = isClosed ? 'cell-closed-badge' : 'cell-open-badge';
    const rentUnpaidClass = !isMuted && monthlyRent > 0 ? (rentUnpaid > 0.005 ? 'cell-debt' : 'cell-paid') : '';
    const utilPrevClass = !isClosed && hasUtilities ? (utilPrev > 0.005 ? 'cell-debt' : utilPrev < -0.005 ? 'cell-credit' : '') : '';
    const utilBalClass = !isClosed && hasUtilities ? (utilBal > 0.005 && !isMuted ? 'cell-debt' : utilBal < -0.005 ? 'cell-credit' : '') : '';

    tr.append(
      td(t('dash_col_street'), row.building_name ?? '—'),
      td(t('dash_col_apt'), row.apartment_name ?? '—'),
      td(t('dash_col_status'), row.status ?? '—', ['center', statusClass]),
      td(t('dash_col_tenant'), row.tenant_name ?? '—'),
      td(t('dash_col_start'), row.start_date || '', ['center']),
      td(t('dash_col_end'), row.end_date || '', ['center']),

      td(t('dash_col_rent_monthly'), isMuted ? '' : money(monthlyRent), ['num', 'sec-start']),
      td(t('dash_col_rent_paid'), isMuted ? '' : money(rentPaid), ['num']),
      td(t('dash_col_rent_unpaid'), isMuted ? '' : money(rentUnpaid), ['num', rentUnpaidClass]),

      td(t('dash_col_util_prev'), isClosed || !hasUtilities ? '' : money(utilPrev, true), ['num', 'sec-start', utilPrevClass]),
      td(t('dash_col_util_month'), isClosed || !hasUtilities ? '' : money(utilMonth, true), ['num']),
      td(t('dash_col_util_paid'), isClosed || !hasUtilities ? '' : money(utilPaid, true), ['num']),
      td(t('dash_col_util_bal'), isClosed || !hasUtilities ? '' : money(utilBal, true), ['num', utilBalClass])
    );

    if (!isLoose) {
      const spChgCell = document.createElement('td');
      spChgCell.dataset.label = t('dash_col_sp_charged');
      spChgCell.className = 'num sec-start';
      const wrapInner = document.createElement('span');
      wrapInner.className = 'dash-sp-first-cell';
      if (hasExpandDetails) {
        const rowBtn = document.createElement('button');
        rowBtn.type = 'button';
        rowBtn.className = 'dash-row-toggle';
        rowBtn.textContent = isExpanded ? '▾' : '▸';
        rowBtn.title = t('dash_expand_row');
        rowBtn.setAttribute('aria-expanded', String(isExpanded));
        rowBtn.addEventListener('click', () => onToggleRow(row.apartment_id));
        wrapInner.append(rowBtn);
      } else {
        const spacer = document.createElement('span');
        spacer.className = 'dash-row-spacer';
        wrapInner.append(spacer);
      }
      const amtSpan = document.createElement('span');
      amtSpan.textContent = money(spCharged, true);
      wrapInner.append(amtSpan);
      spChgCell.append(wrapInner);

      const spBalClass = !isMuted && spBalance > 0.005 ? 'cell-debt' : spCharged > 0.005 && spBalance <= 0.005 ? 'cell-paid' : '';
      const spAdvClass = !isClosed && spAdvances > 0.005 ? 'cell-credit' : '';
      tr.append(
        spChgCell,
        td(t('dash_col_sp_collected'), money(spCollected, true), ['num']),
        td(t('dash_col_sp_balance'), money(spBalance, true), ['num', spBalClass]),
        td(t('dash_col_sp_advances'), isClosed ? '' : money(spAdvances, true), ['num', spAdvClass])
      );
    } else if (hasSpCols) {
      const byBill = new Map((sp.items || []).map((it) => [it.bill_id, it]));
      spCols.forEach((col, idx) => {
        const it = byBill.get(col.bill_id);
        const chg = it ? Number(it.charged || 0) : 0;
        const colAmt = it ? Number(it.collected || 0) : 0;
        const bal = it ? Number(it.balance || 0) : 0;
        const balCls = !isMuted && bal > 0.005 ? 'cell-debt' : chg > 0.005 && bal <= 0.005 ? 'cell-paid' : '';
        tr.append(
          td(`${col.title} — ${t('dash_col_sp_charged_short')}`, money(chg, true), ['num', idx === 0 ? 'sec-start' : 'sec-sub']),
          td(`${col.title} — ${t('dash_col_sp_collected_short')}`, money(colAmt, true), ['num']),
          td(`${col.title} — ${t('dash_col_sp_balance_short')}`, money(bal, true), ['num', balCls])
        );
      });
      const spAdvClass = !isClosed && spAdvances > 0.005 ? 'cell-credit' : '';
      tr.append(td(t('dash_col_sp_advances'), isClosed ? '' : money(spAdvances, true), ['num', 'sec-sub', spAdvClass]));
    } else {
      const spAdvClass = !isClosed && spAdvances > 0.005 ? 'cell-credit' : '';
      tr.append(
        td(t('dash_grp_special'), '—', ['center', 'sec-start']),
        td(t('dash_col_sp_advances'), isClosed ? '' : money(spAdvances, true), ['num', spAdvClass])
      );
    }

    const actionCell = document.createElement('td');
    actionCell.dataset.label = t('dash_col_action');
    actionCell.className = 'center sec-start';
    const goBtn = document.createElement('button');
    goBtn.type = 'button';
    goBtn.className = 'btn btn-secondary';
    goBtn.textContent = t('dash_btn_receipt_notice');
    goBtn.addEventListener('click', () => {
      sessionStorage.setItem('selectedApartmentId', String(row.apartment_id));
      location.hash = '#/pliromes';
    });
    actionCell.append(goBtn);
    tr.append(actionCell);
    tbody.append(tr);

    if (!isLoose && hasExpandDetails) {
      const expTr = document.createElement('tr');
      expTr.className = 'dash-expand-row';
      expTr.hidden = !isExpanded;
      const expTd = document.createElement('td');
      expTd.colSpan = totalCols;
      expTd.innerHTML = buildExpandRowHtml(sp);
      expTr.append(expTd);
      tbody.append(expTr);
    }
  });

  if (!rows.length) {
    const tr = document.createElement('tr');
    const cell = td(t('dash_table_title'), t('dash_empty_rows'), ['center']);
    cell.colSpan = totalCols;
    tr.append(cell);
    tbody.append(tr);
  }

  table.append(thead, tbody);
  return { table, expandableIds, allExpanded };
}

function renderUnsettledCard(data) {
  const card = document.createElement('section');
  card.className = 'card';
  const list = data.unsettled_summary ?? [];
  const depCount = Number(data.departed_debts_count || 0);

  card.innerHTML = `
    <div class="dash-card-head">
      <h2>
        ${escapeHTML(t('dash_unsettled_title'))}
        ${list.length ? `<span class="dash-badge dash-badge-unpaid">${list.length}</span>` : ''}
        ${depCount > 0 ? `<span class="dash-badge dash-badge-partial">${escapeHTML(t('dash_unsettled_departed_badge'))}: ${depCount}</span>` : ''}
      </h2>
      <button type="button" class="btn btn-secondary" id="dashGoUnsettled">${escapeHTML(t('dash_unsettled_all_btn'))}</button>
    </div>
    ${
      list.length
        ? `<div class="table-wrap">
            <table class="data-table responsive-table dash-unsettled-table">
              <thead>
                <tr>
                  <th>${escapeHTML(t('dash_unsettled_col_name'))}</th>
                  <th class="center">${escapeHTML(t('dash_unsettled_col_period'))}</th>
                  <th class="num">${escapeHTML(t('dash_unsettled_col_cost'))}</th>
                  <th class="num">${escapeHTML(t('dash_unsettled_col_paid'))}</th>
                  <th class="num">${escapeHTML(t('dash_unsettled_col_rem'))}</th>
                  <th class="center">${escapeHTML(t('dash_col_action'))}</th>
                </tr>
              </thead>
              <tbody>
                ${list
                  .map(
                    (it) => `<tr>
                      <td data-label="${escapeHTML(t('dash_unsettled_col_name'))}"><strong>${escapeHTML(it.title)}</strong> <small class="dash-badge dash-badge-muted">${escapeHTML(it.building_name)}</small></td>
                      <td data-label="${escapeHTML(t('dash_unsettled_col_period'))}" class="center">${escapeHTML(it.period)}</td>
                      <td data-label="${escapeHTML(t('dash_unsettled_col_cost'))}" class="num">${escapeHTML(money(it.total_cost))}</td>
                      <td data-label="${escapeHTML(t('dash_unsettled_col_paid'))}" class="num">${escapeHTML(money(it.tenants_paid_total))}</td>
                      <td data-label="${escapeHTML(t('dash_unsettled_col_rem'))}" class="num balance-negative"><strong>${escapeHTML(money(it.remaining))}</strong></td>
                      <td data-label="${escapeHTML(t('dash_col_action'))}" class="center">
                        <button type="button" class="btn btn-secondary dash-unsettled-go" data-bid="${it.building_id}" data-y="${it.year}" data-m="${it.month}" data-bill="${it.bill_id}">${escapeHTML(t('dash_unsettled_goto'))}</button>
                      </td>
                    </tr>`
                  )
                  .join('')}
              </tbody>
            </table>
          </div>`
        : `<div class="dash-empty-note">${escapeHTML(t('dash_unsettled_empty'))}</div>`
    }
  `;

  card.querySelector('#dashGoUnsettled')?.addEventListener('click', () => {
    navigateToParoxes({ tab: 'unsettled', building_id: list[0]?.building_id || undefined });
  });
  card.querySelectorAll('.dash-unsettled-go').forEach((btn) =>
    btn.addEventListener('click', () => {
      navigateToParoxes({
        tab: 'daily',
        building_id: Number(btn.dataset.bid),
        year: Number(btn.dataset.y),
        month: Number(btn.dataset.m),
        bill_id: Number(btn.dataset.bill),
      });
    })
  );
  return card;
}

async function openConvertTaskDialog(task, period, onDone) {
  let profiles = [];
  let apts = [];
  try {
    [profiles, apts] = await Promise.all([
      api(`/api/allocation-profiles?building_id=${task.building_id}`),
      api(`/api/apartments?building_id=${task.building_id}`),
    ]);
  } catch (_) {}

  const defaultDate = `${period.year}-${String(period.month).padStart(2, '0')}-01`;
  const dlg = document.createElement('dialog');
  dlg.style.cssText = 'border:1px solid #94a3b8;border-radius:10px;padding:18px;max-width:480px;width:92%';
  dlg.innerHTML = `
    <h3 style="margin-top:0">${escapeHTML(t('ss_task_convert'))}: ${escapeHTML(task.title)}</h3>
    <form id="dash-conv-form" class="ss-form">
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:10px">
        <label style="display:flex;flex-direction:column;gap:4px;font-size:0.84rem">${escapeHTML(t('ss_bill_date'))}<input name="bill_date" type="date" value="${defaultDate}" required></label>
        <label style="display:flex;flex-direction:column;gap:4px;font-size:0.84rem">${escapeHTML(t('ss_amount_eur'))}<input name="amount" type="number" step="0.01" min="0" value="${task.estimated_cost ?? 0}" required></label>
        <label style="display:flex;flex-direction:column;gap:4px;font-size:0.84rem">${escapeHTML(t('ss_allocation_mode'))}
          <select name="allocation_target">
            <option value="owner_only">${escapeHTML(t('ss_mode_owner_only'))}</option>
            <option value="profile">${escapeHTML(t('ss_mode_profile'))}</option>
            <option value="apartments">${escapeHTML(t('ss_mode_apartments'))}</option>
          </select>
        </label>
        <label id="dash-conv-prof" style="display:flex;flex-direction:column;gap:4px;font-size:0.84rem" hidden>${escapeHTML(t('ss_allocation_profile'))}
          <select name="allocation_profile_id">
            <option value="">${escapeHTML(t('ss_profile_select_ph'))}</option>
            ${profiles.map((p) => `<option value="${p.id}">${escapeHTML(p.name)}</option>`).join('')}
          </select>
        </label>
        <label id="dash-conv-owner" style="display:flex;flex-direction:column;gap:4px;font-size:0.84rem">${escapeHTML(t('ss_owner_apt_optional'))}
          <select name="owner_apartment_id">
            <option value="">${escapeHTML(t('ss_owner_whole_building'))}</option>
            ${apts.map((a) => `<option value="${a.id}" ${task.apartment_id === a.id ? 'selected' : ''}>${escapeHTML(a.name)}</option>`).join('')}
          </select>
        </label>
      </div>
      <div id="dash-conv-apts" style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:10px" hidden>
        ${apts.map((a) => `<label class="ss-check-inline"><input type="checkbox" name="capt_${a.id}" value="${a.id}" ${task.apartment_id === a.id ? 'checked' : ''}><span>${escapeHTML(a.name)}</span></label>`).join('')}
      </div>
      <label class="ss-check-inline" style="margin-bottom:12px"><input type="checkbox" name="track_settlement"><span>${escapeHTML(t('ss_track_settlement'))}</span></label>
      <div style="display:flex;gap:8px;justify-content:flex-end">
        <button type="button" class="btn btn-secondary" id="dash-conv-cancel">${escapeHTML(t('ss_cancel'))}</button>
        <button type="submit" class="btn">${escapeHTML(t('ss_task_convert'))}</button>
      </div>
    </form>
  `;
  document.body.append(dlg);
  const form = dlg.querySelector('#dash-conv-form');
  const syncMode = () => {
    const tg = form.elements.allocation_target.value;
    dlg.querySelector('#dash-conv-prof').hidden = tg !== 'profile';
    dlg.querySelector('#dash-conv-owner').hidden = tg !== 'owner_only';
    dlg.querySelector('#dash-conv-apts').hidden = tg !== 'apartments';
  };
  form.elements.allocation_target.addEventListener('change', syncMode);
  syncMode();
  dlg.querySelector('#dash-conv-cancel').addEventListener('click', () => { dlg.close(); dlg.remove(); });
  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const fd = new FormData(form);
    const tg = fd.get('allocation_target');
    const payload = {
      bill_date: fd.get('bill_date'),
      billing_year: period.year,
      billing_month: period.month,
      amount: Number(fd.get('amount') || 0),
      description: task.title,
      allocation_target: tg,
      allocation_profile_id: tg === 'profile' && fd.get('allocation_profile_id') ? Number(fd.get('allocation_profile_id')) : null,
      owner_apartment_id: tg === 'owner_only' && fd.get('owner_apartment_id') ? Number(fd.get('owner_apartment_id')) : null,
      target_apartment_ids: tg === 'apartments' ? apts.filter((a) => form.elements[`capt_${a.id}`]?.checked).map((a) => a.id) : [],
      track_settlement: tg !== 'owner_only' && form.elements.track_settlement.checked,
    };
    try {
      await api(`/api/maintenance-tasks/${task.id}/convert-to-expense`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      dlg.close();
      dlg.remove();
      await onDone();
    } catch (err) {
      alert(err.message);
    }
  });
  dlg.showModal();
}

function renderPlanningCard(data, period, onReload) {
  const card = document.createElement('section');
  card.className = 'card';
  const reminders = data.active_reminders ?? [];
  const tasks = data.pending_tasks ?? [];
  const totalCount = reminders.length + tasks.length;

  card.innerHTML = `
    <div class="dash-card-head">
      <h2>
        ${escapeHTML(t('dash_planning_title'))}
        ${totalCount > 0 ? `<span class="dash-badge dash-badge-info">${totalCount}</span>` : ''}
      </h2>
      <button type="button" class="btn btn-secondary" id="dashGoPlanning">${escapeHTML(t('dash_planning_goto'))}</button>
    </div>

    <div class="dash-sub-title">${escapeHTML(t('dash_reminders_sub'))} (${String(period.month).padStart(2, '0')}/${period.year})</div>
    ${
      reminders.length
        ? reminders
            .map(
              (r) => `<div class="dash-list-item is-reminder">
                <div class="dash-list-meta">
                  <strong>${escapeHTML(r.title)}</strong>
                  ${r.window_label ? `<span>— ${escapeHTML(r.window_label)}</span>` : ''}
                  <span class="dash-badge dash-badge-muted">${escapeHTML(r.building_name)}</span>
                  <span class="dash-badge dash-badge-info">${String(r.start_month).padStart(2, '0')}–${String(r.end_month).padStart(2, '0')}</span>
                  ${r.is_prepaid_or_free ? `<span class="dash-badge dash-badge-settled">${escapeHTML(t('ss_win_prepaid'))}</span>` : ''}
                  ${r.estimated_amount != null ? `<strong>${escapeHTML(money(r.estimated_amount))}</strong>` : ''}
                </div>
                <div class="dash-list-actions">
                  <button type="button" class="btn dash-rem-copy" data-rule="${r.rule_id}" data-win="${r.window_id || ''}" data-bid="${r.building_id}">${escapeHTML(t('ss_rem_copy_expense'))}</button>
                  <button type="button" class="btn btn-secondary dash-rem-act" data-act="complete" data-rule="${r.rule_id}" data-win="${r.window_id || ''}" data-y="${r.occurrence_year}" data-m="${r.occurrence_month}">${escapeHTML(t('ss_rem_complete'))}</button>
                  <button type="button" class="btn btn-secondary dash-rem-act" data-act="skip" data-rule="${r.rule_id}" data-win="${r.window_id || ''}" data-y="${r.occurrence_year}" data-m="${r.occurrence_month}">${escapeHTML(t('ss_rem_skip'))}</button>
                </div>
              </div>`
            )
            .join('')
        : `<div class="dash-empty-note">${escapeHTML(t('ss_reminders_empty'))}</div>`
    }

    <div class="dash-sub-title">${escapeHTML(t('dash_tasks_sub'))}</div>
    ${
      tasks.length
        ? tasks
            .map(
              (tk) => `<div class="dash-list-item">
                <div class="dash-list-meta">
                  ${priorityBadgeHtml(tk.priority)}
                  <strong>${escapeHTML(tk.title)}</strong>
                  <span class="dash-badge dash-badge-muted">${escapeHTML(tk.building_name)}${tk.apartment_name ? ` / ${escapeHTML(tk.apartment_name)}` : ''}</span>
                  ${tk.due_date ? `<small>${escapeHTML(fmtDate(tk.due_date))}</small>` : ''}
                  ${tk.estimated_cost != null ? `<strong>${escapeHTML(money(tk.estimated_cost))}</strong>` : ''}
                </div>
                <div class="dash-list-actions">
                  <button type="button" class="btn btn-secondary dash-task-done" data-id="${tk.id}">${escapeHTML(t('dash_task_done'))}</button>
                  <button type="button" class="btn dash-task-conv" data-id="${tk.id}">${escapeHTML(t('ss_task_convert'))}</button>
                </div>
              </div>`
            )
            .join('')
        : `<div class="dash-empty-note">${escapeHTML(t('dash_tasks_empty'))}</div>`
    }
  `;

  card.querySelector('#dashGoPlanning')?.addEventListener('click', () => {
    navigateToParoxes({ tab: 'planning', building_id: reminders[0]?.building_id || tasks[0]?.building_id || undefined });
  });

  card.querySelectorAll('.dash-rem-copy').forEach((btn) =>
    btn.addEventListener('click', async () => {
      const qs = new URLSearchParams({ year: String(period.year), month: String(period.month) });
      if (btn.dataset.win) qs.set('window_id', btn.dataset.win);
      try {
        const tpl = await api(`/api/recurring-rules/${btn.dataset.rule}/copy-template?${qs.toString()}`);
        navigateToParoxes({ tab: 'daily', building_id: Number(btn.dataset.bid), prefill: tpl });
      } catch (err) {
        alert(err.message);
      }
    })
  );

  card.querySelectorAll('.dash-rem-act').forEach((btn) =>
    btn.addEventListener('click', async () => {
      try {
        await api(`/api/recurring-rules/${btn.dataset.rule}/action`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            action: btn.dataset.act,
            occurrence_year: Number(btn.dataset.y),
            occurrence_month: Number(btn.dataset.m),
            window_id: btn.dataset.win ? Number(btn.dataset.win) : null,
          }),
        });
        await onReload();
      } catch (err) {
        alert(err.message);
      }
    })
  );

  card.querySelectorAll('.dash-task-done').forEach((btn) =>
    btn.addEventListener('click', async () => {
      try {
        await api(`/api/maintenance-tasks/${btn.dataset.id}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ status: 'completed' }),
        });
        await onReload();
      } catch (err) {
        alert(err.message);
      }
    })
  );

  card.querySelectorAll('.dash-task-conv').forEach((btn) =>
    btn.addEventListener('click', () => {
      const task = tasks.find((x) => String(x.id) === btn.dataset.id);
      if (task) openConvertTaskDialog(task, period, onReload);
    })
  );

  return card;
}

export function renderDashboard(container, data = {}, ctx = {}) {
  const period = ctx.period || { year: data.year ?? appState.year, month: data.month ?? appState.month };
  const expandedRows = ctx.expandedRows || new Set();
  const onReload = ctx.onReload || (() => initDashboard(container, period));

  const redraw = () => renderDashboard(container, data, { period, expandedRows, onReload });

  const mode = getSpecialMode();
  const onToggleMode = () => {
    setSpecialMode(mode === 'loose' ? 'compact' : 'loose');
    redraw();
  };
  const onToggleAll = (ids, shouldExpand) => {
    ids.forEach((id) => (shouldExpand ? expandedRows.add(id) : expandedRows.delete(id)));
    redraw();
  };
  const onToggleRow = (aptId) => {
    if (expandedRows.has(aptId)) expandedRows.delete(aptId);
    else expandedRows.add(aptId);
    redraw();
  };

  const elements = [renderKpis(data)];
  const reserveBar = renderReserveFundBar(data.reserve_fund || []);
  if (reserveBar) elements.push(reserveBar);

  const { table, expandableIds, allExpanded } = buildPropertiesTable(
    data,
    mode,
    expandedRows,
    onToggleMode,
    onToggleAll,
    onToggleRow
  );

  const sectionHead = document.createElement('div');
  sectionHead.className = 'dash-section-head';
  const heading = document.createElement('h2');
  heading.textContent = t('dash_table_title');
  const mobileControls = document.createElement('div');
  mobileControls.className = 'dash-mobile-controls';

  const mobModeBtn = document.createElement('button');
  mobModeBtn.type = 'button';
  mobModeBtn.className = 'btn btn-secondary';
  mobModeBtn.textContent = `${mode === 'loose' ? '⊟' : '⊞'} ${t(mode === 'loose' ? 'dash_mode_compact' : 'dash_mode_loose')}`;
  mobModeBtn.addEventListener('click', onToggleMode);
  mobileControls.append(mobModeBtn);

  if (mode !== 'loose' && expandableIds.length) {
    const mobExpBtn = document.createElement('button');
    mobExpBtn.type = 'button';
    mobExpBtn.className = 'btn btn-secondary';
    mobExpBtn.textContent = `${allExpanded ? '▾' : '▸'} ${t(allExpanded ? 'dash_collapse_all' : 'dash_expand_all')}`;
    mobExpBtn.addEventListener('click', () => onToggleAll(expandableIds, !allExpanded));
    mobileControls.append(mobExpBtn);
  }
  sectionHead.append(heading, mobileControls);

  const tableWrap = document.createElement('div');
  tableWrap.className = 'dash-table-wrap';
  tableWrap.append(table);

  const bottomGrid = document.createElement('div');
  bottomGrid.className = 'dash-bottom-grid';
  bottomGrid.append(renderUnsettledCard(data), renderPlanningCard(data, period, onReload));

  elements.push(sectionHead, tableWrap, bottomGrid);
  container.replaceChildren(...elements);
}

export async function initDashboard(container = document.querySelector('#dashboard-view, #dashboard, main'), detail = {}) {
  if (!container) return;
  const period = periodFromDetail(detail);
  const expandedRows = new Set();

  const reload = async () => {
    const data = await getDashboardData(period.year, period.month, { force: true });
    renderDashboard(container, data, { period, expandedRows, onReload: reload });
    window.refreshHeaderKpis?.(false);
  };

  try {
    const data = await getDashboardData(period.year, period.month, { signal: detail?.signal });
    if (detail?.signal?.aborted) return;
    renderDashboard(container, data, { period, expandedRows, onReload: reload });
  } catch (error) {
    if (error?.name === 'AbortError' || detail?.signal?.aborted) return;
    container.replaceChildren();
    const alertBox = document.createElement('div');
    alertBox.className = 'alert alert-error';
    alertBox.textContent = `${t('dash_load_error')}: ${error.message}`;
    container.append(alertBox);
  }
}

export default initDashboard;
