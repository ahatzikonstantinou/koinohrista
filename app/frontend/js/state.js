const STORAGE_KEY = 'koinohrista.appState';

function readStoredState() {
  try {
    const stored = JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}');
    return {
      year: Number.isInteger(stored.year) ? stored.year : new Date().getFullYear(),
      month: Number.isInteger(stored.month) ? stored.month : new Date().getMonth() + 1
    };
  } catch {
    return { year: new Date().getFullYear(), month: new Date().getMonth() + 1 };
  }
}

class AppState {
  constructor() {
    const initial = readStoredState();
    this.year = initial.year;
    this.month = initial.month;
  }

  setPeriod(year, month) {
    const nextYear = Number(year);
    const nextMonth = Number(month);
    if (!Number.isInteger(nextYear) || nextMonth < 1 || nextMonth > 12) return;

    this.year = nextYear;
    this.month = nextMonth;
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ year: this.year, month: this.month }));
    window.dispatchEvent(new CustomEvent('periodChanged', {
      detail: { year: this.year, month: this.month }
    }));
  }

  moveMonth(delta) {
    let month = this.month + Number(delta);
    let year = this.year;
    if (month > 12) { month = 1; year += 1; }
    if (month < 1) { month = 12; year -= 1; }
    this.setPeriod(year, month);
  }
}

export const appState = new AppState();
