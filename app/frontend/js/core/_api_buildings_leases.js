/**
 * Koinohrista v2 — Buildings, Allocation Profiles, Apartments, Owners,
 * Heating Oil & Leases HTTP API wrappers.
 * Re-exported from `./api.js`.
 */

import { apiDelete, apiGet, apiPatch, apiPost } from "./_api_http.js";

// ---------------------------------------------------------------------------
// Buildings, Allocation Profiles, Apartments, Owners & Heating Oil CRUD
// ---------------------------------------------------------------------------

export function fetchBuildingDetail(buildingUuid = null, options = {}) {
  const path = buildingUuid
    ? `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/detail`
    : "/api/v2/buildings/detail";
  return apiGet(path, {}, options);
}

export function createBuilding(payload, options = {}) {
  return apiPost("/api/v2/buildings", payload, options);
}

export function previewBuildingJurisdiction(payload, options = {}) {
  return apiPost("/api/v2/buildings/jurisdiction/preview", payload, options);
}

export function updateBuilding(buildingUuid, payload, options = {}) {
  return apiPatch(`/api/v2/buildings/${encodeURIComponent(buildingUuid)}`, payload, options);
}

export function createAllocationProfile(buildingUuid, payload, options = {}) {
  return apiPost(`/api/v2/buildings/${encodeURIComponent(buildingUuid)}/allocation-profiles`, payload, options);
}

export function updateAllocationProfile(buildingUuid, profileUuid, payload, options = {}) {
  return apiPatch(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/allocation-profiles/${encodeURIComponent(profileUuid)}`,
    payload,
    options,
  );
}

export function deleteAllocationProfile(buildingUuid, profileUuid, options = {}) {
  return apiDelete(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/allocation-profiles/${encodeURIComponent(profileUuid)}`,
    options,
  );
}

export function fetchProfileSubmeters(buildingUuid, profileUuid, options = {}) {
  return apiGet(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/allocation-profiles/${encodeURIComponent(profileUuid)}/submeters`,
    {},
    options,
  );
}

export function createProfileSubmeter(buildingUuid, profileUuid, payload, options = {}) {
  return apiPost(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/allocation-profiles/${encodeURIComponent(profileUuid)}/submeters`,
    payload,
    options,
  );
}

export function updateProfileSubmeter(buildingUuid, profileUuid, submeterUuid, payload, options = {}) {
  return apiPatch(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/allocation-profiles/${encodeURIComponent(profileUuid)}/submeters/${encodeURIComponent(submeterUuid)}`,
    payload,
    options,
  );
}

export function createApartment(buildingUuid, payload, options = {}) {
  return apiPost(`/api/v2/buildings/${encodeURIComponent(buildingUuid)}/apartments`, payload, options);
}

export function updateApartment(buildingUuid, apartmentUuid, payload, options = {}) {
  return apiPatch(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/apartments/${encodeURIComponent(apartmentUuid)}`,
    payload,
    options,
  );
}

export function deleteApartment(buildingUuid, apartmentUuid, options = {}) {
  return apiDelete(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/apartments/${encodeURIComponent(apartmentUuid)}`,
    options,
  );
}

export function fetchApartmentOwners(buildingUuid, apartmentUuid, options = {}) {
  return apiGet(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/apartments/${encodeURIComponent(apartmentUuid)}/owners`,
    {},
    options,
  );
}

export function createApartmentOwner(buildingUuid, apartmentUuid, payload, options = {}) {
  return apiPost(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/apartments/${encodeURIComponent(apartmentUuid)}/owners`,
    payload,
    options,
  );
}

export function updateApartmentOwner(buildingUuid, apartmentUuid, ownerUuid, payload, options = {}) {
  return apiPatch(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/apartments/${encodeURIComponent(apartmentUuid)}/owners/${encodeURIComponent(ownerUuid)}`,
    payload,
    options,
  );
}

export function deleteApartmentOwner(buildingUuid, apartmentUuid, ownerUuid, options = {}) {
  return apiDelete(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/apartments/${encodeURIComponent(apartmentUuid)}/owners/${encodeURIComponent(ownerUuid)}`,
    options,
  );
}

export function createOilPurchase(buildingUuid, payload, options = {}) {
  return apiPost(`/api/v2/buildings/${encodeURIComponent(buildingUuid)}/oil-purchases`, payload, options);
}

export function updateOilPurchase(buildingUuid, purchaseUuid, payload, options = {}) {
  return apiPatch(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/oil-purchases/${encodeURIComponent(purchaseUuid)}`,
    payload,
    options,
  );
}

export function deleteOilPurchase(buildingUuid, purchaseUuid, options = {}) {
  return apiDelete(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/oil-purchases/${encodeURIComponent(purchaseUuid)}`,
    options,
  );
}

export function createOilBalance(buildingUuid, payload, options = {}) {
  return apiPost(`/api/v2/buildings/${encodeURIComponent(buildingUuid)}/oil-balances`, payload, options);
}

export function updateOilBalance(buildingUuid, balanceUuid, payload, options = {}) {
  return apiPatch(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/oil-balances/${encodeURIComponent(balanceUuid)}`,
    payload,
    options,
  );
}

export function deleteOilBalance(buildingUuid, balanceUuid, options = {}) {
  return apiDelete(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/oil-balances/${encodeURIComponent(balanceUuid)}`,
    options,
  );
}

// ---------------------------------------------------------------------------
// Oil Tank Move-In / Move-Out Settlements & Building Reserve Fund
// ---------------------------------------------------------------------------

export function previewMoveInOilSettlement(buildingUuid, payload, options = {}) {
  return apiPost(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/oil-settlements/move-in/preview`,
    payload,
    options,
  );
}

