/**
 * Koinohrista v2 — Allocation Profiles Pure Math & Card Helpers (Vanilla ES6+).
 * Extracted from `_building_profiles_tab.js` to keep view modules <= 450 lines.
 */

import { ApiError, deleteAllocationProfile, withButtonLock } from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { createEl, setChildren, showToast } from "../core/ui_primitives.js";
import { formatDecimalDisplay } from "../utils.js";

export const DEFAULT_METHODS = ["per_mill", "per_occupant", "per_sqm", "equal", "submeter"];
export const DEFAULT_COLLECTION_MODES = ["common_charges", "standalone"];
export const TARGET_MILLS = 1000;
export const MILLS_TOLERANCE = 0.0005;

export function normalizeAllocationMethod(method) {
  if (method === "metered" || method === "submeter") {
    return "submeter";
  }
  return method || "per_mill";
}

export function isSubmeterMethod(method) {
  return normalizeAllocationMethod(method) === "submeter";
}

export function getAllowedMethods(detail) {
  const raw = Array.isArray(detail?.supported_allocation_methods)
    ? detail.supported_allocation_methods
    : DEFAULT_METHODS;
  const normalized = raw.map((m) => normalizeAllocationMethod(m));
  return Array.from(new Set(normalized.length > 0 ? normalized : DEFAULT_METHODS));
}

export function methodLabel(method) {
  const normalized = normalizeAllocationMethod(method);
  if (normalized === "submeter") {
    return t("finance_v2.submeter_label");
  }
  return t(`profiles.method_${normalized}`);
}

export function collectionModeLabel(mode) {
  return mode === "standalone"
    ? t("finance_v2.collection_mode_standalone")
    : t("finance_v2.collection_mode_monthly");
}

export function computeMeterDelta(prevVal, currVal, rollVal) {
  if (currVal === null || !Number.isFinite(currVal) || currVal < 0) {
    return null;
  }
  const prev = prevVal !== null && Number.isFinite(prevVal) ? prevVal : 0;
  if (prev < 0) {
    return null;
  }
  if (currVal >= prev) {
    return currVal - prev;
  }
  if (rollVal !== null && Number.isFinite(rollVal) && rollVal > prev) {
    return (rollVal - prev) + currVal;
  }
  return null;
}

export function computeAutoFillValues(apartments, source, normalizeTo1000) {
  const raw = apartments.map((apt) => {
    if (source === "per_sqm") {
      return Math.max(0, Number(apt.sqm || 0));
    }
    if (source === "per_occupant") {
      return Math.max(0, Number(apt.occupant_count ?? 1));
    }
    return 1;
  });
  const total = raw.reduce((acc, v) => acc + v, 0);
  if (total <= 0) {
    return raw.map(() => 0);
  }
  if (!normalizeTo1000) {
    return raw;
  }
  const scaled = raw.map((v) => (v / total) * TARGET_MILLS);
  const floors = scaled.map((v) => Math.floor(v * 100) / 100);
  const remainderCents = Math.round((TARGET_MILLS - floors.reduce((a, b) => a + b, 0)) * 100);
  const order = scaled
    .map((v, idx) => ({ idx, frac: (v * 100) - Math.floor(v * 100) }))
    .sort((a, b) => b.frac - a.frac);
  for (let i = 0; i < remainderCents; i += 1) {
    const targetIdx = order[i % order.length].idx;
    floors[targetIdx] = Number((floors[targetIdx] + 0.01).toFixed(2));
  }
  return floors;
}

export function buildProfileCard({ prof, buildingUuid, lang, canEdit, onEdit, onRefresh }) {
  const normalizedMethod = normalizeAllocationMethod(prof.allocation_method);
  const isSubmeter = normalizedMethod === "submeter";
  const isPerMill = normalizedMethod === "per_mill";
  const collectionMode = prof.default_collection_mode === "standalone" ? "standalone" : "common_charges";

  let summaryBadge;
  let subtitleText;

  if (isSubmeter) {
    const activeParticipants = (Array.isArray(prof.participants) ? prof.participants : []).filter(
      (p) => p.is_active !== false,
    );
    summaryBadge = createEl("span", {
      className: "badge badge-info num",
      text: String(activeParticipants.length),
      "aria-label": `${t("finance_v2.submeter_members_label")}: ${activeParticipants.length}`,
    });
    const memberNames = activeParticipants
      .map((p) => p.apartment_name || p.apartment_uuid)
      .filter(Boolean)
      .join(", ");
    subtitleText = memberNames
      ? `${t("finance_v2.submeter_members_label")}: ${memberNames}`
      : t("finance_v2.submeter_members_label");
  } else {
    const totalNum = Number(prof.total_shares || 0);
    const isValidSum = !isPerMill || Math.abs(totalNum - TARGET_MILLS) <= MILLS_TOLERANCE;
    summaryBadge = createEl("span", {
      className: isValidSum ? "badge badge-success num" : "badge badge-warning num",
      text: isPerMill
        ? `${formatDecimalDisplay(prof.total_shares, lang, { decimals: 2 })}‰`
        : formatDecimalDisplay(prof.total_shares, lang, { decimals: 2 }),
    });
    subtitleText = t("profiles.closed_pct_summary", {
      pct: formatDecimalDisplay(prof.closed_unit_owner_pct, lang, { decimals: 0 }),
    });
  }

  const actions = canEdit
    ? createEl("div", { className: "cluster" }, [
        createEl("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          text: t("actions.edit"),
          onClick: () => onEdit?.(prof),
        }),
        createEl("button", {
          type: "button",
          className: "btn btn-ghost btn-sm",
          text: t("actions.delete"),
          onClick: async (ev) => {
            const btn = /** @type {HTMLElement} */ (ev.currentTarget);
            await withButtonLock(btn, async () => {
              try {
                await deleteAllocationProfile(buildingUuid, prof.public_uuid);
                showToast(t("profiles.deleted_toast"), { variant: "success" });
                await onRefresh?.();
              } catch (err) {
                showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
                  variant: "danger",
                });
              }
            });
          },
        }),
      ])
    : null;

  return createEl(
    "article",
    {
      className: "card stack",
      "data-profile-uuid": prof.public_uuid,
      "data-allocation-method": normalizedMethod,
      "data-collection-mode": collectionMode,
    },
    [
      createEl("div", { className: "card-header" }, [
        createEl("div", { className: "stack", style: { gap: "0.25rem" } }, [
          createEl("div", { className: "cluster" }, [
            createEl("h3", { text: prof.name }),
            prof.is_default
              ? createEl("span", { className: "badge badge-info", text: t("profiles.default_badge") })
              : null,
            createEl("span", { className: "badge badge-neutral", text: methodLabel(normalizedMethod) }),
            createEl("span", { className: "badge badge-neutral", text: collectionModeLabel(collectionMode) }),
            summaryBadge,
          ]),
          createEl("span", {
            className: "text-xs text-secondary",
            text: subtitleText,
          }),
        ]),
        actions,
      ]),
    ],
  );
}

