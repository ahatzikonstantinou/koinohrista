/* --------------------------------------------------------------------------
   API wrappers: Onboarding, Data I/O, Settings & Templates, IAM Admin.
   Thin fetch wrappers over _api_http.js (no business logic).
   -------------------------------------------------------------------------- */
import { apiDelete, apiGet, apiPatch, apiPost, apiRequest } from "./_api_http.js";

const enc = encodeURIComponent;

/* ---- Onboarding (app/routers/_auth_onboarding.py) ---- */

export function fetchSetupStatus(options = {}) {
  return apiGet("/api/v2/auth/setup-status", null, { ...options, skipAuthEvent: true });
}

export function submitFirstRunSetup(payload, options = {}) {
  return apiPost("/api/v2/auth/first-run-setup", payload, { ...options, skipAuthEvent: true });
}

export function submitSelfRegister(payload, options = {}) {
  return apiPost("/api/v2/auth/register", payload, { ...options, skipAuthEvent: true });
}

export function claimInvite(payload, options = {}) {
  return apiPost("/api/v2/auth/claim-invite", payload, { ...options, skipAuthEvent: true });
}

export function upgradeMagicLink(payload, options = {}) {
  return apiPost("/api/v2/auth/upgrade-magic-link", payload, options);
}

/* ---- Data I/O (app/routers/data_io.py) ---- */

export function fetchWorkbookOptions(buildingUuid, options = {}) {
  return apiGet("/api/v2/data-exchange/options", { building_uuid: buildingUuid }, options);
}

function withQuery(path, params) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params || {})) {
    if (value === null || value === undefined || value === "") continue;
    if (Array.isArray(value)) value.forEach((item) => search.append(key, String(item)));
    else search.set(key, String(value));
  }
  const qs = search.toString();
  return qs ? `${path}?${qs}` : path;
}

export function buildExportXlsxUrl({ theme = null, buildingUuid = null, apartmentUuid = null, leaseUuid = null, sections = null, year = null, month = null, includeInactive = true, lang = null } = {}) {
  return withQuery("/api/v2/export/xlsx", {
    theme,
    building_uuid: buildingUuid,
    apartment_uuid: apartmentUuid,
    lease_uuid: leaseUuid,
    sections,
    year,
    month,
    include_inactive: includeInactive,
    lang,
  });
}

export function buildDoorbellsPdfUrl(buildingUuid, { lang = "el", format = "pdf" } = {}) {
  return withQuery(`/api/v2/buildings/${enc(buildingUuid)}/pdf/doorbells`, { lang, format });
}

/** Preview includes the optional create_owner_users setting. */
export function previewImportWorkbook(formData, options = {}) {
  return apiPost("/api/v2/import/preview", formData, options);
}

export function commitImportWorkbook({
  previewToken, mode = "standard", importStrategy = "append_upsert", buildingUuid = null,
  createOwnerUsers = false, defaultBuildingAddress = null, totpCode = null, currentPassword = null,
} = {}, options = {}) {
  return apiPost("/api/v2/import/commit", {
    preview_token: previewToken,
    mode,
    import_strategy: importStrategy,
    building_uuid: buildingUuid,
    create_owner_users: createOwnerUsers,
    default_building_address: defaultBuildingAddress,
    totp_code: totpCode,
    current_password: currentPassword,
  }, options);
}

/* ---- Settings & Templates (app/routers/settings.py) ---- */

export function fetchSettingsContext(options = {}) {
  return apiGet("/api/v2/settings/context", options.params ?? null, options);
}

export function patchSettingsProfile(payload, options = {}) {
  return apiPatch("/api/v2/settings/profile", payload, options);
}

export function changeSettingsPassword(payload, options = {}) {
  return apiPost("/api/v2/settings/password", payload, options);
}

export function setupTotp(options = {}) {
  return apiPost("/api/v2/settings/2fa/setup", {}, options);
}

export function confirmTotp(payload, options = {}) {
  return apiPost("/api/v2/settings/2fa/confirm", payload, options);
}

