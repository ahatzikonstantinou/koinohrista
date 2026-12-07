/* Ενιαίο UI «Δαπάνες & Παροχές» (4 Tabs: Δαπάνες Περιόδου, Ανεξόφλητες, Προγραμματισμός, Ρυθμίσεις & Δεξαμενή) — Vanilla JS ES6 */
import { t } from '../i18n.js?v=2';
import { appState } from '../state.js';
import { escapeHTML } from '../utils.js';
import { renderDailyTab } from './shared_supplies/bills_tab.js';
import { renderUnsettledTab } from './shared_supplies/unsettled_tab.js';
import { renderPlanningTab } from './shared_supplies/planning_tab.js';
import { renderOilTankSubTab } from './shared_supplies/oil_tank_tab.js';
import { renderSetupTab } from './shared_supplies/setup_tab.js';

const fmt = new Intl.NumberFormat('el-GR', { style: 'currency', currency: 'EUR' });
const money = (v, blank = false) =>
  v == null || v === '' || (blank && Math.abs(Number(v)) < 0.005) ? '—' : fmt.format(Number(v));
const fmtDate = (iso) => (!iso ? '—' : String(iso).split('-').reverse().join('/'));

async function api(url, options) {
  const r = await fetch(url, options);
  if (!r.ok) {
    let msg = await r.text();
    try {
      const j = JSON.parse(msg);
      if (j.detail) msg = j.detail;
    } catch (_) {}
    throw new Error(msg || `HTTP ${r.status}`);
  }
  return r.status === 204 ? null : r.json();
}

