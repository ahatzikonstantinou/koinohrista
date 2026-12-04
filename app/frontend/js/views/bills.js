/* Καταχώρηση λογαριασμών κοινοχρήστων — Vanilla JS ES module */

const fmt = new Intl.NumberFormat('el-GR', { style: 'currency', currency: 'EUR' });

function addBillsStyles() {
  if (document.querySelector('#bills-table-styles')) return;
  const s = document.createElement('style');
  s.id = 'bills-table-styles';
  s.textContent = `
    .bills-table { border-collapse: collapse; width: 100%; font-size: 0.9rem; margin-top: 14px; background: #fff; }
    .bills-table th, .bills-table td { border: 1px solid #cbd5e1; padding: 8px 11px; vertical-align: middle; }
    .bills-table thead th { background: #f8fafc; color: #1e293b; font-weight: 600; border-bottom: 2px solid #94a3b8; text-align: left; }
    .bills-table tbody tr:nth-child(even) td { background: #f8fafc; }
    .bills-table tbody tr:hover td { background: #eff6ff; }
    .bills-table .num { text-align: right; font-variant-numeric: tabular-nums; font-weight: 700; }
    .bills-table .center { text-align: center; }
    .bill-badge-gen { display: inline-block; padding: 2px 9px; border-radius: 999px; background: #e0f2fe; color: #0369a1; font-size: 0.8rem; font-weight: 600; }
    .bill-badge-oil { display: inline-block; padding: 2px 9px; border-radius: 999px; background: #fef3c7; color: #92400e; font-size: 0.8rem; font-weight: 600; }
    .bills-actions { display: flex; gap: 6px; justify-content: center; }
  `;
  document.head.append(s);
}

function period(detail = {}) {
  return {
    year: Number(detail.year ?? window.appState?.year ?? new Date().getFullYear()),
    month: Number(detail.month ?? window.appState?.month ?? new Date().getMonth() + 1),
  };
}

function formatDate(d) {
  if (!d) return '—';
  const parts = String(d).split('-');
  return parts.length === 3 ? `${parts[2]}/${parts[1]}/${parts[0]}` : String(d);
}

async function api(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) throw new Error((await response.text()) || `HTTP ${response.status}`);
  return response.status === 204 ? null : response.json();
}

function td(label, value) {
  const cell = document.createElement('td');
  cell.dataset.label = label;
  cell.textContent = value;
  return cell;
}

function field(label, name, type = 'text') {
  const wrap = document.createElement('label');
  wrap.className = 'form-field';
  wrap.append(document.createTextNode(label));
  const input = document.createElement('input');
  input.type = type;
  input.name = name;
  wrap.append(input);
  return { wrap, input };
}

