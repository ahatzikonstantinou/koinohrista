import { appState } from './state.js';
import { getGreekMonth } from './utils.js';

// Κάνουμε διαθέσιμο το appState σε όλα τα views
window.appState = appState;
window.AppState = appState;

const routes = {
  episkopisi:  ['Επισκόπηση', 'episkopisi.html', './views/dashboard.js'],
  koina:       ['Πίνακας Κοινοχρήστων', 'koina.html', './views/utilities_table.js'],
  logariasmoi: ['Λογαριασμοί', 'logariasmoi.html', './views/bills.js'],
  pliromes:    ['Πληρωμές & Αποδείξεις', 'pliromes.html', './views/payments.js'],
  petrelaio:   ['Πετρέλαιο', 'petrelaio.html', './views/oil.js'],
  enoikiastes: ['Ενοικιαστές', 'enoikiastes.html', './views/tenants.js'],
  koudounia:   ['Κουδούνια', 'koudounia.html', './views/doorbells.js'],
  paroxes:     ['Κοινές Παροχές', null, './views/shared_supplies.js'],
  schediasths: ['Σχεδιαστής Εντύπων', 'schediasths.html', './views/templates_editor.js'],
  excel:       ['Εισαγωγή Excel', 'excel.html', './views/import_excel.js'],
  odigos:      ['Οδηγός Χρήσης', 'odigos.html', './views/user_guide.js'],
  akinita:     ['Κτήρια & Διαμερίσματα', 'akinita.html', './views/properties.js'],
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
  const route = location.hash.replace(/^#\/|\/$/g, '').split('/')[0];
  return routes[route] ? route : 'episkopisi';
}

let activeCleanup = null;

async function loadRoute() {
  const route = currentRoute();
  const [title, fileName, modulePath] = routes[route];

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
      const response = await fetch(`/js/views/${fileName}`, { cache: 'no-store' });
      mainContent.innerHTML = response.ok ? await response.text() : '';
    } else {
      mainContent.innerHTML = '';
    }

    if (modulePath) {
      const module = await import(`${modulePath}?v=${Date.now()}`);
      const initializer = module.default || Object.values(module).find(fn => typeof fn === 'function');
      if (typeof initializer === 'function') {
        const cleanup = await initializer(mainContent, { year: appState.year, month: appState.month });
        if (typeof cleanup === 'function') activeCleanup = cleanup;
      }
    }

    updatePeriodLabels();
    mainContent.querySelectorAll('table').forEach(table => table.classList.add('responsive-table'));
    mainContent.focus({ preventScroll: true });
  } catch (error) {
    console.error(error);
    mainContent.innerHTML = `<section class="panel"><h1>${title}</h1><p class="empty">Σφάλμα φόρτωσης: ${error.message}</p></section>`;
  }
}

function updatePeriodLabels() {
  const label = `${getGreekMonth(appState.month)} ${appState.year}`;
  document.querySelectorAll('[data-period-label]').forEach(element => { element.textContent = label; });
}

syncPeriodControls();
window.addEventListener('hashchange', loadRoute);
window.addEventListener('periodChanged', event => {
  syncPeriodControls();
  updatePeriodLabels();
  loadRoute();
});

if (!location.hash) location.hash = '#/episkopisi';
else loadRoute();
