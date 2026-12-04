import { getMonthName } from './i18n.js?v=2';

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
  return getMonthName(month);
}

export function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>'"]/g, character => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;'
  })[character]);
}