export async function initBills(container = document.querySelector('#mainContent, main'), detail = {}) {
  if (!container) return;
  addBillsStyles();
  const p = period(detail);
  container.replaceChildren();

  const header = document.createElement('div');
  header.className = 'page-header';
  header.innerHTML = '<div><h1>Λογαριασμοί Κοινοχρήστων</h1><span class="period-label" data-period-label></span></div>';

  const form = document.createElement('form');
  form.className = 'card bill-form';

  const buildingWrap = document.createElement('label');
  buildingWrap.className = 'form-field';
  buildingWrap.append(document.createTextNode('Κτήριο'));
  const building = document.createElement('select');
  building.name = 'building_id';
  buildingWrap.append(building);

  const description = field('Περιγραφή', 'description');
  description.input.required = true;

  const typeWrap = document.createElement('label');
  typeWrap.className = 'form-field';
  typeWrap.append(document.createTextNode('Τύπος'));
  const billType = document.createElement('select');
  billType.name = 'bill_type';
  billType.innerHTML = '<option value="Γενικό">Γενικό</option><option value="Πετρελαίου">Πετρελαίου</option>';
  typeWrap.append(billType);

  const date = field('Ημ/νία', 'bill_date', 'date');
  const amount = field('Ποσό (€)', 'amount', 'number');
  amount.input.step = '0.01';
  amount.input.required = true;

  const actions = document.createElement('div');
  actions.className = 'form-actions';
  const submit = document.createElement('button');
  submit.type = 'submit';
  submit.className = 'btn';
  submit.textContent = 'Αποθήκευση λογαριασμού';
  const cancel = document.createElement('button');
  cancel.type = 'button';
  cancel.className = 'btn btn-secondary';
  cancel.textContent = 'Νέα καταχώρηση';
  actions.append(submit, cancel);

  form.append(buildingWrap, description.wrap, typeWrap, date.wrap, amount.wrap, actions);
  const table = document.createElement('table');
  table.className = 'responsive-table bills-table';
  table.innerHTML = '<thead><tr><th>Έτος</th><th>Μήνας</th><th>Κτήριο</th><th>Περιγραφή</th><th>Τύπος</th><th>Ημ/νία</th><th>Ποσό</th><th>Ενέργειες</th></tr></thead><tbody></tbody>';
  container.append(header, form, table);

  const buildingsMap = new Map();
  const dash = await api(`/api/dashboard?year=${p.year}&month=${p.month}`).catch(() => ({ apartments: [] }));
  (dash.apartments || []).forEach((a) => {
    if (a.building_id && !buildingsMap.has(Number(a.building_id))) {
      buildingsMap.set(Number(a.building_id), a.building_name);
    }
  });
  if (!buildingsMap.size) buildingsMap.set(1, 'Ευδόξου 26');
  buildingsMap.forEach((name, id) => building.add(new Option(name, String(id))));

  let editingId = null;
  function resetForm() {
    editingId = null;
    form.reset();
    billType.value = 'Γενικό';
    submit.textContent = 'Αποθήκευση λογαριασμού';
  }

    async function load() {
    const cur = period();
    const query = new URLSearchParams({ building_id: building.value || '1', year: String(cur.year), month: String(cur.month) });
    const bills = await api(`/api/bills?${query}`);
    const tbody = table.tBodies[0];
    tbody.replaceChildren();
    (bills || []).forEach((bill) => {
      const tr = document.createElement('tr');
      const bLabel = buildingsMap.get(Number(bill.building_id)) || 'Ευδόξου 26';
      const tLabel = bill.bill_type === 'Πετρελαίου' || bill.bill_type === 'oil' ? 'Πετρελαίου' : 'Γενικό';

      const cYear = td('Έτος', bill.billing_year ?? cur.year);
      cYear.className = 'center';
      const cMonth = td('Μήνας', bill.billing_month ?? cur.month);
      cMonth.className = 'center';
      const cType = td('Τύπος', '');
      cType.className = 'center';
      cType.innerHTML = `<span class="${tLabel === 'Πετρελαίου' ? 'bill-badge-oil' : 'bill-badge-gen'}">${tLabel}</span>`;
      const cDate = td('Ημ/νία', formatDate(bill.bill_date));
      cDate.className = 'center';
      const cAmt = td('Ποσό', fmt.format(Number(bill.amount || 0)));
      cAmt.className = 'num';

      tr.append(
        cYear,
        cMonth,
        td('Κτήριο', bLabel),
        td('Περιγραφή', bill.description ?? '—'),
        cType,
        cDate,
        cAmt,
      );

      const actionsCell = document.createElement('td');
      actionsCell.dataset.label = 'Ενέργειες';
      actionsCell.className = 'center';
      const actWrap = document.createElement('div');
      actWrap.className = 'bills-actions';

      const edit = document.createElement('button');
      edit.type = 'button';
      edit.className = 'btn btn-secondary';
      edit.textContent = 'Επεξεργασία';
      edit.addEventListener('click', () => {
        editingId = bill.id;
        if (bill.building_id) building.value = String(bill.building_id);
        description.input.value = bill.description ?? '';
        billType.value = tLabel;
        date.input.value = bill.bill_date ?? '';
        amount.input.value = bill.amount ?? '';
        submit.textContent = 'Ενημέρωση λογαριασμού';
      });

      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'btn btn-danger';
      remove.textContent = 'Διαγραφή';
      remove.addEventListener('click', async () => {
        if (!confirm('Να διαγραφεί ο λογαριασμός;')) return;
        await api(`/api/bills/${bill.id}`, { method: 'DELETE' });
        await load();
      });

      actWrap.append(edit, remove);
      actionsCell.append(actWrap);
      tr.append(actionsCell);
      tbody.append(tr);
    });

    if (!bills?.length) {
      const tr = document.createElement('tr');
      const cell = td('Λογαριασμοί', 'Δεν υπάρχουν λογαριασμοί για αυτή την περίοδο.');
      cell.className = 'center';
      cell.colSpan = 8;
      tr.append(cell);
      tbody.append(tr);
    }
  }


  cancel.addEventListener('click', resetForm);
  building.addEventListener('change', load);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const cur = period();
    await api(editingId ? `/api/bills/${editingId}` : '/api/bills', {
      method: editingId ? 'PUT' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        billing_year: cur.year,
        billing_month: cur.month,
        building_id: Number(building.value || 1),
        description: description.input.value.trim(),
        bill_type: billType.value,
        bill_date: date.input.value || null,
        amount: Number(amount.input.value),
      }),
    });
    resetForm();
    await load();
  });

  resetForm();
  await load();
}

export default initBills;
document.addEventListener('periodChanged', (e) => {
  const c = document.querySelector('#mainContent, main');
  if (c && document.querySelector('.bills-table')) initBills(c, e.detail || {}).catch(() => {});
});