function addStyles() {
  if (document.querySelector('#shared-supply-styles')) return;
  const s = document.createElement('style');
  s.id = 'shared-supply-styles';
  s.textContent = `
    .ss-form .form-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(170px, 1fr)); gap:10px 14px; align-items:end; margin-bottom:12px; }
    .ss-form label { display:flex; flex-direction:column; gap:4px; font-size:0.84rem; }
    .ss-form input, .ss-form select, .ss-form textarea { width:100%; box-sizing:border-box; }
    .num { text-align:right; font-variant-numeric:tabular-nums; }
    .center { text-align:center; }
    tr.row-highlight td { outline:2px solid #2563eb; background:#eff6ff !important; }
    .member-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(220px, 1fr)); gap:8px; margin:10px 0; }
    .member-item { display:flex; align-items:center; gap:8px; border:1px solid #cbd5e1; padding:6px 10px; border-radius:6px; background:#f8fafc; }
    .member-item input[type="checkbox"] { width:auto; margin:0; }
    .ss-period-controls { display:flex; flex-wrap:wrap; align-items:center; gap:6px; margin-left:auto; font-size:0.84rem; }
    .ss-period-controls select, .ss-period-controls input { padding:4px 7px; font-size:0.84rem; width:auto; }
    .ss-range-inputs { display:inline-flex; flex-wrap:wrap; align-items:center; gap:5px; }
    .ss-table-toolbar { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; margin-bottom:8px; gap:8px; }
    .ss-closed-box { display:flex; flex-wrap:wrap; align-items:flex-end; gap:12px 18px; margin:8px 0 12px; padding:10px 12px; border:1px solid #cbd5e1; border-radius:8px; background:#f8fafc; }
    .ss-closed-box[hidden], .ss-closed-pcts[hidden], #sup-meter-wrap[hidden] { display:none; }
    .ss-closed-pcts { display:flex; flex-wrap:wrap; gap:12px; align-items:flex-end; }
    .ss-closed-pcts label { min-width:170px; }
    .ss-tab-badge { display:inline-flex; align-items:center; justify-content:center; min-width:20px; height:20px; padding:0 6px; margin-left:6px; border-radius:999px; background:#dc2626; color:#fff; font-size:0.74rem; font-weight:700; line-height:1; }
    .ss-source-toggle { display:inline-flex; gap:6px; margin-bottom:10px; flex-wrap:wrap; }
    .ss-mode-cards { display:grid; grid-template-columns:repeat(auto-fit, minmax(210px, 1fr)); gap:10px; margin-bottom:12px; }
    .ss-mode-card { border:2px solid #cbd5e1; border-radius:10px; padding:10px 12px; background:#fff; cursor:pointer; transition:border-color 0.15s, background 0.15s; text-align:left; }
    .ss-mode-card:hover { border-color:#94a3b8; }
    .ss-mode-card.active { border-color:#2563eb; background:#eff6ff; }
    .ss-mode-card-title { font-weight:700; font-size:0.9rem; color:#0f172a; margin-bottom:2px; }
    .ss-mode-card-desc { font-size:0.78rem; color:#475569; }
    .ss-mode-panel { border:1px solid #e2e8f0; border-radius:8px; padding:10px 12px; background:#f8fafc; margin-bottom:12px; }
    .ss-checks-row { display:flex; flex-wrap:wrap; gap:14px 20px; align-items:center; margin:8px 0 12px; }
    .ss-check-inline { display:inline-flex !important; flex-direction:row !important; align-items:center; gap:6px; cursor:pointer; font-size:0.86rem; }
    .ss-check-inline input[type="checkbox"] { width:auto; margin:0; }
    .ss-badge { display:inline-block; padding:2px 7px; border-radius:999px; font-size:0.74rem; font-weight:600; white-space:nowrap; }
    .ss-badge-owner { background:#fef3c7; color:#92400e; }
    .ss-badge-track { background:#dbeafe; color:#1e40af; }
    .ss-badge-apts { background:#ede9fe; color:#5b21b6; }
    .ss-badge-adhoc { background:#f1f5f9; color:#334155; }
    .ss-badge-settled { background:#dcfce7; color:#166534; }
    .ss-badge-partial { background:#fef9c3; color:#854d0e; }
    .ss-badge-unpaid { background:#fee2e2; color:#991b1b; }
    .ss-badge-pin { background:#e0e7ff; color:#3730a3; }
    .ss-badge-fifo { background:#f1f5f9; color:#334155; }
    .ss-badge-advance { background:#ccfbf1; color:#115e59; }
    .ss-badge-high { background:#fee2e2; color:#991b1b; }
    .ss-badge-normal { background:#e0f2fe; color:#075985; }
    .ss-badge-low { background:#f1f5f9; color:#475569; }
    .ss-collapsible { border:1px solid #cbd5e1; border-radius:10px; background:#fff; margin-top:14px; overflow:hidden; }
    .ss-collapsible summary { padding:12px 14px; font-weight:700; cursor:pointer; background:#f8fafc; display:flex; align-items:center; gap:8px; list-style:none; }
    .ss-collapsible summary::-webkit-details-marker { display:none; }
    .ss-collapsible-body { padding:12px 14px; }
    .ss-pay-chips { display:flex; flex-wrap:wrap; gap:6px; margin-top:4px; }
    .ss-pay-chip { display:inline-flex; align-items:center; gap:4px; padding:2px 7px; border-radius:6px; background:#f8fafc; border:1px solid #cbd5e1; font-size:0.76rem; }
    .ss-win-row { display:grid; grid-template-columns:1.4fr 80px 80px 100px auto auto; gap:6px; align-items:center; margin-bottom:6px; }
    .ss-reminder-card { border:1px solid #bfdbfe; background:#eff6ff; border-radius:8px; padding:10px 12px; display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; margin-bottom:8px; }
    @media (max-width: 767px) {
      .ss-win-row { grid-template-columns:1fr 1fr; }
      .ss-period-controls { margin-left:0; width:100%; }
    }
  `;
  document.head.append(s);
}

const MODE_LABELS = {
  closed_30_70: () => t('ss_mode_closed_30_70'),
  fixed_pct: () => t('ss_mode_fixed_pct'),
  meter_readings: () => t('ss_mode_meter_readings'),
};

function modeLabel(mode) {
  return MODE_LABELS[mode] ? MODE_LABELS[mode]() : escapeHTML(mode || '');
}

function fmtPct(v) {
  const n = Number(v ?? 0);
  if (!Number.isFinite(n)) return '0';
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2)));
}

function profileModeBadge(mode, closedOwnerPct) {
  if (mode === 'meter_readings') return t('ss_mode_meter_readings');
  if (mode === 'closed_30_70') {
    const own = Math.min(100, Math.max(0, Number(closedOwnerPct ?? 30)));
    const ten = Math.max(0, Number((100 - own).toFixed(2)));
    return `${t('ss_mode_shares_short')} (${t('ss_closed_short')} ${fmtPct(own)}%/${fmtPct(ten)}%)`;
  }
  if (mode === 'fixed_pct') return t('ss_mode_fixed_pct');
  return modeLabel(mode);
}

