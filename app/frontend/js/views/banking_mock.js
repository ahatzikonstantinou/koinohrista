/* Απομονωμένο UI Προσομοίωσης Open Banking (φορτώνεται μόνο σε Dev / Mock mode) */

export function mountBankingMockPanel(slotEl, { aptList, onSimulated }) {
  if (!slotEl) return;
  const today = new Date().toISOString().slice(0, 10);

  slotEl.innerHTML = `
    <form id="mock-bank-form" class="card payment-form mock-bank-box">
      <div class="mock-bank-header">
        <strong>Προσομοίωση Εισερχόμενου Εμβάσματος (Dev Mock)</strong>
        <button type="button" id="mock-connect-btn" class="btn btn-secondary">1-Click Mock Σύνδεση Τράπεζας</button>
      </div>
      <div class="form-grid">
        <label>Γρήγορη επιλογή ενοικιαστή
          <select id="mock-preset-apt">
            <option value="">-- Χειροκίνητη συμπλήρωση --</option>
            ${aptList.map((a) => `<option value="${a.apartment_id}">${a.building_name} — ${a.apartment_name} (${a.tenant_name})</option>`).join('')}
          </select>
        </label>
        <label>Ημερομηνία Κίνησης<input name="booking_date" type="date" value="${today}" required></label>
        <label>Ποσό Εμβάσματος (€)<input name="amount" id="mock-amount" type="number" step="0.01" required></label>
        <label>Αποστολέας<input name="debtor_name" id="mock-debtor" type="text" required></label>
        <label>Αιτιολογία<input name="remittance_info" id="mock-remittance" type="text"></label>
      </div>
      <div style="display:flex; gap:8px; flex-wrap:wrap">
        <button type="submit" class="btn">Αποστολή Εικονικού Εμβάσματος</button>
        <button type="button" id="mock-fill-rent" class="btn btn-secondary">Δοκιμή Κωδικού RENT</button>
        <button type="button" id="mock-fill-koin" class="btn btn-secondary">Δοκιμή Κωδικού KOIN</button>
      </div>
    </form>
  `;

  const form = slotEl.querySelector('#mock-bank-form');
  const presetSel = slotEl.querySelector('#mock-preset-apt');

  function fillFromApt(mode = 'rent') {
    const apt = aptList.find((a) => String(a.apartment_id) === presetSel.value) || aptList[0];
    if (!apt) return;
    const ym = today.slice(2, 4) + today.slice(5, 7);
    slotEl.querySelector('#mock-debtor').value = (apt.tenant_name || 'ΕΝΟΙΚΙΑΣΤΗΣ').toUpperCase();
    if (mode === 'rent') {
      slotEl.querySelector('#mock-amount').value = Number(apt.monthly_rent || 450).toFixed(2);
      slotEl.querySelector('#mock-remittance').value = `ΕΝΟΙΚΙΟ RENT-B${apt.building_id}-A${apt.apartment_id}-101`;
    } else {
      slotEl.querySelector('#mock-amount').value = '58.40';
      slotEl.querySelector('#mock-remittance').value = `ΚΟΙΝΟΧΡΗΣΤΑ KOIN-B${apt.building_id}-A${apt.apartment_id}-${ym}`;
    }
  }

  presetSel.addEventListener('change', () => fillFromApt('rent'));
  slotEl.querySelector('#mock-fill-rent').addEventListener('click', () => fillFromApt('rent'));
  slotEl.querySelector('#mock-fill-koin').addEventListener('click', () => fillFromApt('koin'));

  const mockConnectBtn = slotEl.querySelector('#mock-connect-btn');
  mockConnectBtn.addEventListener('click', async () => {
    mockConnectBtn.disabled = true;
    try {
      const res = await fetch('/api/banking/mock/connect', { method: 'POST' });
      if (!res.ok) { alert(`Σφάλμα Mock Σύνδεσης: ${await res.text()}`); return; }
      if (onSimulated) await onSimulated();
    } finally {
      mockConnectBtn.disabled = false;
    }
  });

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    const res = await fetch('/api/banking/mock/simulate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        booking_date: fd.get('booking_date'),
        amount: Number(fd.get('amount')),
        debtor_name: fd.get('debtor_name'),
        remittance_info: fd.get('remittance_info'),
      }),
    });
    if (!res.ok) { alert(await res.text()); return; }
    if (onSimulated) await onSimulated();
  });
}
