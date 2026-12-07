import { appState } from './state.js';
import { getGreekMonth } from './utils.js';
import { initI18n, getLang, setLang, t, translateContainer, observeTranslations } from './i18n.js?v=2';
import { getDashboardData, invalidateDashboardCache } from './api.js';

const APP_BOOT_V = Date.now();

// Κάνουμε διαθέσιμο το appState σε όλα τα views
window.appState = appState;
window.AppState = appState;

const routes = {
  episkopisi:  ['nav_episkopisi', 'episkopisi.html', './views/dashboard.js'],
  koina:       ['nav_koina', 'koina.html', './views/utilities_table.js'],
  paroxes:     ['nav_paroxes', null, './views/shared_supplies.js'],
  pliromes:    ['nav_pliromes', 'pliromes.html', './views/payments.js'],
  enoikiastes: ['nav_enoikiastes', 'enoikiastes.html', './views/tenants.js'],
  koudounia:   ['nav_koudounia', 'koudounia.html', './views/doorbells.js'],
  schediasths: ['nav_schediasths', 'schediasths.html', './views/templates_editor.js'],
  excel:       ['nav_excel', 'excel.html', './views/import_excel.js'],
  odigos:      ['nav_odigos', 'odigos.html', './views/user_guide.js'],
  akinita:     ['nav_akinita', 'akinita.html', './views/properties.js'],
};

const routeRedirects = {
  logariasmoi: '#/paroxes',
  petrelaio: '#/paroxes',
};

const monthSelect = document.querySelector('#monthSelect');
const yearSelect = document.querySelector('#yearSelect');
const sidebar = document.querySelector('#sidebar');
const drawerOverlay = document.querySelector('#drawerOverlay');
const menuButton = document.querySelector('#menuButton');
const mainContent = document.querySelector('#mainContent');

for (let year = 2017; year <= 2030; year += 1) {
  yearSelect.add(new Option(String(year), String(year)));
}

function syncPeriodControls() {
  monthSelect.value = String(appState.month);
  yearSelect.value = String(appState.year);
}

monthSelect.addEventListener('change', () => appState.setPeriod(appState.year, monthSelect.value));
yearSelect.addEventListener('change', () => appState.setPeriod(yearSelect.value, appState.month));
document.querySelector('#previousPeriod').addEventListener('click', () => appState.moveMonth(-1));
document.querySelector('#nextPeriod').addEventListener('click', () => appState.moveMonth(1));

function setDrawer(open) {
  sidebar.classList.toggle('open', open);
  drawerOverlay.hidden = !open;
  menuButton.setAttribute('aria-expanded', String(open));
}

menuButton.addEventListener('click', () => setDrawer(!sidebar.classList.contains('open')));
drawerOverlay.addEventListener('click', () => setDrawer(false));
document.querySelector('#moreButton').addEventListener('click', () => setDrawer(true));