export function confirmMoveInOilSettlement(buildingUuid, payload, options = {}) {
  return apiPost(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/oil-settlements/move-in`,
    payload,
    { ...options, idempotencyKey: options.idempotencyKey ?? true },
  );
}

export function previewMoveOutOilSettlement(buildingUuid, payload, options = {}) {
  return apiPost(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/oil-settlements/move-out/preview`,
    payload,
    options,
  );
}

export function confirmMoveOutOilSettlement(buildingUuid, payload, options = {}) {
  return apiPost(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/oil-settlements/move-out`,
    payload,
    { ...options, idempotencyKey: options.idempotencyKey ?? true },
  );
}

export function fetchOilSettlements(
  buildingUuid,
  { leaseUuid = null, apartmentUuid = null, settlementType = null, status = null } = {},
  options = {},
) {
  return apiGet(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/oil-settlements`,
    {
      lease_uuid: leaseUuid,
      apartment_uuid: apartmentUuid,
      settlement_type: settlementType,
      status,
    },
    options,
  );
}

export function fetchOilSettlement(buildingUuid, settlementUuid, options = {}) {
  return apiGet(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/oil-settlements/${encodeURIComponent(settlementUuid)}`,
    {},
    options,
  );
}

export function updateOilSettlement(buildingUuid, settlementUuid, payload, options = {}) {
  return apiPatch(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/oil-settlements/${encodeURIComponent(settlementUuid)}`,
    payload,
    options,
  );
}

export function fetchReserveFundSummary(
  buildingUuid,
  { asOfDate = null, targetMinimumBalance = null } = {},
  options = {},
) {
  return apiGet(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/reserve-fund`,
    { as_of_date: asOfDate, target_minimum_balance: targetMinimumBalance },
    options,
  );
}

export function fetchReserveFundEntries(
  buildingUuid,
  { entryType = null, sourceType = null, currency = null } = {},
  options = {},
) {
  return apiGet(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/reserve-fund/entries`,
    { entry_type: entryType, source_type: sourceType, currency },
    options,
  );
}

export function createReserveFundEntry(buildingUuid, payload, options = {}) {
  return apiPost(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/reserve-fund/entries`,
    payload,
    options,
  );
}

export function updateReserveFundEntry(buildingUuid, entryUuid, payload, options = {}) {
  return apiPatch(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/reserve-fund/entries/${encodeURIComponent(entryUuid)}`,
    payload,
    options,
  );
}

export function deleteReserveFundEntry(
  buildingUuid,
  entryUuid,
  { forceManualOverride = false } = {},
  options = {},
) {
  return apiDelete(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/reserve-fund/entries/${encodeURIComponent(entryUuid)}`,
    {
      ...options,
      params: {
        ...(options.params || {}),
        force_manual_override: forceManualOverride ? "true" : undefined,
      },
    },
  );
}

export function fetchBuildingTasks(buildingUuid, { status = null } = {}, options = {}) {
  return apiGet(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/tasks`,
    { status },
    options,
  );
}

export function createBuildingTask(buildingUuid, payload, options = {}) {
  return apiPost(`/api/v2/buildings/${encodeURIComponent(buildingUuid)}/tasks`, payload, options);
}

export function updateBuildingTask(buildingUuid, taskUuid, payload, options = {}) {
  return apiPatch(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/tasks/${encodeURIComponent(taskUuid)}`,
    payload,
    options,
  );
}

export function deleteBuildingTask(buildingUuid, taskUuid, options = {}) {
  return apiDelete(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/tasks/${encodeURIComponent(taskUuid)}`,
    options,
  );
}

// ---------------------------------------------------------------------------
// Leases & Lease Payers CRUD
// ---------------------------------------------------------------------------

export function fetchLeases({ buildingUuid, apartmentUuid = null } = {}, options = {}) {
  return apiGet("/api/v2/leases", { building_uuid: buildingUuid, apartment_uuid: apartmentUuid }, options);
}

export function createLease(payload, options = {}) {
  return apiPost("/api/v2/leases", payload, options);
}

export function updateLease(leaseUuid, payload, options = {}) {
  return apiPatch(`/api/v2/leases/${encodeURIComponent(leaseUuid)}`, payload, options);
}

export function renewLease(leaseUuid, payload, options = {}) {
  return apiPost(`/api/v2/leases/${encodeURIComponent(leaseUuid)}/renew`, payload, options);
}

export function previewLeaseSettlement(leaseUuid, payload, options = {}) {
  return apiPost(`/api/v2/leases/${encodeURIComponent(leaseUuid)}/settlement/preview`, payload, options);
}

export function recordLeaseDepositReceipt(leaseUuid, payload, options = {}) {
  return apiPost(`/api/v2/leases/${encodeURIComponent(leaseUuid)}/deposit/receipts`, payload, options);
}

export function terminateLease(leaseUuid, payload, options = {}) {
  return apiPost(`/api/v2/leases/${encodeURIComponent(leaseUuid)}/terminate`, payload, options);
}

export function createLeasePayer(leaseUuid, payload, options = {}) {
  return apiPost(`/api/v2/leases/${encodeURIComponent(leaseUuid)}/payers`, payload, options);
}

export function updateLeasePayer(leaseUuid, payerUuid, payload, options = {}) {
  return apiPatch(
    `/api/v2/leases/${encodeURIComponent(leaseUuid)}/payers/${encodeURIComponent(payerUuid)}`,
    payload,
    options,
  );
}

export function deleteLeasePayer(leaseUuid, payerUuid, options = {}) {
  return apiDelete(
    `/api/v2/leases/${encodeURIComponent(leaseUuid)}/payers/${encodeURIComponent(payerUuid)}`,
    options,
  );
}
