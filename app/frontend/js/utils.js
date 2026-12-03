const greekMonths = [
  'Ιανουάριος', 'Φεβρουάριος', 'Μάρτιος', 'Απρίλιος', 'Μάιος', 'Ιούνιος',
  'Ιούλιος', 'Αύγουστος', 'Σεπτέμβριος', 'Οκτώβριος', 'Νοέμβριος', 'Δεκέμβριος'
];

export function formatCurrency(value) {
  const number = Number(value || 0);
  return new Intl.NumberFormat('el-GR', { style: 'currency', currency: 'EUR' }).format(number);
}

export function formatDate(value) {
  if (!value) return '';
  const date = value instanceof Date ? value : new Date(String(value).slice(0, 10));
  if (Number.isNaN(date.getTime())) return '';
  const day = String(date.getDate()).padStart(2, '0');
  const month = String(date.getMonth() + 1).padStart(2, '0');
  return `${day}/${month}/${date.getFullYear()}`;
}

export function getGreekMonth(month) {
  const index = Number(month) - 1;
  return greekMonths[index] || '';
}

export function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>'"]/g, character => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;'
  })[character]);
}
