import { apiDelete, apiGet, apiPatch, apiPost, apiRequest, ApiError, generateIdempotencyKey, setUnauthorizedHandler, mapHttpErrorToMessage, withButtonLock } from "./_api_http.js";
export { apiDelete, apiGet, apiPatch, apiPost, apiRequest, ApiError, generateIdempotencyKey, setUnauthorizedHandler, mapHttpErrorToMessage, withButtonLock };

/* --------------------------------------------------------------------------
   Domain Endpoint Helpers (aligned with app/routers/auth.py & ui.py)
   -------------------------------------------------------------------------- */

export function login(credentials, options = {}) {
  return apiPost("/api/v2/auth/login", credentials, { ...options, skipAuthEvent: true });
}

export function logout(options = {}) {
  return apiPost("/api/v2/auth/logout", undefined, { ...options, skipAuthEvent: true });
}

export function fetchUiContext({ buildingUuid = null, screen = "units" } = {}, options = {}) {
  return apiGet("/api/v2/ui/context", { building_uuid: buildingUuid, screen }, options);
}

export function fetchDashboard({ buildingUuid, year = null, month = null }, options = {}) {
  return apiGet("/api/v2/ui/dashboard", { building_uuid: buildingUuid, year, month }, options);
}

export function fetchUnits({ buildingUuid, year = null, month = null, sort = "default", overdueOnly = false }, options = {}) {
  return apiGet(
    "/api/v2/ui/units",
    { building_uuid: buildingUuid, year, month, sort, overdue_only: overdueOnly ? "true" : undefined },
    options,
  );
}

export function fetchUnitCard(apartmentUuid, { year = null, month = null } = {}, options = {}) {
  return apiGet(`/api/v2/ui/units/${encodeURIComponent(apartmentUuid)}`, { year, month }, options);
}

function unitPath({ building_uuid, apartment_uuid }, resource) {
  return `/api/v2/buildings/${encodeURIComponent(building_uuid)}/apartments/${encodeURIComponent(apartment_uuid)}/${resource}`;
}

export function fetchUnitOccupancy(card, options = {}) {
  return apiGet(unitPath(card, "occupancy"), {}, options);
}

export function saveUnitOccupancy(card, periodUuid, payload, options = {}) {
  const path = unitPath(card, "occupancy");
  return periodUuid
    ? apiPatch(`${path}/${encodeURIComponent(periodUuid)}`, payload, options)
    : apiPost(path, payload, options);
}

export function issueUnitJoinCode(card, payload, options = {}) {
  return apiPost(unitPath(card, "join-codes"), payload, options);
}

export function redeemUnitJoinCode(code, options = {}) {
  return apiPost("/api/v2/buildings/join-by-code", { code }, options);
}

export function discoverBuildingAddress(payload, options = {}) {
  return apiPost("/api/v2/buildings/address-discovery", payload, options);
}

export function requestBuildingLink(payload, options = {}) {
  return apiPost("/api/v2/buildings/link-requests", payload, options);
}

export function recordTenantExpenseOffset(payload, options = {}) {
  return apiPost("/api/v2/expenses/tenant-rent-offset", payload, options);
}

export function fetchTenantPortal({ buildingUuid = null, leaseUuid = null, year = null, month = null } = {}, options = {}) {
  return apiGet("/api/v2/ui/portal/tenant", { building_uuid: buildingUuid, lease_uuid: leaseUuid, year, month }, options);
}

export function previewTenantPaymentInstructions(query, options = {}) {
  return apiGet("/api/v2/ui/portal/tenant/payment-instructions", query, options);
}

export function switchWorkspace({ targetRole, buildingUuid = null, screen = "units" }, options = {}) {
  return apiPost("/api/v2/ui/workspace/switch", { target_role: targetRole, building_uuid: buildingUuid, screen }, options);
}

