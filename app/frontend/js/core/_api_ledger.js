import { apiDelete, apiGet, apiPatch, apiPost } from "./_api_http.js";

/* --------------------------------------------------------------------------
   Ledger, Common Charges, Advances, Payments & Reports Endpoint Helpers
   (aligned with app/routers/{expenses,common_charges,payments,reports,ui}.py)
   -------------------------------------------------------------------------- */

export function fetchExpenses(
  {
    buildingUuid, year = null, month = null, scope = null, dateFrom = null, dateTo = null,
    filter = null, collectionMode = null, status = null,
  } = {},
  options = {},
) {
  return apiGet(
    "/api/v2/expenses",
    {
      building_uuid: buildingUuid,
      year,
      month,
      scope,
      date_from: dateFrom,
      date_to: dateTo,
      filter,
      collection_mode: collectionMode,
      status,
    },
    options,
  );
}

export function previewMeteredExpense(payload, options = {}) {
  return apiPost("/api/v2/expenses/metered/preview", payload, options);
}

export function issueMeteredExpense(payload, options = {}) {
  return apiPost("/api/v2/expenses/metered/issue", payload, options);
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

export function issueExpense(expenseUuid, options = {}) {
  return apiPost(`/api/v2/expenses/${encodeURIComponent(expenseUuid)}/issue`, {}, options);
}

export function correctMeteredExpense(expenseUuid, payload, options = {}) {
  return apiPost(`/api/v2/expenses/${encodeURIComponent(expenseUuid)}/correct`, payload, options);
}

export function fetchProviderPayments(expenseUuid, options = {}) {
  return apiGet(`/api/v2/expenses/${encodeURIComponent(expenseUuid)}/provider-payments`, {}, options);
}

export function recordProviderPayment(expenseUuid, payload, options = {}) {
  return apiPost(`/api/v2/expenses/${encodeURIComponent(expenseUuid)}/provider-payments`, payload, {
    ...options,
    idempotencyKey: options.idempotencyKey ?? true,
  });
}

export function reverseProviderPayment(expenseUuid, providerPaymentUuid, payload, options = {}) {
  return apiPost(
    `/api/v2/expenses/${encodeURIComponent(expenseUuid)}/provider-payments/${encodeURIComponent(providerPaymentUuid)}/reverse`,
    payload,
    {
      ...options,
      idempotencyKey: options.idempotencyKey ?? true,
    },
  );
}

export function fetchAdvanceRequests({ buildingUuid, status = null } = {}, options = {}) {
  return apiGet("/api/v2/expenses/advances", { building_uuid: buildingUuid, status }, options);
}

export function fetchAdvanceRequest(advanceUuid, options = {}) {
  return apiGet(`/api/v2/expenses/advances/${encodeURIComponent(advanceUuid)}`, {}, options);
}

export function createAdvanceRequest(payload, options = {}) {
  return apiPost("/api/v2/expenses/advances", payload, {
    ...options,
    idempotencyKey: options.idempotencyKey ?? true,
  });
}

export function updateAdvanceRequest(advanceUuid, payload, options = {}) {
  return apiPatch(`/api/v2/expenses/advances/${encodeURIComponent(advanceUuid)}`, payload, options);
}

export function deleteAdvanceRequest(advanceUuid, options = {}) {
  return apiDelete(`/api/v2/expenses/advances/${encodeURIComponent(advanceUuid)}`, options);
}

export function issueAdvanceRequest(advanceUuid, payload = {}, options = {}) {
  return apiPost(`/api/v2/expenses/advances/${encodeURIComponent(advanceUuid)}/issue`, payload, options);
}

export function recordAdvanceCollection(advanceUuid, payload, options = {}) {
  return apiPost(`/api/v2/expenses/advances/${encodeURIComponent(advanceUuid)}/collections`, payload, {
    ...options,
    idempotencyKey: options.idempotencyKey ?? true,
  });
}

export function recordAdvancePurchase(advanceUuid, payload, options = {}) {
  return apiPost(`/api/v2/expenses/advances/${encodeURIComponent(advanceUuid)}/purchase`, payload, {
    ...options,
    idempotencyKey: options.idempotencyKey ?? true,
  });
}

export function previewAdvanceSettlement(advanceUuid, payload, options = {}) {
  return apiPost(`/api/v2/expenses/advances/${encodeURIComponent(advanceUuid)}/settle/preview`, payload, options);
}

export function settleAdvanceRequest(advanceUuid, payload, options = {}) {
  return apiPost(`/api/v2/expenses/advances/${encodeURIComponent(advanceUuid)}/settle`, payload, {
    ...options,
    idempotencyKey: options.idempotencyKey ?? true,
  });
}

export function cancelAdvanceRequest(advanceUuid, payload, options = {}) {
  return apiPost(`/api/v2/expenses/advances/${encodeURIComponent(advanceUuid)}/cancel`, payload, options);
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

export function reissueCommonChargesStatement(statementUuid, options = {}) {
  return apiPost(`/api/v2/common-charges/statements/${encodeURIComponent(statementUuid)}/reissue`, {}, options);
}

export function recalculateCommonChargesAdjustment(payload, options = {}) {
  return apiPost("/api/v2/common-charges/recalculate-adjustment", payload, options);
}

export function manualCommonChargesAdjustment(payload, options = {}) {
  return apiPost("/api/v2/common-charges/manual-adjustment", payload, options);
}

export function fetchPayments(
  {
    buildingUuid, apartmentUuid = null, leasePayerUuid = null, unitOwnerUuid = null,
    paymentDomain = null, year = null, month = null, scope = null,
    dateFrom = null, dateTo = null, billingYear = null, billingMonth = null, verificationStatus = null,
  } = {},
  options = {},
) {
  return apiGet(
    "/api/v2/payments",
    {
      building_uuid: buildingUuid,
      apartment_uuid: apartmentUuid,
      lease_payer_uuid: leasePayerUuid,
      unit_owner_uuid: unitOwnerUuid,
      payment_domain: paymentDomain,
      year,
      month,
      scope,
      date_from: dateFrom,
      date_to: dateTo,
      billing_year: billingYear,
      billing_month: billingMonth,
      verification_status: verificationStatus,
    },
    options,
  );
}

export function fetchUiPayments(
  {
    buildingUuid, apartmentUuid = null, leasePayerUuid = null, unitOwnerUuid = null,
    paymentDomain = null, uncollectedKind = null, year = null, month = null, scope = null,
    dateFrom = null, dateTo = null, billingYear = null, billingMonth = null, verificationStatus = null,
  } = {},
  options = {},
) {
  return apiGet(
    "/api/v2/ui/payments",
    {
      building_uuid: buildingUuid,
      apartment_uuid: apartmentUuid,
      lease_payer_uuid: leasePayerUuid,
      unit_owner_uuid: unitOwnerUuid,
      payment_domain: paymentDomain,
      uncollected_kind: uncollectedKind,
      year,
      month,
      scope,
      date_from: dateFrom,
      date_to: dateTo,
      billing_year: billingYear,
      billing_month: billingMonth,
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

export function rejectPayment(paymentUuid, reason, options = {}) {
  return apiPost(`/api/v2/payments/${encodeURIComponent(paymentUuid)}/reject`, { reason }, options);
}

export function reversePayment(paymentUuid, reason, options = {}) {
  return apiPost(`/api/v2/payments/${encodeURIComponent(paymentUuid)}/reverse`, { reason }, options);
}

export function fetchCreditSourceSummary(creditSourceUuid, options = {}) {
  return apiGet(`/api/v2/payments/credits/sources/${encodeURIComponent(creditSourceUuid)}`, {}, options);
}

export function applyCredit(payload, options = {}) {
  return apiPost("/api/v2/payments/credits/apply", payload, {
    ...options,
    idempotencyKey: options.idempotencyKey ?? true,
  });
}

export function refundCredit(payload, options = {}) {
  return apiPost("/api/v2/payments/credits/refund", payload, {
    ...options,
    idempotencyKey: options.idempotencyKey ?? true,
  });
}

export function reverseCreditSource(creditSourceUuid, payload, options = {}) {
  return apiPost(
    `/api/v2/payments/credits/sources/${encodeURIComponent(creditSourceUuid)}/reverse`,
    payload,
    {
      ...options,
      idempotencyKey: options.idempotencyKey ?? true,
    },
  );
}

export function reverseCreditEntry(creditEntryUuid, payload, options = {}) {
  return apiPost(
    `/api/v2/payments/credits/entries/${encodeURIComponent(creditEntryUuid)}/reverse`,
    payload,
    {
      ...options,
      idempotencyKey: options.idempotencyKey ?? true,
    },
  );
}

export function fetchInterSiloSettlements({ buildingUuid = null, cashStatus = null } = {}, options = {}) {
  return apiGet(
    "/api/v2/payments/inter-silo-settlements",
    { building_uuid: buildingUuid, cash_status: cashStatus },
    options,
  );
}

export function createInterSiloSettlement(payload, options = {}) {
  return apiPost("/api/v2/payments/inter-silo-settlements", payload, {
    ...options,
    idempotencyKey: options.idempotencyKey ?? true,
  });
}

export function settleInterSiloCash(settlementUuid, payload, options = {}) {
  return apiPost(
    `/api/v2/payments/inter-silo-settlements/${encodeURIComponent(settlementUuid)}/cash`,
    payload,
    {
      ...options,
      idempotencyKey: options.idempotencyKey ?? true,
    },
  );
}

export function reverseInterSiloSettlement(settlementUuid, payload, options = {}) {
  return apiPost(
    `/api/v2/payments/inter-silo-settlements/${encodeURIComponent(settlementUuid)}/reverse`,
    payload,
    {
      ...options,
      idempotencyKey: options.idempotencyKey ?? true,
    },
  );
}

export function getPaymentReceiptPdfUrl(paymentUuid) {
  return `/api/v2/payments/${encodeURIComponent(paymentUuid)}/pdf/receipt`;
}

export function fetchReportSummary(
  { buildingUuid, year = null, month = null, scope = "period" } = {},
  options = {},
) {
  return apiGet("/api/v2/reports/summary", { building_uuid: buildingUuid, year, month, scope }, options);
}

export function updatePayment(paymentUuid, payload, options = {}) {
  return apiPatch(`/api/v2/payments/${encodeURIComponent(paymentUuid)}`, payload, options);
}

export function deletePayment(paymentUuid, options = {}) {
  return apiDelete(`/api/v2/payments/${encodeURIComponent(paymentUuid)}`, options);
}

export function deletePaymentAllocation(paymentUuid, allocationUuid, options = {}) {
  return apiDelete(
    `/api/v2/payments/${encodeURIComponent(paymentUuid)}/allocations/${encodeURIComponent(allocationUuid)}`,
    options,
  );
}