export function renderProfileSharesTable({
  tableContainerEl,
  autoFillBarEl,
  detail,
  profile,
  method,
  onInputChange,
}) {
  if (!tableContainerEl) {
    return new Map();
  }
  const lang = getLanguage();
  const normalizedMethod = normalizeAllocationMethod(method);
  const isSubmeter = normalizedMethod === "submeter";
  const profileWasSubmeter = isSubmeterMethod(profile?.allocation_method);
  if (autoFillBarEl) {
    autoFillBarEl.hidden = isSubmeter;
  }

  const existingShares = !profileWasSubmeter && Array.isArray(profile?.shares) ? profile.shares : [];
  const existingMap = new Map(existingShares.map((s) => [s.apartment_uuid, s]));
  const existingParticipants = profileWasSubmeter && Array.isArray(profile?.participants)
    ? profile.participants
    : [];
  const participantSet = new Set(
    existingParticipants.filter((p) => p.is_active !== false).map((p) => p.apartment_uuid),
  );
  const apartments = Array.isArray(detail.apartments) ? detail.apartments : [];
  const nextControls = new Map();

  const rows = apartments.map((apt) => {
    const aptCell = createEl("td", { "data-label": t("profiles.apartment_col") }, [
      createEl("strong", { text: apt.name }),
      apt.floor
        ? createEl("div", { className: "text-xs text-secondary", text: t("units.floor_label", { floor: apt.floor }) })
        : null,
    ]);

    if (isSubmeter) {
      const participantCheckbox = /** @type {HTMLInputElement} */ (
        createEl("input", {
          type: "checkbox",
          id: `profile-participant-${apt.public_uuid}`,
          "data-apartment-uuid": apt.public_uuid,
          "aria-label": `${apt.name} — ${t("finance_v2.submeter_members_label")}`,
          checked: participantSet.has(apt.public_uuid),
          onChange: onInputChange,
        })
      );
      nextControls.set(apt.public_uuid, { participantCheckbox });
      return createEl("tr", {}, [
        aptCell,
        createEl("td", { "data-label": t("finance_v2.submeter_members_label") }, [
          createEl("label", { className: "checkbox-field", for: `profile-participant-${apt.public_uuid}` }, [
            participantCheckbox,
            createEl("span", { text: t("finance_v2.submeter_members_label") }),
          ]),
        ]),
      ]);
    }

    const existing = existingMap.get(apt.public_uuid);
    const initialVal = existing ? existing.share_value : 0;
    const shareInput = /** @type {HTMLInputElement} */ (
      createEl("input", {
        type: "text",
        inputmode: "decimal",
        className: "num",
        id: `profile-share-${apt.public_uuid}`,
        value: formatDecimalDisplay(initialVal, lang, { decimals: 2 }),
        onInput: onInputChange,
      })
    );
    nextControls.set(apt.public_uuid, { shareInput });
    return createEl("tr", {}, [
      aptCell,
      createEl("td", { "data-label": t("profiles.share_value_col") }, [shareInput]),
    ]);
  });

  const headers = isSubmeter
    ? [
        createEl("th", { scope: "col", text: t("profiles.apartment_col") }),
        createEl("th", { scope: "col", text: t("finance_v2.submeter_members_label") }),
      ]
    : [
        createEl("th", { scope: "col", text: t("profiles.apartment_col") }),
        createEl("th", { scope: "col", text: t("profiles.share_value_col") }),
      ];

  setChildren(tableContainerEl, [
    createEl("table", { className: "data-table" }, [
      createEl("thead", {}, [createEl("tr", {}, headers)]),
      createEl("tbody", {}, rows),
    ]),
  ]);
  return nextControls;
}