let activePeriodListener = null;
let activeTipOutsideListener = null;
let activeTipTimer = null;

function clearAllTooltips() {
  if (activeTipTimer) {
    clearTimeout(activeTipTimer);
    activeTipTimer = null;
  }
  document.querySelectorAll('.ui-tip-btn.show-tip').forEach((el) => el.classList.remove('show-tip'));
}

function toggleTooltip(btn) {
  const alreadyOpen = btn.classList.contains('show-tip');
  clearAllTooltips();
  if (!alreadyOpen) {
    btn.classList.add('show-tip');
    activeTipTimer = setTimeout(() => {
      btn.classList.remove('show-tip');
      activeTipTimer = null;
    }, 3500);
  }
}

function parseNavParams() {
  const out = {};
  const qIdx = location.hash.indexOf('?');
  if (qIdx >= 0) {
    const qs = new URLSearchParams(location.hash.slice(qIdx + 1));
    for (const [k, v] of qs.entries()) out[k] = v;
  }
  try {
    const raw = sessionStorage.getItem('koinohrista.paroxesNav');
    if (raw) {
      sessionStorage.removeItem('koinohrista.paroxesNav');
      Object.assign(out, JSON.parse(raw));
    }
  } catch (_) {}
  return out;
}

export async function initSharedSupplies(container = document.querySelector('#mainContent, main')) {
  if (!container) return;
  addStyles();

  if (activePeriodListener) {
    window.removeEventListener('periodChanged', activePeriodListener);
    activePeriodListener = null;
  }
  if (activeTipOutsideListener) {
    document.removeEventListener('click', activeTipOutsideListener);
    activeTipOutsideListener = null;
  }
  clearAllTooltips();

  const navParams = parseNavParams();
  const validTabs = new Set(['daily', 'unsettled', 'planning', 'setup']);

  const state = {
    buildings: [],
    apartments: [],
    meterTypes: [],
    profiles: [],
    supplies: [],

    selectedBuildingId: navParams.building_id ? Number(navParams.building_id) : null,
    selectedSupplyIds: new Set(),
    ownerOnlyFilter: false,
    activeTab: validTabs.has(navParams.tab) ? navParams.tab : 'daily',
    setupSubTab: navParams.subtab === 'oil_tank' ? 'oil_tank' : 'setup',
    periodFilterMode: 'current',
    rangeFromMonth: 1,
    rangeFromYear: appState.year,
    rangeToMonth: appState.month,
    rangeToYear: appState.year,

    unsettledCount: 0,
    unsettledIncludeSettled: false,

    editingBillId: null,
    editingProfileId: null,
    editingSupplyId: null,
    editingRuleId: null,
    editingTaskId: null,

    highlightBillId: navParams.bill_id ? Number(navParams.bill_id) : null,
    prefillExpense: navParams.prefill || null,
  };

  if (navParams.year && navParams.month) {
    appState.setPeriod(Number(navParams.year), Number(navParams.month));
  }

  const getDefaultDate = () =>
    `${appState.year}-${String(appState.month).padStart(2, '0')}-01`;

  async function refreshUnsettledBadge() {
    if (!state.selectedBuildingId) {
      state.unsettledCount = 0;
      return;
    }
    try {
      const data = await api(`/api/expenses/unsettled?building_id=${state.selectedBuildingId}`);
      state.unsettledCount = (data.unsettled_count || 0) + (data.departed_debts_count || 0);
    } catch (_) {
      state.unsettledCount = 0;
    }
    const badge = container.querySelector('#ss-unsettled-badge');
    if (badge) {
      badge.textContent = String(state.unsettledCount);
      badge.hidden = state.unsettledCount <= 0;
    }
  }

  async function loadAll() {
    [state.buildings, state.apartments, state.meterTypes, state.profiles, state.supplies] =
      await Promise.all([
        api('/api/buildings'),
        api('/api/apartments'),
        api('/api/meter-types'),
        api('/api/allocation-profiles'),
        api('/api/shared-supplies'),
      ]);
    if (!state.selectedBuildingId || !state.buildings.some((b) => b.id === state.selectedBuildingId)) {
      state.selectedBuildingId = state.buildings[0]?.id || null;
    }
    const bSupplyIdSet = new Set(
      state.supplies.filter((x) => x.building_id === state.selectedBuildingId).map((x) => x.id)
    );
    state.selectedSupplyIds = new Set(
      [...state.selectedSupplyIds].filter((id) => bSupplyIdSet.has(id))
    );
    await refreshUnsettledBadge();
  }

  function getSingleSelectedSupply() {
    if (state.selectedSupplyIds.size !== 1) return null;
    const onlyId = [...state.selectedSupplyIds][0];
    return state.supplies.find((x) => x.id === onlyId) || null;
  }

  function getSupplyMembers(sup) {
    if (!sup) return [];
    if (sup.members && sup.members.length) return sup.members;
    if (sup.allocation_profile_id) {
      const prof = state.profiles.find((p) => p.id === sup.allocation_profile_id);
      if (prof && prof.members && prof.members.length) {
        return prof.members.map((m) => ({
          apartment_id: m.apartment_id,
          apartment_name: m.apartment_name,
          fixed_percentage: m.share_value,
          sort_order: m.sort_order,
        }));
      }
    }
    return [];
  }

  function navigateToPeriod(year, month, billId = null) {
    state.activeTab = 'daily';
    state.periodFilterMode = 'current';
    state.selectedSupplyIds.clear();
    state.ownerOnlyFilter = false;
    state.highlightBillId = billId ? Number(billId) : null;
    if (Number(year) !== appState.year || Number(month) !== appState.month) {
      appState.setPeriod(Number(year), Number(month));
    }
    renderShell();
  }

  function openPrefilledExpense(tpl) {
    state.prefillExpense = tpl;
    state.editingBillId = null;
    state.activeTab = 'daily';
    state.periodFilterMode = 'current';
    state.ownerOnlyFilter = false;
    if (tpl?.building_id && state.buildings.some((b) => b.id === Number(tpl.building_id))) {
      state.selectedBuildingId = Number(tpl.building_id);
    }
    if (tpl?.billing_year && tpl?.billing_month) {
      if (Number(tpl.billing_year) !== appState.year || Number(tpl.billing_month) !== appState.month) {
        appState.setPeriod(Number(tpl.billing_year), Number(tpl.billing_month));
      }
    }
    renderShell();
  }

  function renderSetupAndTankTab(body) {
    body.innerHTML = `
      <div class="ss-subtabs" style="margin-bottom:12px">
        <button type="button" class="tab ${state.setupSubTab === 'setup' ? 'active' : ''}" data-setupsub="setup">${escapeHTML(t('ss_subtab_setup'))}</button>
        <button type="button" class="tab ${state.setupSubTab === 'oil_tank' ? 'active' : ''}" data-setupsub="oil_tank">${escapeHTML(t('ss_subtab_oil_tank'))}</button>
      </div>
      <div id="ss-setup-subhost"></div>`;
    body.querySelectorAll('[data-setupsub]').forEach((btn) =>
      btn.addEventListener('click', () => {
        state.setupSubTab = btn.dataset.setupsub;
        renderSetupAndTankTab(body);
      })
    );
    const subHost = body.querySelector('#ss-setup-subhost');
    if (state.setupSubTab === 'oil_tank') {
      renderOilTankSubTab(subHost, ctx);
    } else {
      renderSetupTab(subHost, ctx);
    }
  }

  const ctx = {
    state,
    api,
    money,
    fmtDate,
    fmtPct,
    modeLabel,
    profileModeBadge,
    getDefaultDate,
    loadAll,
    refreshUnsettledBadge,
    getSingleSelectedSupply,
    getSupplyMembers,
    clearAllTooltips,
    toggleTooltip,
    navigateToPeriod,
    openPrefilledExpense,
    renderOilTankSubTab: (host) => renderOilTankSubTab(host, ctx),
    renderDailyTab: () => renderDailyTab(container.querySelector('#ss-body'), ctx),
    renderUnsettledTab: () => renderUnsettledTab(container.querySelector('#ss-body'), ctx),
    renderPlanningTab: () => renderPlanningTab(container.querySelector('#ss-body'), ctx),
    renderSetupTab: () => renderSetupAndTankTab(container.querySelector('#ss-body')),
  };

  function renderShell() {
    if (!container.isConnected) return;
    container.innerHTML = `
      <section class="page gas-page">
        <div class="page-header">
          <div>
            <p class="eyebrow">${escapeHTML(t('ss_eyebrow'))}</p>
            <h1>${escapeHTML(t('ss_unified_title'))}</h1>
          </div>
          <div style="display:flex;gap:8px;align-items:center">
            <select id="ss-building-select" style="padding:6px 10px">
              ${state.buildings.map((b) => `<option value="${b.id}" ${b.id === state.selectedBuildingId ? 'selected' : ''}>${escapeHTML(b.name)}</option>`).join('')}
            </select>
            <button type="button" id="ss-help-btn" class="btn btn-secondary" style="border-radius:50%;width:34px;height:34px;padding:0;font-weight:700" title="${escapeHTML(t('ss_help_tooltip'))}">?</button>
          </div>
        </div>
        <div class="tabs">
          <button type="button" class="tab ${state.activeTab === 'daily' ? 'active' : ''}" data-tab="daily">${escapeHTML(t('ss_tab_period_expenses'))}</button>
          <button type="button" class="tab ${state.activeTab === 'unsettled' ? 'active' : ''}" data-tab="unsettled">
            ${escapeHTML(t('ss_tab_unsettled'))}
            <span id="ss-unsettled-badge" class="ss-tab-badge" ${state.unsettledCount > 0 ? '' : 'hidden'}>${state.unsettledCount}</span>
          </button>
          <button type="button" class="tab ${state.activeTab === 'planning' ? 'active' : ''}" data-tab="planning">${escapeHTML(t('ss_tab_planning'))}</button>
          <button type="button" class="tab ${state.activeTab === 'setup' ? 'active' : ''}" data-tab="setup">${escapeHTML(t('ss_tab_setup_tank'))}</button>
        </div>
        <div id="ss-body"></div>
      </section>`;

    container.querySelector('#ss-building-select').addEventListener('change', async (e) => {
      state.selectedBuildingId = Number(e.target.value);
      state.selectedSupplyIds.clear();
      state.ownerOnlyFilter = false;
      state.editingBillId = null;
      state.editingProfileId = null;
      state.editingSupplyId = null;
      state.editingRuleId = null;
      state.editingTaskId = null;
      await refreshUnsettledBadge();
      renderShell();
    });

    container.querySelectorAll('[data-tab]').forEach((b) =>
      b.addEventListener('click', () => {
        state.activeTab = b.dataset.tab;
        renderShell();
      })
    );

    container.querySelector('#ss-help-btn').addEventListener('click', () => {
      const dlg = document.createElement('dialog');
      dlg.style.cssText = 'border:1px solid #94a3b8;border-radius:10px;padding:18px;max-width:520px;width:92%';
      dlg.innerHTML = `<h3 style="margin-top:0">${escapeHTML(t('ss_help_title'))}</h3>
        <p data-i18n-html="ss_help_body" style="font-size:0.9rem;line-height:1.58;color:#334155"></p>
        <div style="text-align:right;margin-top:12px"><button type="button" class="btn">${escapeHTML(t('ss_close'))}</button></div>`;
      document.body.append(dlg);
      dlg.querySelector('button').addEventListener('click', () => {
        dlg.close();
        dlg.remove();
      });
      dlg.showModal();
    });

    const body = container.querySelector('#ss-body');
    if (state.activeTab === 'daily') renderDailyTab(body, ctx);
    else if (state.activeTab === 'unsettled') renderUnsettledTab(body, ctx);
    else if (state.activeTab === 'planning') renderPlanningTab(body, ctx);
    else renderSetupAndTankTab(body);
  }

  activeTipOutsideListener = (e) => {
    if (!container.isConnected) {
      document.removeEventListener('click', activeTipOutsideListener);
      activeTipOutsideListener = null;
      clearAllTooltips();
      return;
    }
    if (!e.target.closest('.ui-tip-btn')) {
      clearAllTooltips();
    }
  };
  document.addEventListener('click', activeTipOutsideListener);

  activePeriodListener = () => {
    if (!container.isConnected) {
      window.removeEventListener('periodChanged', activePeriodListener);
      activePeriodListener = null;
      if (activeTipOutsideListener) {
        document.removeEventListener('click', activeTipOutsideListener);
        activeTipOutsideListener = null;
      }
      clearAllTooltips();
      return;
    }
    if (state.activeTab === 'daily') ctx.renderDailyTab();
    else if (state.activeTab === 'planning') ctx.renderPlanningTab();
  };
  window.addEventListener('periodChanged', activePeriodListener);

  await loadAll();
  renderShell();
}

export default initSharedSupplies;