function currentRoute() {
  const hashPath = location.hash.split('?')[0];
  const route = hashPath.replace(/^#\/|\/$/g, '').split('/')[0];
  return routes[route] ? route : 'episkopisi';
}

let activeCleanup = null;
let routeGeneration = 0;
let routeAbortController = null;

async function loadRoute() {
  const hashPath = location.hash.split('?')[0];
  const rawRoute = hashPath.replace(/^#\/|\/$/g, '').split('/')[0];
  if (routeRedirects[rawRoute]) {
    location.replace(routeRedirects[rawRoute]);
    return;
  }
  const route = currentRoute();
  const [titleKey, fileName, modulePath] = routes[route];
  const title = t(titleKey);

  const myGen = ++routeGeneration;
  if (routeAbortController) {
    routeAbortController.abort();
  }
  routeAbortController = new AbortController();
  const { signal } = routeAbortController;

  if (typeof activeCleanup === 'function') {
    activeCleanup();
    activeCleanup = null;
  }

  setDrawer(false);
  document.querySelectorAll('[data-route]').forEach(link => {
    link.classList.toggle('active', link.dataset.route === route);
  });
  document.title = `${title} — Κοινόχρηστα`;
  mainContent.innerHTML = '<div class="loading">Φόρτωση…</div>';

  try {
    // Φορτώνουμε προαιρετικά το HTML κέλυφος αν υπάρχει
    if (fileName) {
      const response = await fetch(`/js/views/${fileName}`, { cache: 'no-store', signal });
      if (myGen !== routeGeneration) return;
      const html = response.ok ? await response.text() : '';
      if (myGen !== routeGeneration) return;
      mainContent.innerHTML = html;
    } else {
      mainContent.innerHTML = '';
    }
    translateContainer(mainContent);

    if (modulePath) {
      const module = await import(`${modulePath}?v=${APP_BOOT_V}`);
      if (myGen !== routeGeneration) return;
      const initializer = module.default || Object.values(module).find(fn => typeof fn === 'function');
      if (typeof initializer === 'function') {
        const cleanup = await initializer(mainContent, { year: appState.year, month: appState.month, signal });
        if (myGen !== routeGeneration) {
          if (typeof cleanup === 'function') cleanup();
          return;
        }
        if (typeof cleanup === 'function') activeCleanup = cleanup;
      }
    }

    if (myGen !== routeGeneration) return;
    updatePeriodLabels();
    refreshHeaderKpis(false);
    mainContent.querySelectorAll('table').forEach(table => table.classList.add('responsive-table'));
    mainContent.focus({ preventScroll: true });
  } catch (error) {
    if (error?.name === 'AbortError' || myGen !== routeGeneration) return;
    console.error(error);
    mainContent.innerHTML = `<section class="panel"><h1>${title}</h1><p class="empty">Σφάλμα φόρτωσης: ${error.message}</p></section>`;
  }
}

function updatePeriodLabels() {
  const label = `${getGreekMonth(appState.month)} ${appState.year}`;
  document.querySelectorAll('[data-period-label]').forEach(element => { element.textContent = label; });
}

/* --- Sticky Header KPIs & Language Switcher μέσα στο .topbar --- */
const headerFmt = new Intl.NumberFormat('el-GR', { style: 'currency', currency: 'EUR' });
let selectedHeaderBuilding = 'all';
let latestDashboardData = null;

function ensureHeaderKpiBar() {
  if (document.querySelector('#headerKpiBar')) return;
  const topbar = document.querySelector('.topbar');
  const periodControls = document.querySelector('.period-controls');
  if (!topbar || !periodControls) return;

  const style = document.createElement('style');
  style.textContent = `
    .topbar { flex-wrap: nowrap; gap: 10px; }
    .topbar-kpis {
      display: flex;
      align-items: center;
      gap: 8px;
      margin-left: 12px;
      margin-right: auto;
      overflow-x: auto;
      scrollbar-width: none;
    }
    .topbar-kpis::-webkit-scrollbar { display: none; }
    .topbar-kpis select {
      min-height: 36px;
      padding: 0 8px;
      border: 1px solid rgba(255,255,255,.35);
      border-radius: 8px;
      background: var(--primary-2);
      color: #fff;
      font-size: 0.82rem;
      font-weight: 600;
      cursor: pointer;
    }
    .hkpi-pills { display: flex; align-items: center; gap: 6px; flex-wrap: nowrap; }
    .hkpi-pill {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 5px 9px;
      border-radius: 8px;
      background: rgba(255,255,255,.13);
      color: #fff;
      font-size: 0.79rem;
      white-space: nowrap;
      border: 1px solid rgba(255,255,255,.18);
    }
    .hkpi-pill strong { font-variant-numeric: tabular-nums; font-weight: 700; }
    .hkpi-pill.has-debt { background: rgba(220, 38, 38, .85); border-color: rgba(254, 202, 202, .5); }
    .hkpi-pill.is-clear { background: rgba(255,255,255,.11); color: rgba(255,255,255,.92); }
    .lang-select {
      min-height: 44px;
      border: 1px solid rgba(255,255,255,.35);
      border-radius: 8px;
      padding: 0 8px;
      color: #fff;
      background: var(--primary-2);
      font-weight: 700;
      cursor: pointer;
    }
    @media (max-width: 1280px) {
      .topbar { height: auto; min-height: var(--topbar); flex-wrap: wrap; padding-top: 6px; padding-bottom: 6px; }
      .topbar-kpis { order: 3; flex-basis: 100%; margin: 2px 0 0 0; }
      .period-controls { margin-left: auto; }
    }
    @media (max-width: 767px) {
      .topbar-kpis { gap: 6px; }
      .topbar-kpis select { min-height: 32px; font-size: 0.76rem; }
      .hkpi-pill { padding: 3px 7px; font-size: 0.73rem; }
      .lang-select { min-height: 44px; padding: 0 6px; font-size: 0.8rem; }
    }
  `;
  document.head.append(style);

  const bar = document.createElement('div');
  bar.id = 'headerKpiBar';
  bar.className = 'topbar-kpis';
  bar.innerHTML = `
    <select id="headerBuildingFilter" aria-label="${t('all_buildings')}">
      <option value="all">${t('all_buildings')}</option>
    </select>
    <div id="headerKpiPills" class="hkpi-pills"></div>
  `;
  topbar.insertBefore(bar, periodControls);

  bar.querySelector('#headerBuildingFilter').addEventListener('change', (e) => {
    selectedHeaderBuilding = e.target.value;
    renderHeaderKpis();
  });

  if (!document.querySelector('#langSelect')) {
    const langSelect = document.createElement('select');
    langSelect.id = 'langSelect';
    langSelect.className = 'lang-select';
    langSelect.setAttribute('aria-label', 'Language');
    langSelect.innerHTML = '<option value="el">🇬🇷 ΕΛ</option><option value="en">🇬🇧 EN</option>';
    langSelect.value = getLang();
    topbar.append(langSelect);

    langSelect.addEventListener('change', (e) => {
      setLang(e.target.value);
    });
  }
}

function renderHeaderKpis() {
  const pillsEl = document.querySelector('#headerKpiPills');
  const selectEl = document.querySelector('#headerBuildingFilter');
  if (!pillsEl || !selectEl || !latestDashboardData) return;

  const buildingsList = latestDashboardData.by_building || [];
  const currentVal = selectedHeaderBuilding;
  selectEl.innerHTML = `<option value="all">${t('all_buildings')}</option>` +
    buildingsList.map(b => `<option value="${b.building_id}">${b.building_name}</option>`).join('');
  if ([...selectEl.options].some(o => o.value === currentVal)) {
    selectEl.value = currentVal;
  } else {
    selectedHeaderBuilding = 'all';
    selectEl.value = 'all';
  }

  const src = selectedHeaderBuilding === 'all'
    ? latestDashboardData
    : (buildingsList.find(b => String(b.building_id) === String(selectedHeaderBuilding)) || latestDashboardData);

  const items = [
    [t('kpi_rent'), Number(src.unpaid_rent || 0)],
    [t('kpi_utilities'), Number(src.unpaid_utilities || 0)],
    [t('kpi_shared_supplies'), Number(src.shared_supplies_unpaid || 0)],
    [t('kpi_oil'), Number(src.oil_pending || 0)],
  ];

  pillsEl.innerHTML = items.map(([label, val]) => {
    const cls = val > 0.005 ? 'has-debt' : 'is-clear';
    return `<span class="hkpi-pill ${cls}" title="${t('kpi_unpaid_prefix')} ${label}">${label}: <strong>${headerFmt.format(val)}</strong></span>`;
  }).join('');
}

async function refreshHeaderKpis(force = true) {
  ensureHeaderKpiBar();
  try {
    latestDashboardData = await getDashboardData(appState.year, appState.month, { force });
    renderHeaderKpis();
  } catch (_) {}
}

window.refreshHeaderKpis = refreshHeaderKpis;
window.getDashboardData = getDashboardData;

function applyShellTranslations() {
  const brand = document.querySelector('.brand');
  if (brand) brand.textContent = t('brand');

  document.querySelectorAll('.side-nav a[data-route]').forEach((a) => {
    const icon = a.querySelector('span');
    const key = `nav_${a.dataset.route}`;
    if (icon) {
      a.replaceChildren(icon, document.createTextNode(t(key)));
    } else {
      const emoji = a.textContent.trim().split(' ')[0];
      a.textContent = `${emoji} ${t(key)}`;
    }
  });

  const bnavMap = { episkopisi: 'nav_episkopisi', koina: 'bnav_koina', pliromes: 'bnav_pliromes' };
  document.querySelectorAll('.bottom-nav a[data-route]').forEach((a) => {
    const small = a.querySelector('small');
    if (small && bnavMap[a.dataset.route]) small.textContent = t(bnavMap[a.dataset.route]);
  });
  const moreSmall = document.querySelector('#moreButton small');
  if (moreSmall) moreSmall.textContent = t('bnav_more');
}

await initI18n();
observeTranslations(document.body);
syncPeriodControls();
applyShellTranslations();
refreshHeaderKpis(false);

window.addEventListener('hashchange', () => { loadRoute(); });
window.addEventListener('periodChanged', () => {
  invalidateDashboardCache();
  syncPeriodControls();
  updatePeriodLabels();
  loadRoute();
});
window.addEventListener('langChanged', () => {
  applyShellTranslations();
  updatePeriodLabels();
  renderHeaderKpis();
  loadRoute();
});

if (!location.hash) location.hash = '#/episkopisi';
else loadRoute();