export function disableTotp(payload, options = {}) {
  return apiPost("/api/v2/settings/2fa/disable", payload, options);
}

export function fetchTemplate(templateKey, options = {}) {
  return apiGet(`/api/v2/settings/templates/${enc(templateKey)}`, options.params ?? null, options);
}

export function saveTemplate(templateKey, payload, options = {}) {
  return apiRequest(`/api/v2/settings/templates/${enc(templateKey)}`, { ...options, method: "PUT", body: payload });
}

export function deleteTemplate(templateKey, options = {}) {
  return apiDelete(`/api/v2/settings/templates/${enc(templateKey)}`, options);
}

export function previewTemplate(templateKey, payload, options = {}) {
  return apiPost(`/api/v2/settings/templates/${enc(templateKey)}/preview`, payload, options);
}

/* ---- IAM Admin (app/routers/iam_admin.py) ---- */

export function fetchIamUsers(params = null, options = {}) {
  return apiGet("/api/v2/iam/users", params, options);
}

export function createIamUser(payload, options = {}) {
  return apiPost("/api/v2/iam/users", payload, options);
}

export function patchIamUser(userUuid, payload, options = {}) {
  return apiPatch(`/api/v2/iam/users/${enc(userUuid)}`, payload, options);
}

export function anonymizeIamUser(userUuid, options = {}) {
  return apiDelete(`/api/v2/iam/users/${enc(userUuid)}`, options);
}

export function rotateUserInvite(userUuid, options = {}) {
  return apiPost(`/api/v2/iam/users/${enc(userUuid)}/invite-rotate`, {}, options);
}

export function grantIamRole(payload, options = {}) {
  return apiPost("/api/v2/iam/roles", payload, options);
}

export function revokeIamRole(roleId, options = {}) {
  return apiDelete(`/api/v2/iam/roles/${enc(roleId)}`, options);
}

export function fetchMagicLinks(params = null, options = {}) {
  return apiGet("/api/v2/iam/magic-links", params, options);
}

export function issueMagicLink(payload, options = {}) {
  return apiPost("/api/v2/iam/magic-links", payload, options);
}

export function rotateMagicLink(linkUuid, options = {}) {
  return apiPost(`/api/v2/iam/magic-links/${enc(linkUuid)}/rotate`, {}, options);
}

export function revokeMagicLink(linkUuid, options = {}) {
  return apiPost(`/api/v2/iam/magic-links/${enc(linkUuid)}/revoke`, {}, options);
}

export function grantGracePeriod(orgUuid, payload, options = {}) {
  return apiPost(`/api/v2/iam/organizations/${enc(orgUuid)}/grant-grace-period`, payload, options);
}

/* ---- Platform Organization Management (app/routers/iam_admin.py) ---- */

export function fetchPlatformOrganizations(options = {}) {
  return apiGet("/api/v2/iam/organizations", null, options);
}

export function createPlatformOrganization(payload, options = {}) {
  return apiPost("/api/v2/iam/organizations", payload, options);
}

export function updatePlatformOrganization(orgUuid, payload, options = {}) {
  return apiPatch(`/api/v2/iam/organizations/${enc(orgUuid)}`, payload, options);
}

export function deletePlatformOrganization(orgUuid, payload, options = {}) {
  return apiRequest(
    `/api/v2/iam/organizations/${enc(orgUuid)}`,
    { ...options, method: "DELETE", body: payload },
  );
}

export function grantPlatformOrgSelfAdmin(orgUuid, options = {}) {
  return apiPost(`/api/v2/iam/organizations/${enc(orgUuid)}/grant-self-admin`, {}, options);
}

export function reactivatePlatformOrganization(orgUuid, payload, options = {}) {
  return apiPost(`/api/v2/iam/organizations/${enc(orgUuid)}/reactivate`, payload, options);
}

export function switchOrganization(organizationUuid, options = {}) {
  return apiPost(
    "/api/v2/auth/switch-organization",
    { organization_uuid: organizationUuid },
    options,
  );
}
