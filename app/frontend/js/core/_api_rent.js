import { apiGet, apiPost, apiRequest } from "./_api_http.js";

function paymentProfilesPath(targetUuid, rentOnly) {
  const path = `/api/v2/payment-profiles/${encodeURIComponent(targetUuid)}`;
  return rentOnly ? `${path}?rent_only=true` : path;
}

export function fetchPaymentProfiles(targetUuid, { rentOnly = false, ...options } = {}) {
  return apiGet(paymentProfilesPath(targetUuid, rentOnly), {}, options);
}

export function savePaymentProfiles(targetUuid, payload, { rentOnly = false, ...options } = {}) {
  return apiRequest(paymentProfilesPath(targetUuid, rentOnly), { ...options, method: "PUT", body: payload });
}

export function fetchRentTabOverview(
  { buildingUuid, apartmentUuid = null, windowStart = null, windowEnd = null } = {}, options = {},
) {
  return apiGet(
    `/api/v2/buildings/${encodeURIComponent(buildingUuid)}/rent-tab`,
    { apartment_uuid: apartmentUuid, window_start: windowStart, window_end: windowEnd }, options,
  );
}

export function fetchRentCharges(
  { leaseUuid, windowStart = null, windowEnd = null } = {}, options = {},
) {
  return apiGet(
    `/api/v2/leases/${encodeURIComponent(leaseUuid)}/rent-charges`,
    { window_start: windowStart, window_end: windowEnd }, options,
  );
}

export function generateRentCharges(leaseUuid, payload = {}, options = {}) {
  return apiPost(
    `/api/v2/leases/${encodeURIComponent(leaseUuid)}/rent-charges/generate`, payload, options,
  );
}

export function previewRentBackfill(leaseUuid, payload = {}, options = {}) {
  return apiPost(
    `/api/v2/leases/${encodeURIComponent(leaseUuid)}/backfill/preview`, payload, options,
  );
}

export function commitRentBackfill(leaseUuid, payload = {}, options = {}) {
  return apiPost(
    `/api/v2/leases/${encodeURIComponent(leaseUuid)}/backfill/commit`, payload,
    { ...options, idempotencyKey: options.idempotencyKey ?? true },
  );
}

export function runRentBilling(payload = {}, options = {}) {
  return apiPost("/api/v2/rent-billing/run", payload, options);
}

export function fetchRentBillingStatus({ organizationUuid = null } = {}, options = {}) {
  return apiGet("/api/v2/rent-billing/status", { organization_uuid: organizationUuid }, options);
}

export function fetchRentReviews(leaseUuid, options = {}) {
  return apiGet(
    `/api/v2/leases/${encodeURIComponent(leaseUuid)}/rent-reviews`, {}, options,
  );
}

export function decideRentReview(leaseUuid, reviewUuid, payload, options = {}) {
  return apiPost(
    `/api/v2/leases/${encodeURIComponent(leaseUuid)}/rent-reviews/${encodeURIComponent(reviewUuid)}/decision`,
    payload, options,
  );
}

const indicatorPath = "/api/v2/rent-billing/indicators";

export function fetchRentIndicators({ referencePeriod = null } = {}, options = {}) {
  return apiGet(indicatorPath, { reference_period: referencePeriod }, options);
}

export function refreshRentIndicators(payload, options = {}) {
  return apiPost(`${indicatorPath}/refresh`, payload, options);
}

export function importRentIndicatorDocument(
  { countryCode, profileCode, referencePeriod, sourceUrl, file }, options = {},
) {
  const form = new FormData();
  form.append("country_code", countryCode);
  form.append("profile_code", profileCode);
  form.append("reference_period", referencePeriod);
  form.append("source_url", sourceUrl);
  form.append("file", file);
  return apiPost(`${indicatorPath}/import`, form, options);
}

export function submitRentIndicatorValue(payload, options = {}) {
  return apiPost(`${indicatorPath}/manual`, payload, options);
}

export function fetchRentIndicatorValue(candidateUuid, options = {}) {
  return apiGet(`${indicatorPath}/manual/${encodeURIComponent(candidateUuid)}`, {}, options);
}

export function validateRentIndicatorValue(candidateUuid, payload, options = {}) {
  return apiPost(`${indicatorPath}/manual/${encodeURIComponent(candidateUuid)}/validate`, payload, options);
}
