export async function request(path, options = {}) {
  const response = await fetch(path, options);
  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    try {
      const body = await response.json();
      message = body.detail || body.message || message;
    } catch {}
    throw new Error(message);
  }
  return response;
}

const DASHBOARD_CACHE_TTL_MS = 3000;
const dashboardCache = new Map();
const dashboardInFlight = new Map();

function createAbortError() {
  try {
    return new DOMException('Aborted', 'AbortError');
  } catch {
    const err = new Error('Aborted');
    err.name = 'AbortError';
    return err;
  }
}

function withAbortSignal(promise, signal) {
  if (!signal) return promise;
  if (signal.aborted) return Promise.reject(createAbortError());
  return new Promise((resolve, reject) => {
    const onAbort = () => reject(createAbortError());
    signal.addEventListener('abort', onAbort, { once: true });
    promise.then(
      (val) => {
        signal.removeEventListener('abort', onAbort);
        resolve(val);
      },
      (err) => {
        signal.removeEventListener('abort', onAbort);
        reject(err);
      },
    );
  });
}

export function invalidateDashboardCache() {
  dashboardCache.clear();
  dashboardInFlight.clear();
}

export async function getDashboardData(year, month, { force = false, signal } = {}) {
  if (signal?.aborted) throw createAbortError();
  const key = `${year}-${month}`;

  if (force) {
    dashboardCache.delete(key);
    dashboardInFlight.delete(key);
  } else {
    const cached = dashboardCache.get(key);
    if (cached && Date.now() - cached.ts < DASHBOARD_CACHE_TTL_MS) {
      return cached.data;
    }
    const inFlight = dashboardInFlight.get(key);
    if (inFlight) {
      return withAbortSignal(inFlight, signal);
    }
  }

  const fetchPromise = (async () => {
    const res = await fetch(`/api/dashboard?year=${encodeURIComponent(year)}&month=${encodeURIComponent(month)}`, {
      cache: 'no-store',
    });
    if (!res.ok) {
      let message = `HTTP ${res.status}`;
      try {
        const body = await res.json();
        message = body.detail || body.message || message;
      } catch {}
      throw new Error(message);
    }
    const data = await res.json();
    dashboardCache.set(key, { data, ts: Date.now() });
    return data;
  })();

  dashboardInFlight.set(key, fetchPromise);
  fetchPromise.finally(() => {
    if (dashboardInFlight.get(key) === fetchPromise) {
      dashboardInFlight.delete(key);
    }
  });

  return withAbortSignal(fetchPromise, signal);
}
