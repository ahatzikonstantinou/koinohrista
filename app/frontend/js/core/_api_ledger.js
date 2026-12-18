import { apiDelete, apiGet, apiPatch, apiPost } from "./_api_http.js";

/* --------------------------------------------------------------------------
   Ledger, Common Charges, Payments & Reports Endpoint Helpers
   (aligned with app/routers/{expenses,common_charges,payments,reports}.py)
   -------------------------------------------------------------------------- */

export function fetchExpenses(
  { buildingUuid, year = null, month = null, scope = null, dateFrom = null, dateTo = null, filter = null } = {},
  options = {},
) {
  return apiGet(
    "/api/v2/expenses",
    { building_uuid: buildingUuid, year, month, scope, date_from: dateFrom, date_to: dateTo, filter },
    options,
  );
}

export function createExpense(payload, options = {}) {
  return apiPost("/api/v2/expenses", payload, options);
}

export function createRecurringExpenses(payload, options = {}) {
  return apiPost("/api/v2/expenses/recurring", payload, options);
}

export function updateExpense(expenseUuid, payload, options = {}) {
  return apiPatch(`/api/v2/expenses/${encodeURIComponent(expenseUuid)}`, payload, options);
}

export function deleteExpense(expenseUuid, options = {}) {
  return apiDelete(`/api/v2/expenses/${encodeURIComponent(expenseUuid)}`, options);
}

export function splitExpense(expenseUuid, payload, options = {}) {
  return apiPost(`/api/v2/expenses/${encodeURIComponent(expenseUuid)}/split`, payload, options);
}

export function uploadExpenseReceipt(expenseUuid, formData, options = {}) {
  return apiPost(`/api/v2/expenses/${encodeURIComponent(expenseUuid)}/receipt`, formData, options);
}

export function getExpenseReceiptUrl(expenseUuid) {
  return `/api/v2/expenses/${encodeURIComponent(expenseUuid)}/receipt`;
}

export function fetchCommonCharges({ buildingUuid, year = null, month = null } = {}, options = {}) {
  return apiGet("/api/v2/common-charges", { building_uuid: buildingUuid, year, month }, options);
}

export function calculateCommonCharges(payload, options = {}) {
  return apiPost("/api/v2/common-charges/calculate", payload, options);
}

export function issueCommonChargesStatement(statementUuid, payload = {}, options = {}) {
  return apiPost(`/api/v2/common-charges/${encodeURIComponent(statementUuid)}/issue`, payload, options);
}

export function recalculateCommonChargesAdjustment(payload, options = {}) {
  return apiPost("/api/v2/common-charges/recalculate-adjustment", payload, options);
}

export function manualCommonChargesAdjustment(payload, options = {}) {
  return apiPost("/api/v2/common-charges/manual-adjustment", payload, options);
}

export function fetchPayments(
  { buildingUuid, year = null, month = null, scope = null, dateFrom = null, dateTo = null, verificationStatus = null } = {},
  options = {},
) {
  return apiGet(
    "/api/v2/payments",
    {
      building_uuid: buildingUuid,
      year,
      month,
      scope,
      date_from: dateFrom,
      date_to: dateTo,
      verification_status: verificationStatus,
    },
    options,
  );
}

export function createPayment(payload, options = {}) {
  return apiPost("/api/v2/payments", payload, {
    ...options,
    idempotencyKey: options.idempotencyKey ?? true,
  });
}

export function verifyPayment(paymentUuid, payload = {}, options = {}) {
  return apiPost(`/api/v2/payments/${encodeURIComponent(paymentUuid)}/verify`, payload, options);
}

export function rejectPayment(paymentUuid, reason = null, options = {}) {
  return apiPost(
    `/api/v2/payments/${encodeURIComponent(paymentUuid)}/reject`,
    reason ? { reason } : {},
    options,
  );
}

export function getPaymentReceiptPdfUrl(paymentUuid) {
  return `/api/v2/payments/${encodeURIComponent(paymentUuid)}/pdf/receipt`;
}

export function fetchReportSummary(
  { buildingUuid, year = null, month = null, scope = "period" } = {},
  options = {},
) {
  return apiGet(
    "/api/v2/reports/summary",
    { building_uuid: buildingUuid, year, month, scope },
    options,
  );
}
