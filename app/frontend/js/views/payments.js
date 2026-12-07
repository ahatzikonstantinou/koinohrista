/* Πληρωμές ενοικιαστών, shell καρτελών & shared context — Vanilla JS ES module */
import { t } from '../i18n.js?v=2';
import { escapeHTML } from '../utils.js';
import { getDashboardData } from '../api.js';
import { initReceiptsTab } from './payments_receipts.js';
import { initBankingTab } from './payments_banking.js';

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
    .pay-table th, .pay-table td { white-space: nowrap; }
    .helper-col { background-color: #f1f5f9; color: #475569; } .pay-table.hide-helpers .helper-col { display: none; }
    .badge-yes { background: #dcfce7; color: #166534; font-weight: 400; } .badge-no { background: #f1f5f9; color: #64748b; }
    .rec-link { background: none; border: none; color: #166534; font-weight: 400; text-decoration: underline; cursor: pointer; padding: 0; font: inherit; }
    tr.row-highlight td { outline: 2px solid #2563eb; background-color: #eff6ff !important; }
    dialog.rec-dialog { border: 1px solid #94a3b8; border-radius: 8px; padding: 18px; max-width: 420px; width: 92%; }
    dialog.rec-dialog::backdrop { background: rgba(15, 23, 42, 0.45); }
    .pay-pins-details { border: 1px solid #cbd5e1; border-radius: 8px; padding: 10px 12px; margin: 10px 0 12px; background: #f8fafc; }
    .pay-pins-details > summary { cursor: pointer; font-weight: 600; font-size: 0.88rem; color: #1e293b; user-select: none; }
    .pay-pins-live { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin: 10px 0 8px; padding: 6px 10px; border-radius: 6px; background: #eff6ff; color: #1e40af; font-size: 0.84rem; font-weight: 600; }
    .pay-pins-live.over-limit { background: #fee2e2; color: #991b1b; }
    .pay-pin-row { display: grid; grid-template-columns: minmax(190px, 2fr) minmax(95px, 1fr) minmax(130px, 1.3fr) auto; gap: 8px; align-items: center; margin-bottom: 6px; }
    .pay-pin-row .pin-del-btn { padding: 4px 10px; min-height: 0; }
    .pay-alloc-badges { display: flex; flex-wrap: wrap; gap: 4px; max-width: 240px; white-space: normal; }
    .pay-badge { display: inline-flex; align-items: center; gap: 3px; padding: 2px 7px; border-radius: 999px; font-size: 0.72rem; font-weight: 600; white-space: nowrap; }
    .pay-badge-pin { background: #dbeafe; color: #1e40af; }
    .pay-badge-fifo { background: #ccfbf1; color: #115e59; }
    .pay-badge-advance { background: #fef3c7; color: #92400e; }
    .pay-badge-lock { background: #e2e8f0; color: #334155; }
    .bank-util-opts { margin-top: 6px; display: flex; flex-direction: column; gap: 4px; }
    .bank-pins-details { border: 1px solid #cbd5e1; border-radius: 6px; padding: 5px 8px; background: #f8fafc; font-size: 0.8rem; }
    .bank-pins-details > summary { cursor: pointer; font-weight: 600; color: #334155; }
    .bank-pin-row { display: flex; gap: 4px; align-items: center; margin-top: 4px; }
    .bank-pin-row select { max-width: 170px; font-size: 0.78rem; }
    .bank-pin-row input { width: 74px; font-size: 0.78rem; }
    @media (max-width: 767px) { .pay-pin-row { grid-template-columns: 1fr 1fr; } }
  `;
  document.head.append(style);
}

const SOURCE_META = {
  open_banking: { icon: '🏛️', tipKey: 'pay_src_open_banking' },
  excel_import: { icon: '📊', tipKey: 'pay_src_excel' },
  manual:       { icon: '🖐️', tipKey: 'pay_src_manual' },
};

function sourceBadgeHtml(source, amountVal) {
  const formatted = money(amountVal, true);
  if (!formatted) return '';
  const meta = SOURCE_META[source] || { icon: '💳', tipKey: 'pay_src_other' };
  const tip = escapeHTML(t(meta.tipKey));
  return `<span class="pay-src-wrap"><button type="button" class="pay-src-btn" data-tip="${tip}" aria-label="${tip}">${meta.icon}</button>${formatted}</span>`;
}

export async function initPayments(container = document.querySelector('#mainContent, main'), detail = {}) {
  if (!container) return;
  addPaymentsStyles();
  const p = period(detail);

  container.innerHTML = `
    <section class="page payments-page">
      <div class="page-header">
        <div>
          <p class="eyebrow">${escapeHTML(t('pay_eyebrow'))}</p>
          <h1 id="pay-page-title">${escapeHTML(t('pay_tab_payments'))}</h1>
          <span class="period-label" data-period-label></span>
        </div>
        <div id="pay-header-actions" style="display:flex; gap:8px; flex-wrap:wrap">
          <button type="button" id="init-month-btn" class="btn">${escapeHTML(t('pay_init_month_btn'))}</button>
          <button type="button" id="toggle-helpers-btn" class="btn btn-secondary">${escapeHTML(t('pay_show_helpers_btn'))}</button>
        </div>
      </div>

      <div class="tabs">
        <button type="button" id="tab-pay" class="tab active">${escapeHTML(t('pay_tab_payments'))}</button>
        <button type="button" id="tab-rec" class="tab">${escapeHTML(t('pay_tab_receipts'))}</button>
        <button type="button" id="tab-bank" class="tab">${escapeHTML(t('pay_tab_banking'))}</button>
      </div>

      <section id="pane-pay">
        <form id="pay-form" class="card payment-form">
          <div class="form-grid">
            <label>${escapeHTML(t('pay_fld_building'))}<select id="pay-building" required></select></label>
            <label>${escapeHTML(t('pay_fld_apartment'))}<select name="apartment_id" id="pay-apartment" required></select></label>
            <label>${escapeHTML(t('pay_fld_rent_date'))}<input name="rent_payment_date" type="date"></label>
            <label>${escapeHTML(t('pay_fld_rent_amount'))}<input name="rent_amount_paid" type="number" step="0.01"></label>
            <label>${escapeHTML(t('pay_fld_util_init'))}
              <div class="input-with-btn">
                <input name="utilities_initial_amount" id="pay-util-init" type="number" step="0.01">
                <button type="button" id="calc-util-init-btn" class="btn btn-secondary">${escapeHTML(t('pay_calc_btn'))}</button>
              </div>
            </label>
            <label>${escapeHTML(t('pay_fld_util_date'))}<input name="utilities_payment_date" type="date"></label>
            <label>${escapeHTML(t('pay_fld_util_amount'))}<input name="utilities_amount_paid" id="pay-util-amt" type="number" step="0.01"></label>
            <label>${escapeHTML(t('pay_fld_reserved_supply'))}
              <select name="reserved_supply_id" id="pay-reserved-supply"></select>
            </label>
            <label>${escapeHTML(t('pay_fld_notes'))}<input name="notes" type="text"></label>
          </div>

          <details id="pay-pins-details" class="pay-pins-details">
            <summary>${escapeHTML(t('pay_pins_summary'))}</summary>
            <div id="pay-pins-live" class="pay-pins-live"></div>
            <div id="pay-pins-list"></div>
            <button type="button" id="add-pin-row-btn" class="btn btn-secondary" style="margin-top:4px">+ ${escapeHTML(t('pay_pins_add_btn'))}</button>
          </details>

          <div style="display:flex; gap:8px">
            <button type="submit" id="pay-submit-btn" class="btn">${escapeHTML(t('pay_submit_create'))}</button>
            <button type="button" id="pay-cancel-btn" class="btn btn-secondary" hidden>${escapeHTML(t('pay_cancel_edit'))}</button>
          </div>
        </form>
        <div id="pay-table-wrap" style="overflow-x:auto; margin-top:14px"></div>
      </section>

      <section id="pane-rec" hidden>
        <form id="rec-edit-form" class="card payment-form" hidden>
          <h3>${escapeHTML(t('rec_edit_title'))}</h3>
          <div class="form-grid">
            <label>${escapeHTML(t('rec_fld_apt_tenant'))}<input id="rec-edit-label" type="text" disabled></label>
            <label>${escapeHTML(t('rec_fld_issue_date'))}<input name="issue_date" type="date" required></label>
            <label>${escapeHTML(t('rec_fld_carryover'))}
              <div class="input-with-btn">
                <input name="carryover_balance" id="rec-edit-bal" type="number" step="0.01" required>
                <button type="button" id="rec-edit-recalc" class="btn btn-secondary">${escapeHTML(t('rec_recalc_btn'))}</button>
              </div>
            </label>
            <label>${escapeHTML(t('pay_fld_notes'))}<input name="notes" type="text"></label>
          </div>
          <div style="display:flex; gap:8px">
            <button type="submit" class="btn">${escapeHTML(t('rec_save_btn'))}</button>
            <button type="button" id="rec-edit-cancel" class="btn btn-secondary">${escapeHTML(t('ss_cancel'))}</button>
          </div>
        </form>
        <div id="rec-table-wrap" style="overflow-x:auto; margin-top:14px"></div>
      </section>

      <section id="pane-bank" hidden>
        <div id="bank-mock-slot"></div>
        <div class="card banking-toolbar">
          <div id="bank-conn-status"></div>
          <div class="banking-controls">
            <select id="bank-aspsp-select" aria-label="${escapeHTML(t('bank_select_aria'))}">
              <option value="National Bank of Greece">${escapeHTML(t('bank_nbg'))}</option>
              <option value="Piraeus Bank">${escapeHTML(t('bank_piraeus'))}</option>
              <option value="Alpha Bank">${escapeHTML(t('bank_alpha'))}</option>
              <option value="Eurobank">${escapeHTML(t('bank_eurobank'))}</option>
            </select>
            <button type="button" id="bank-connect-btn" class="btn">${escapeHTML(t('bank_connect_btn'))}</button>
            <button type="button" id="bank-sync-btn" class="btn btn-secondary">${escapeHTML(t('bank_sync_btn'))}</button>
          </div>
        </div>
        <div class="bank-filter-bar">
          <button type="button" class="btn bank-status-filter" data-status="pending_review">${escapeHTML(t('bank_filter_pending'))}</button>
          <button type="button" class="btn btn-secondary bank-status-filter" data-status="matched">${escapeHTML(t('bank_filter_matched'))}</button>
          <button type="button" class="btn btn-secondary bank-status-filter" data-status="ignored">${escapeHTML(t('bank_filter_ignored'))}</button>
        </div>
        <div id="bank-tx-wrap" style="overflow-x:auto"></div>
      </section>
    </section>
  `;

  const tabPay = container.querySelector('#tab-pay');
  const tabRec = container.querySelector('#tab-rec');
  const tabBank = container.querySelector('#tab-bank');
  const panePay = container.querySelector('#pane-pay');
  const paneRec = container.querySelector('#pane-rec');
  const paneBank = container.querySelector('#pane-bank');
  const pageTitle = container.querySelector('#pay-page-title');
  const headerActions = container.querySelector('#pay-header-actions');

  let receiptsTab = null;
  let bankingTab = null;

  function switchTab(target) {
    tabPay.className = target === 'pay' ? 'tab active' : 'tab';
    tabRec.className = target === 'rec' ? 'tab active' : 'tab';
    tabBank.className = target === 'bank' ? 'tab active' : 'tab';
    panePay.hidden = target !== 'pay';
    paneRec.hidden = target !== 'rec';
    paneBank.hidden = target !== 'bank';
    if (pageTitle) {
      pageTitle.textContent = target === 'pay'
        ? t('pay_tab_payments')
        : (target === 'rec' ? t('pay_tab_receipts') : t('pay_tab_banking'));
    }
    if (headerActions) headerActions.style.display = target === 'pay' ? 'flex' : 'none';
    if (target === 'bank' && bankingTab) bankingTab.loadBankingView();
  }
  tabBank.addEventListener('click', () => switchTab('bank'));
  tabPay.addEventListener('click', () => switchTab('pay'));
  tabRec.addEventListener('click', () => switchTab('rec'));

  let showHelpers = false;
  const toggleBtn = container.querySelector('#toggle-helpers-btn');
  toggleBtn.addEventListener('click', () => {
    showHelpers = !showHelpers;
    toggleBtn.textContent = showHelpers ? t('pay_hide_helpers_btn') : t('pay_show_helpers_btn');
    container.querySelector('.pay-table')?.classList.toggle('hide-helpers', !showHelpers);
  });

  const [dash, sharedSupplies] = await Promise.all([
    getDashboardData(p.year, p.month, { signal: detail?.signal }).catch(() => ({ apartments: [] })),
    api('/api/shared-supplies').catch(() => []),
  ]);
  if (detail?.signal?.aborted) return;
  const aptList = dash.apartments || [];
  const aptMap = new Map(aptList.map((a) => [Number(a.apartment_id), a]));
  const supplyList = Array.isArray(sharedSupplies) ? sharedSupplies : [];
  const supplyMap = new Map(supplyList.map((s) => [Number(s.id), s]));

  const bSelect = container.querySelector('#pay-building');
  const aSelect = container.querySelector('#pay-apartment');
  const reservedSelect = container.querySelector('#pay-reserved-supply');
  const pinsDetails = container.querySelector('#pay-pins-details');
  const pinsLive = container.querySelector('#pay-pins-live');
  const pinsList = container.querySelector('#pay-pins-list');
  const utilAmtInput = container.querySelector('#pay-util-amt');

  const buildings = new Map();
  aptList.forEach((a) => buildings.set(String(a.building_id), a.building_name));
  buildings.forEach((name, id) => bSelect.add(new Option(name, id)));

  const state = {
    utilChargeMap: new Map(),
    payments: [],
    receipts: [],
    supplyList,
    supplyMap,
    unsettledExpenses: [],
    billMap: new Map(),
  };

  function getCandidateBillsForApt(apartmentId, extraBillId = null) {
    const aptInfo = aptMap.get(Number(apartmentId));
    const bId = aptInfo ? Number(aptInfo.building_id) : Number(bSelect.value);
    const items = [];
    const seen = new Set();

    for (const exp of state.unsettledExpenses) {
      if (Number(exp.building_id) !== bId) continue;
      const aptRow = (exp.apartments || []).find((a) => Number(a.apartment_id) === Number(apartmentId));
      const rem = aptRow ? Number(aptRow.remaining || 0) : 0;
      if (aptRow && rem > 0.005) {
        seen.add(Number(exp.bill_id));
        items.push({
          bill_id: Number(exp.bill_id),
          label: `${exp.title} (${exp.period}) — ${t('pay_pin_rem')}: ${money(rem)}`,
          remaining: rem,
        });
      }
    }
    for (const [bid, bill] of state.billMap.entries()) {
      if (seen.has(bid)) continue;
      if (Number(bill.building_id) !== bId && bid !== Number(extraBillId)) continue;
      seen.add(bid);
      const per = bill.billing_year && bill.billing_month
        ? `${bill.billing_year}-${String(bill.billing_month).padStart(2, '0')}`
        : (bill.bill_date || '').slice(0, 7);
      const title = (bill.description || '').trim() || supplyMap.get(Number(bill.shared_supply_id))?.name || `#${bid}`;
      items.push({ bill_id: bid, label: `${title} (${per})`, remaining: 0 });
    }
    return items;
  }

  function syncReservedSupplySelect(preselectSupplyId = '') {
    const bId = Number(bSelect.value);
    reservedSelect.replaceChildren();
    reservedSelect.add(new Option(t('pay_reserved_none'), ''));
    supplyList
      .filter((s) => Number(s.building_id) === bId && s.is_active !== false)
      .forEach((s) => reservedSelect.add(new Option(s.name, String(s.id))));
    if (preselectSupplyId) reservedSelect.value = String(preselectSupplyId);
  }

  function updatePinsLiveSummary() {
    const utilPaid = Number(utilAmtInput.value || 0);
    let lockedSum = 0;
    pinsList.querySelectorAll('.pay-pin-row').forEach((row) => {
      const amt = Number(row.querySelector('.pin-amt-inp')?.value || 0);
      if (amt > 0) lockedSum += amt;
    });
    const freeFifo = utilPaid - lockedSum;
    const isOver = lockedSum > utilPaid + 0.005;
    pinsLive.classList.toggle('over-limit', isOver);
    pinsLive.textContent = isOver
      ? `${t('pay_pins_locked_lbl')}: ${money(lockedSum)} | ${t('pay_pins_fifo_lbl')}: ${money(freeFifo)} — ${t('pay_pins_exceed_short')}`
      : `${t('pay_pins_locked_lbl')}: ${money(lockedSum)} | ${t('pay_pins_fifo_lbl')}: ${money(Math.max(0, freeFifo))}`;
  }

  function addPinRow(pin = null) {
    const aptId = Number(aSelect.value);
    const candidates = getCandidateBillsForApt(aptId, pin?.bill_id || null);
    const row = document.createElement('div');
    row.className = 'pay-pin-row';
    const sel = document.createElement('select');
    sel.className = 'pin-bill-sel';
    sel.add(new Option(t('pay_pin_select_bill'), ''));
    candidates.forEach((c) => sel.add(new Option(c.label, String(c.bill_id))));
    if (pin?.bill_id) sel.value = String(pin.bill_id);

    const amtInp = document.createElement('input');
    amtInp.type = 'number';
    amtInp.step = '0.01';
    amtInp.min = '0.01';
    amtInp.className = 'pin-amt-inp';
    amtInp.placeholder = t('pay_pin_amt_ph');
    if (pin?.amount) amtInp.value = Number(pin.amount).toFixed(2);

    const notesInp = document.createElement('input');
    notesInp.type = 'text';
    notesInp.className = 'pin-notes-inp';
    notesInp.placeholder = t('pay_pin_notes_ph');
    if (pin?.notes) notesInp.value = pin.notes;

    const delBtn = document.createElement('button');
    delBtn.type = 'button';
    delBtn.className = 'btn btn-secondary pin-del-btn';
    delBtn.textContent = '×';
    delBtn.title = t('ss_delete');
    delBtn.addEventListener('click', () => { row.remove(); updatePinsLiveSummary(); });

    sel.addEventListener('change', () => {
      if (!amtInp.value && sel.value) {
        const hit = candidates.find((c) => String(c.bill_id) === sel.value);
        if (hit && hit.remaining > 0) amtInp.value = hit.remaining.toFixed(2);
      }
      updatePinsLiveSummary();
    });
    amtInp.addEventListener('input', updatePinsLiveSummary);

    row.append(sel, amtInp, notesInp, delBtn);
    pinsList.append(row);
    updatePinsLiveSummary();
  }

  function clearPinsRows() {
    pinsList.replaceChildren();
    pinsDetails.open = false;
    updatePinsLiveSummary();
  }

  function syncAptSelect(preselectAptId = null) {
    aSelect.replaceChildren();
    aptList.filter((a) => String(a.building_id) === bSelect.value).forEach((a) => {
      aSelect.add(new Option(`${a.apartment_name} (${a.tenant_name})`, String(a.apartment_id)));
    });
    if (preselectAptId) aSelect.value = String(preselectAptId);
    syncReservedSupplySelect();
  }
  bSelect.addEventListener('change', () => { syncAptSelect(); clearPinsRows(); });
  aSelect.addEventListener('change', () => clearPinsRows());
  utilAmtInput.addEventListener('input', updatePinsLiveSummary);
  container.querySelector('#add-pin-row-btn').addEventListener('click', () => addPinRow());

  const savedApt = sessionStorage.getItem('selectedApartmentId');
  if (savedApt && aptMap.has(Number(savedApt))) {
    bSelect.value = String(aptMap.get(Number(savedApt)).building_id);
    syncAptSelect(savedApt);
    sessionStorage.removeItem('selectedApartmentId');
  } else {
    syncAptSelect();
  }

  container.querySelector('#calc-util-init-btn').addEventListener('click', () => {
    const uInfo = state.utilChargeMap.get(Number(aSelect.value));
    if (!uInfo) { alert(t('pay_no_util_calc')); return; }
    container.querySelector('#pay-util-init').value = (Number(uInfo.previous_balance || 0) + Number(uInfo.monthly_charge || 0)).toFixed(2);
  });

  let editingPaymentId = null;
  const form = container.querySelector('#pay-form');
  const submitBtn = container.querySelector('#pay-submit-btn');
  const cancelBtn = container.querySelector('#pay-cancel-btn');

  function loadPaymentIntoForm(pay) {
    if (!pay) return;
    const isLocked = (pay.bill_allocations || []).some((a) => a.is_locked);
    if (isLocked) { alert(t('pay_locked_tip')); return; }
    editingPaymentId = pay.id;
    const info = aptMap.get(Number(pay.apartment_id));
    if (info) { bSelect.value = String(info.building_id); syncAptSelect(pay.apartment_id); }
    form.elements.rent_payment_date.value = pay.rent_payment_date || '';
    form.elements.rent_amount_paid.value = Number(pay.rent_amount_paid || 0) || '';
    form.elements.utilities_initial_amount.value = (pay.utilities_initial_amount !== null && pay.utilities_initial_amount !== undefined) ? Number(pay.utilities_initial_amount) : '';
    form.elements.utilities_payment_date.value = pay.utilities_payment_date || '';
    form.elements.utilities_amount_paid.value = Number(pay.utilities_amount_paid || 0) || '';
    syncReservedSupplySelect(pay.reserved_supply_id || '');
    form.elements.notes.value = pay.notes || '';

    clearPinsRows();
    const existingPins = (pay.bill_allocations || []).filter((a) => a.allocation_type === 'pin');
    if (existingPins.length) {
      pinsDetails.open = true;
      existingPins.forEach((pin) => addPinRow(pin));
    }
    updatePinsLiveSummary();

    submitBtn.textContent = t('ss_save_changes');
    cancelBtn.hidden = false;
    container.querySelectorAll('#pay-table-wrap tr').forEach((r) => r.classList.toggle('row-highlight', r.dataset.payId === String(pay.id)));
    form.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  function resetPayForm() {
    editingPaymentId = null;
    form.reset();
    syncAptSelect();
    clearPinsRows();
    submitBtn.textContent = t('pay_submit_create');
    cancelBtn.hidden = true;
    container.querySelectorAll('#pay-table-wrap tr').forEach((r) => r.classList.remove('row-highlight'));
  }
  cancelBtn.addEventListener('click', resetPayForm);

  function renderAllocBadges(pay) {
    const chips = [];
    if (pay.reserved_supply_id) {
      const supName = supplyMap.get(Number(pay.reserved_supply_id))?.name || `#${pay.reserved_supply_id}`;
      chips.push(`<span class="pay-badge pay-badge-advance" title="${escapeHTML(t('pay_fld_reserved_supply'))}">${escapeHTML(t('ss_alloc_advance'))}: ${escapeHTML(supName)}</span>`);
    }
    for (const alloc of (pay.bill_allocations || [])) {
      const bill = state.billMap.get(Number(alloc.bill_id));
      const billTitle = bill
        ? ((bill.description || '').trim() || supplyMap.get(Number(bill.shared_supply_id))?.name || `#${alloc.bill_id}`)
        : `#${alloc.bill_id}`;
      const cls = alloc.allocation_type === 'pin'
        ? 'pay-badge-pin'
        : (alloc.allocation_type === 'advance' ? 'pay-badge-advance' : 'pay-badge-fifo');
      const lbl = alloc.allocation_type === 'pin'
        ? t('ss_alloc_pin')
        : (alloc.allocation_type === 'advance' ? t('ss_alloc_advance') : t('ss_alloc_fifo'));
      const lockIcon = alloc.is_locked ? ' 🔒' : '';
      chips.push(`<span class="pay-badge ${cls}" title="${escapeHTML(billTitle)}">${escapeHTML(lbl)} ${money(alloc.amount)}${lockIcon}</span>`);
    }
    return chips.length ? `<div class="pay-alloc-badges">${chips.join('')}</div>` : '—';
  }

  async function loadPayments() {
    const cur = period();
    const bIds = Array.from(buildings.keys());
    const [payments, paySources, unsettled, sheetsArr, billsArr] = await Promise.all([
      api(`/api/payments?year=${cur.year}&month=${cur.month}`),
      api(`/api/banking/payment-sources?year=${cur.year}&month=${cur.month}`).catch(() => ({})),
      api('/api/expenses/unsettled?include_settled=false').catch(() => ({ expenses: [] })),
      Promise.all(bIds.map((bid) => api(`/api/utilities/sheet?building_id=${bid}&year=${cur.year}&month=${cur.month}`).catch(() => ({ apartments: [] })))),
      Promise.all(bIds.map((bid) => api(`/api/shared-supply-bills?building_id=${bid}`).catch(() => []))),
    ]);

    state.unsettledExpenses = unsettled.expenses || [];
    state.billMap = new Map();
    billsArr.flat().forEach((b) => { if (b && b.id) state.billMap.set(Number(b.id), b); });

    state.utilChargeMap = new Map();
    sheetsArr.forEach((sh) => (sh.apartments || []).forEach((u) => state.utilChargeMap.set(Number(u.apartment_id), u)));

    const aptOrderMap = new Map(aptList.map((a, idx) => [Number(a.apartment_id), idx]));
    state.payments = (payments || []).slice().sort((a, b) => {
      const infoA = aptMap.get(Number(a.apartment_id)) || {};
      const infoB = aptMap.get(Number(b.apartment_id)) || {};
      const bCmp = String(infoA.building_name || '').localeCompare(String(infoB.building_name || ''), 'el');
      if (bCmp !== 0) return bCmp;
      const ordA = aptOrderMap.has(Number(a.apartment_id)) ? aptOrderMap.get(Number(a.apartment_id)) : 9999;
      const ordB = aptOrderMap.has(Number(b.apartment_id)) ? aptOrderMap.get(Number(b.apartment_id)) : 9999;
      if (ordA !== ordB) return ordA - ordB;
      return Number(a.id) - Number(b.id);
    });

    const leaseDateStr = `01/${String(cur.month).padStart(2, '0')}/${cur.year}`;
    const wrap = container.querySelector('#pay-table-wrap');
    wrap.innerHTML = `
      <table class="responsive-table data-table pay-table ${showHelpers ? '' : 'hide-helpers'}">
        <thead>
          <tr class="grp-row">
            <th colspan="4">${escapeHTML(t('pay_grp_property'))}</th>
            <th colspan="2">${escapeHTML(t('pay_grp_rent'))}</th>
            <th colspan="4">${escapeHTML(t('pay_grp_utilities'))}</th>
            <th colspan="2">${escapeHTML(t('pay_grp_receipt'))}</th>
            <th colspan="2" class="helper-col">${escapeHTML(t('pay_grp_helpers'))}</th>
            <th rowspan="2" class="center">${escapeHTML(t('ss_actions'))}</th>
          </tr>
          <tr class="sub-row">
            <th>${escapeHTML(t('pay_col_year'))}</th><th>${escapeHTML(t('pay_col_month'))}</th>
            <th>${escapeHTML(t('pay_col_street'))}</th><th>${escapeHTML(t('ss_mini_apt'))}</th>
            <th class="center">${escapeHTML(t('pay_col_date'))}</th><th class="num">${escapeHTML(t('pay_col_amount'))}</th>
            <th class="num">${escapeHTML(t('pay_col_initial'))}</th><th class="center">${escapeHTML(t('pay_col_date'))}</th>
            <th class="num">${escapeHTML(t('pay_col_paid'))}</th><th>${escapeHTML(t('pay_col_allocs'))}</th>
            <th class="center">${escapeHTML(t('pay_col_printed'))}</th><th>${escapeHTML(t('pay_fld_notes'))}</th>
            <th class="num helper-col">${escapeHTML(t('pay_col_apt_rent'))}</th><th class="center helper-col">${escapeHTML(t('pay_col_lease_date'))}</th>
          </tr>
        </thead>
        <tbody>
          ${state.payments.map((pay) => {
            const info = aptMap.get(Number(pay.apartment_id)) || {};
            const hasSnap = pay.utilities_initial_amount !== null && pay.utilities_initial_amount !== undefined;
            const printed = Boolean(pay.receipt_printed);
            const isLocked = (pay.bill_allocations || []).some((a) => a.is_locked);
            const lockBadge = isLocked ? ` <span class="pay-badge pay-badge-lock" title="${escapeHTML(t('pay_locked_tip'))}">🔒</span>` : '';
            const recCellHtml = printed
              ? `<button type="button" class="rec-link goto-rec-btn" data-pay-id="${pay.id}" data-apt="${pay.apartment_id}" data-rdate="${pay.rent_payment_date || ''}" data-udate="${pay.utilities_payment_date || ''}" title="${escapeHTML(t('pay_goto_rec_tip'))}">${escapeHTML(t('common_yes'))} ↗</button>${lockBadge}`
              : `${escapeHTML(t('common_no'))}${lockBadge}`;
            const src = paySources[Number(pay.id)] || pay.source || 'manual';
            const cleanNotes = escapeHTML((pay.notes || '').replace(/\[OB-TX#\d+\]\s*/g, ''));
            const lockAttr = isLocked ? `disabled title="${escapeHTML(t('pay_locked_tip'))}"` : '';
            return `
              <tr data-pay-id="${pay.id}">
                <td>${pay.billing_year}</td><td>${pay.billing_month}</td>
                <td>${escapeHTML(info.building_name || '—')}</td>
                <td>${escapeHTML(info.apartment_name || `#${pay.apartment_id}`)}</td>
                <td class="center">${formatDate(pay.rent_payment_date)}</td>
                <td class="num">${sourceBadgeHtml(src, pay.rent_amount_paid)}</td>
                <td class="num">${hasSnap ? money(pay.utilities_initial_amount) : ''}</td>
                <td class="center">${formatDate(pay.utilities_payment_date)}</td>
                <td class="num">${sourceBadgeHtml(src, pay.utilities_amount_paid)}</td>
                <td>${renderAllocBadges(pay)}</td>
                <td class="center ${printed ? 'badge-yes' : 'badge-no'}">${recCellHtml}</td>
                <td>${cleanNotes}</td>
                <td class="num helper-col">${money(info.monthly_rent)}</td>
                <td class="center helper-col">${leaseDateStr}</td>
                <td class="center">
                  <button type="button" class="btn btn-secondary edit-pay-btn" data-id="${pay.id}" ${lockAttr}>${escapeHTML(t('ss_edit'))}</button>
                  <button type="button" class="btn create-rec-btn" data-id="${pay.id}" ${printed ? 'disabled' : ''}>${escapeHTML(t('pay_create_rec_btn'))}</button>
                  <button type="button" class="btn btn-secondary pdf-rec-btn" data-apt="${pay.apartment_id}">${escapeHTML(t('pay_pdf_rec_btn'))}</button>
                  <button type="button" class="btn btn-secondary pdf-not-btn" data-apt="${pay.apartment_id}">${escapeHTML(t('pay_pdf_not_btn'))}</button>
                  <button type="button" class="btn btn-danger del-pay-btn" data-id="${pay.id}" ${lockAttr}>${escapeHTML(t('ss_delete'))}</button>
                </td>
              </tr>`;
          }).join('')}
        </tbody>
      </table>
      <div class="pay-source-legend">
        <span><strong>${escapeHTML(t('pay_legend_title'))}</strong></span>
        <span>🖐️ ${escapeHTML(t('pay_src_manual_short'))}</span>
        <span>🏛️ ${escapeHTML(t('pay_src_open_banking_short'))}</span>
        <span>📊 ${escapeHTML(t('pay_src_excel_short'))}</span>
      </div>`;

    let tipTimer = null;
    const hideAllTips = () => {
      wrap.querySelectorAll('.pay-src-btn.show-tip').forEach((el) => el.classList.remove('show-tip'));
      if (tipTimer) { clearTimeout(tipTimer); tipTimer = null; }
    };
    wrap.querySelectorAll('.pay-src-btn').forEach((btn) => btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const wasOpen = btn.classList.contains('show-tip');
      hideAllTips();
      if (!wasOpen) { btn.classList.add('show-tip'); tipTimer = setTimeout(hideAllTips, 2800); }
    }));
    document.addEventListener('click', hideAllTips, { once: true });

    wrap.querySelectorAll('.edit-pay-btn').forEach((b) => b.addEventListener('click', () => loadPaymentIntoForm(state.payments.find((x) => String(x.id) === b.dataset.id))));
    wrap.querySelectorAll('.create-rec-btn').forEach((b) => b.addEventListener('click', () => receiptsTab.openCreateReceiptDialog(state.payments.find((x) => String(x.id) === b.dataset.id))));
    wrap.querySelectorAll('.goto-rec-btn').forEach((b) => b.addEventListener('click', () => {
      const rec = state.receipts.find((r) => String(r.tenant_payment_id) === b.dataset.payId)
        || state.receipts.find((r) => String(r.apartment_id) === b.dataset.apt && (r.issue_date === b.dataset.rdate || r.issue_date === b.dataset.udate));
      if (!rec) { alert(t('pay_rec_not_found')); return; }
      switchTab('rec');
      receiptsTab.focusReceiptRow(rec.id, true);
    }));
    wrap.querySelectorAll('.pdf-rec-btn').forEach((b) => b.addEventListener('click', () => window.open(`/api/pdf/receipt/${b.dataset.apt}?year=${period().year}&month=${period().month}`, '_blank', 'noopener')));
    wrap.querySelectorAll('.pdf-not-btn').forEach((b) => b.addEventListener('click', () => window.open(`/api/pdf/notice/${b.dataset.apt}?year=${period().year}&month=${period().month}`, '_blank', 'noopener')));
    wrap.querySelectorAll('.del-pay-btn').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm(t('pay_confirm_delete'))) return;
      try {
        await api(`/api/payments/${b.dataset.id}`, { method: 'DELETE' });
        await Promise.all([loadPayments(), receiptsTab.loadReceipts()]);
        window.refreshHeaderKpis?.(true);
      } catch (err) { alert(err.message); }
    }));
    updatePinsLiveSummary();
  }

  const ctx = {
    api, money, formatDate, period, aptList, aptMap, state,
    switchTab, loadPayments, loadPaymentIntoForm, getCandidateBillsForApt,
  };

  receiptsTab = initReceiptsTab(container, ctx);
  bankingTab = initBankingTab(container, ctx);

  container.querySelector('#init-month-btn').addEventListener('click', async () => {
    const cur = period();
    const existingAptIds = new Set(state.payments.map((item) => Number(item.apartment_id)));
    const activeApts = aptList.filter((a) => a.status === 'Α' && !existingAptIds.has(Number(a.apartment_id)));
    if (!activeApts.length) { alert(t('pay_all_apts_exist')); return; }
    for (const apt of activeApts) {
      const uInfo = state.utilChargeMap.get(Number(apt.apartment_id));
      const snapVal = (apt.includes_utilities !== false && uInfo) ? Number((Number(uInfo.previous_balance || 0) + Number(uInfo.monthly_charge || 0)).toFixed(2)) : null;
      await api('/api/payments', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ apartment_id: Number(apt.apartment_id), billing_year: cur.year, billing_month: cur.month, rent_amount_paid: 0, utilities_initial_amount: snapVal, utilities_amount_paid: 0 }),
      });
    }
    await loadPayments();
    window.refreshHeaderKpis?.(true);
  });

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const cur = period();
    const fd = new FormData(form);
    const initRaw = fd.get('utilities_initial_amount');
    const utilPaid = fd.get('utilities_amount_paid') ? Number(fd.get('utilities_amount_paid')) : 0;
    const reservedRaw = fd.get('reserved_supply_id');

    const pins = [];
    let pinsSum = 0;
    pinsList.querySelectorAll('.pay-pin-row').forEach((row) => {
      const bid = Number(row.querySelector('.pin-bill-sel')?.value || 0);
      const amt = Number(row.querySelector('.pin-amt-inp')?.value || 0);
      const notes = (row.querySelector('.pin-notes-inp')?.value || '').trim() || null;
      if (bid > 0 && amt > 0) {
        pins.push({ bill_id: bid, amount: amt, notes });
        pinsSum += amt;
      }
    });
    if (pinsSum > utilPaid + 0.005) {
      alert(t('pay_pins_exceed_err'));
      return;
    }

    try {
      await api(editingPaymentId ? `/api/payments/${editingPaymentId}` : '/api/payments', {
        method: editingPaymentId ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          apartment_id: Number(fd.get('apartment_id')),
          billing_year: cur.year,
          billing_month: cur.month,
          rent_payment_date: fd.get('rent_payment_date') || null,
          rent_amount_paid: fd.get('rent_amount_paid') ? Number(fd.get('rent_amount_paid')) : 0,
          utilities_initial_amount: (initRaw !== null && String(initRaw).trim() !== '') ? Number(initRaw) : null,
          utilities_payment_date: fd.get('utilities_payment_date') || null,
          utilities_amount_paid: utilPaid,
          reserved_supply_id: reservedRaw ? Number(reservedRaw) : null,
          pins,
          notes: fd.get('notes') || null,
        }),
      });
      resetPayForm();
      await loadPayments();
      window.refreshHeaderKpis?.(true);
    } catch (err) {
      alert(err.message);
    }
  });

  await Promise.all([loadPayments(), receiptsTab.loadReceipts()]);
}

export default initPayments;
document.addEventListener('periodChanged', (e) => {
  if (!location.hash.startsWith('#/pliromes')) return;
  const c = document.querySelector('#mainContent, main');
  if (c) initPayments(c, e.detail || {}).catch(() => {});
});