export function updateActiveRoles(activeRoles, options = {}) {
  return apiRequest("/api/v2/auth/active-roles", {
    ...options,
    method: "PUT",
    body: { active_roles: activeRoles },
  });
}

export function patchUiPreferences(payload, options = {}) {
  return apiPatch("/api/v2/ui/preferences", payload, options);
}

export function previewHeatingOilWhatIf(payload, options = {}) {
  return apiPost("/api/v2/ui/heating-oil/what-if", payload, options);
}

export function recordQuickPayment(payload, options = {}) {
  return apiPost("/api/v2/ui/payments/quick", payload, { ...options, idempotencyKey: options.idempotencyKey ?? true });
}

export function fetchIngestionContext({ buildingUuid, apartmentUuid = null, year = null, month = null }, options = {}) {
  return apiGet("/api/v2/ingestion/context", { building_uuid: buildingUuid, apartment_uuid: apartmentUuid, year, month }, options);
}

export function uploadIngestionBill(formData, options = {}) {
  return apiPost("/api/v2/ingestion/upload", formData, options);
}

export function fetchPendingIngestionJobs({ buildingUuid = null, apartmentUuid = null, sourceType = null, limit = 100 } = {}, options = {}) {
  return apiGet("/api/v2/ingestion/pending", { building_uuid: buildingUuid, apartment_uuid: apartmentUuid, source_type: sourceType, limit }, options);
}

export function confirmIngestionJob(jobId, payload, options = {}) {
  return apiPost(`/api/v2/ingestion/${encodeURIComponent(jobId)}/confirm`, payload, options);
}

export function discardIngestionJob(jobId, reason = null, options = {}) {
  return apiPost(`/api/v2/ingestion/${encodeURIComponent(jobId)}/discard`, reason ? { reason } : {}, options);
}

export function fetchBillConnectors({ buildingId = null, countryCode = null } = {}, options = {}) {
  return apiGet("/api/v2/ingestion/connectors", { building_id: buildingId, country_code: countryCode }, options);
}

export function fetchSupplyAccounts({ buildingId = null, apartmentId = null, providerCode = null, pollingEnabled = null } = {}, options = {}) {
  return apiGet("/api/v2/ingestion/supply-accounts", { building_id: buildingId, apartment_id: apartmentId, provider_code: providerCode, polling_enabled: pollingEnabled }, options);
}

export function createSupplyAccount(payload, options = {}) {
  return apiPost("/api/v2/ingestion/supply-accounts", payload, options);
}

export function updateSupplyAccount(accountUuid, payload, options = {}) {
  return apiPatch(`/api/v2/ingestion/supply-accounts/${encodeURIComponent(accountUuid)}`, payload, options);
}

export function deleteSupplyAccount(accountUuid, options = {}) {
  return apiDelete(`/api/v2/ingestion/supply-accounts/${encodeURIComponent(accountUuid)}`, options);
}

export function syncSupplyAccount(accountUuid, options = {}) {
  return apiPost(`/api/v2/ingestion/supply-accounts/${encodeURIComponent(accountUuid)}/sync`, {}, options);
}

export function unpauseSupplyAccount(accountUuid, options = {}) {
  return apiPost(`/api/v2/ingestion/supply-accounts/${encodeURIComponent(accountUuid)}/unpause`, {}, options);
}

export {
  confirmMoveInOilSettlement,
  confirmMoveOutOilSettlement,
  createReserveFundEntry,
  deleteReserveFundEntry,
  fetchOilSettlement,
  fetchOilSettlements,
  fetchReserveFundEntries,
  fetchReserveFundSummary,
  previewMoveInOilSettlement,
  previewMoveOutOilSettlement,
  updateOilSettlement,
  updateReserveFundEntry,
} from "./_api_buildings_leases.js";
export * from "./_api_buildings_leases.js";
export * from "./_api_ledger.js";
export * from "./_api_onboarding_settings.js";
export * from "./_api_rent.js";
