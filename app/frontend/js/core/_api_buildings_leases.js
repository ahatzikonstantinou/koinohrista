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

export function terminateLease(leaseUuid, payload = {}, options = {}) {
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
