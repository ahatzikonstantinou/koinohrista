/**
 * Koinohrista v2 — Submeter Baselines Section for Allocation Profile Modal.
 * Cohesive helper imported by `./_building_profiles_tab.js` (unidirectional DAG).
 * Zero `data-guide-id` inside `<dialog>`.
 */

import {
  createProfileSubmeter,
  fetchProfileSubmeters,
  updateProfileSubmeter,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { createEl, setChildren, showToast } from "../core/ui_primitives.js";
import { formatDecimalDisplay, parseDecimalInput } from "../utils.js";
import { isSubmeterMethod } from "./_building_profiles_helpers.js";

export function createSubmeterBaselinesController({ detail, profile }) {
  const sectionEl = createEl("div", {
    id: "profile-submeters-section",
    className: "stack",
    hidden: !isSubmeterMethod(profile?.allocation_method),
  });

  const lang = getLanguage();
  const baselineErrorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const aptMap = new Map((Array.isArray(detail.apartments) ? detail.apartments : []).map((a) => [a.public_uuid, a]));
  let currentProfileUuid = profile?.public_uuid || null;
  let loadedMeters = [];
  let hasLoadedMeters = false;
  let editingMeterUuid = null;

  const aptSelect = /** @type {HTMLSelectElement} */ (
    createEl("select", { id: "submeter-baseline-apt", "aria-label": t("profiles.apartment_col") })
  );
  const codeInput = /** @type {HTMLInputElement} */ (
    createEl("input", {
      type: "text",
      id: "submeter-baseline-code",
      maxlength: "64",
      placeholder: "SM-01",
      "aria-label": t("finance_v2.submeter_label"),
    })
  );
  const unitInput = /** @type {HTMLInputElement} */ (
    createEl("input", {
      type: "text",
      id: "submeter-baseline-unit",
      maxlength: "32",
      value: "m3",
      "aria-label": t("finance_v2.submeter_label"),
    })
  );
  const readingInput = /** @type {HTMLInputElement} */ (
    createEl("input", {
      type: "text",
      id: "submeter-baseline-reading",
      inputmode: "decimal",
      placeholder: "0",
      "aria-label": t("finance_v2.submeter_initial_reading"),
    })
  );
  const dateInput = /** @type {HTMLInputElement} */ (
    createEl("input", {
      type: "date",
      id: "submeter-baseline-date",
      value: new Date().toISOString().slice(0, 10),
      "aria-label": t("finance_v2.submeter_base_without_expense"),
    })
  );
  const rolloverInput = /** @type {HTMLInputElement} */ (
    createEl("input", {
      type: "text",
      id: "submeter-baseline-rollover",
      inputmode: "decimal",
      placeholder: "",
      "aria-label": t("finance_v2.submeter_rollover_limit"),
    })
  );
  const formGridEl = createEl("div", { className: "form-grid-2" }, [
    createEl("div", { className: "field" }, [
      createEl("label", { for: "submeter-baseline-apt", text: t("profiles.apartment_col") }),
      aptSelect,
    ]),
    createEl("div", { className: "field" }, [
      createEl("label", { for: "submeter-baseline-code", text: t("finance_v2.submeter_label") }),
      codeInput,
    ]),
    createEl("div", { className: "field" }, [
      createEl("label", { for: "submeter-baseline-reading", text: t("finance_v2.submeter_initial_reading") }),
      readingInput,
    ]),
    createEl("div", { className: "field" }, [
      createEl("label", { for: "submeter-baseline-rollover", text: t("finance_v2.submeter_rollover_limit") }),
      rolloverInput,
    ]),
    createEl("div", { className: "field" }, [
      createEl("label", { for: "submeter-baseline-unit", text: t("finance_v2.submeter_label") }),
      unitInput,
    ]),
    createEl("div", { className: "field" }, [
      createEl("label", { for: "submeter-baseline-date", text: t("finance_v2.submeter_base_without_expense") }),
      dateInput,
    ]),
  ]);

  function setLoadedMeters(meters) {
    loadedMeters = Array.isArray(meters) ? meters : [];
  }

  function findMeterForApartment(apartmentUuid) {
    if (!apartmentUuid) {
      return null;
    }
    return (
      loadedMeters.find((m) => m.apartment_uuid === apartmentUuid && m.is_active !== false)
      || loadedMeters.find((m) => m.apartment_uuid === apartmentUuid)
      || null
    );
  }

  function populateFieldsForSelectedApartment() {
    baselineErrorEl.hidden = true;
    const meter = findMeterForApartment(aptSelect.value);
    if (meter) {
      editingMeterUuid = meter.public_uuid;
      codeInput.value = meter.meter_label || "";
      unitInput.value = meter.unit_of_measure || "m3";
      readingInput.value = meter.initial_reading !== null && meter.initial_reading !== undefined
        ? formatDecimalDisplay(meter.initial_reading, lang, { decimals: 2 })
        : "";
      rolloverInput.value = meter.rollover_max !== null && meter.rollover_max !== undefined
        ? formatDecimalDisplay(meter.rollover_max, lang, { decimals: 2 })
        : "";
      dateInput.value = meter.initial_reading_date || new Date().toISOString().slice(0, 10);
    } else {
      editingMeterUuid = null;
      codeInput.value = "";
      unitInput.value = "m3";
      readingInput.value = "";
      rolloverInput.value = "";
      dateInput.value = new Date().toISOString().slice(0, 10);
    }
  }

  async function loadMeters() {
    if (!currentProfileUuid) {
      setLoadedMeters([]);
      populateFieldsForSelectedApartment();
      return;
    }
    hasLoadedMeters = true;
    try {
      const meters = await fetchProfileSubmeters(detail.building_uuid, currentProfileUuid);
      setLoadedMeters(meters);
    } catch {
      setLoadedMeters([]);
    }
    populateFieldsForSelectedApartment();
  }

  function syncParticipants(apartmentUuids) {
    const previousValue = aptSelect.value;
    const list = Array.isArray(apartmentUuids) ? apartmentUuids : [];
    setChildren(
      aptSelect,
      list.map((uuid) => {
        const apt = aptMap.get(uuid);
        return createEl("option", { value: uuid, text: apt?.name || uuid });
      }),
    );
    if (previousValue && list.includes(previousValue)) {
      aptSelect.value = previousValue;
    }
    formGridEl.hidden = list.length === 0;
    populateFieldsForSelectedApartment();
  }

  function buildDefaultMeterCode() {
    const used = new Set(loadedMeters.map((m) => String(m.meter_label || "").trim().toUpperCase()));
    let idx = loadedMeters.length + 1;
    let candidate = `SM-${String(idx).padStart(2, "0")}`;
    while (used.has(candidate.toUpperCase())) {
      idx += 1;
      candidate = `SM-${String(idx).padStart(2, "0")}`;
    }
    return candidate;
  }

  function hasPendingInput() {
    const existing = findMeterForApartment(aptSelect.value);
    if (existing) {
      const curReading = parseDecimalInput(readingInput.value);
      const curRollover = rolloverInput.value.trim() ? parseDecimalInput(rolloverInput.value) : null;
      const origReading = existing.initial_reading !== null && existing.initial_reading !== undefined
        ? String(Number(existing.initial_reading))
        : "";
      const origRollover = existing.rollover_max !== null && existing.rollover_max !== undefined
        ? String(Number(existing.rollover_max))
        : null;
      return (
        codeInput.value.trim() !== (existing.meter_label || "")
        || (unitInput.value.trim() || "m3") !== (existing.unit_of_measure || "m3")
        || (curReading !== null ? String(Number(curReading)) : "") !== origReading
        || (curRollover !== null ? String(Number(curRollover)) : null) !== origRollover
        || dateInput.value !== (existing.initial_reading_date || "")
      );
    }
    return Boolean(
      readingInput.value.trim()
      || rolloverInput.value.trim()
      || codeInput.value.trim(),
    );
  }

  function buildPayloadOrShowError() {
    baselineErrorEl.hidden = true;
    const apartmentUuid = aptSelect.value;
    const meterCode = codeInput.value.trim() || buildDefaultMeterCode();
    const unit = unitInput.value.trim() || "m3";
    const initialReading = parseDecimalInput(readingInput.value);
    const rolloverRaw = rolloverInput.value.trim();
    const rolloverMax = rolloverRaw ? parseDecimalInput(rolloverRaw) : null;
    if (
      !apartmentUuid
      || !meterCode
      || initialReading === null
      || Number(initialReading) < 0
      || (rolloverRaw && (rolloverMax === null || Number(rolloverMax) <= 0 || Number(initialReading) > Number(rolloverMax)))
      || !dateInput.value
    ) {
      baselineErrorEl.textContent = t("finance_v2.error_invalid_submeter_rollover");
      baselineErrorEl.hidden = false;
      return null;
    }
    return {
      apartment_uuid: apartmentUuid,
      meter_code: meterCode,
      unit,
      initial_reading: initialReading,
      initial_reading_date: dateInput.value,
      rollover_max: rolloverMax,
    };
  }

  async function savePending(targetProfileUuid = currentProfileUuid) {
    if (targetProfileUuid) {
      currentProfileUuid = targetProfileUuid;
    }
    if (!hasPendingInput()) {
      return true;
    }
    if (!currentProfileUuid) {
      return false;
    }
    const payload = buildPayloadOrShowError();
    if (!payload) {
      return false;
    }
    if (editingMeterUuid) {
      const { apartment_uuid: _unused, ...updatePayload } = payload;
      await updateProfileSubmeter(detail.building_uuid, currentProfileUuid, editingMeterUuid, updatePayload);
    } else {
      await createProfileSubmeter(detail.building_uuid, currentProfileUuid, payload);
    }
    await loadMeters();
    return true;
  }

  aptSelect.addEventListener("change", populateFieldsForSelectedApartment);

  const initialParticipants = (Array.isArray(profile?.participants) ? profile.participants : [])
    .filter((p) => p.is_active !== false)
    .map((p) => p.apartment_uuid);
  syncParticipants(initialParticipants);

  setChildren(sectionEl, [
    createEl("h3", { className: "text-sm", text: t("finance_v2.submeter_base_without_expense") }),
    baselineErrorEl,
    formGridEl,
  ]);
  if (!sectionEl.hidden && currentProfileUuid) {
    void loadMeters();
  }

  return {
    element: sectionEl,
    setVisible(visible) {
      sectionEl.hidden = !visible;
      if (visible && currentProfileUuid && !hasLoadedMeters) {
        void loadMeters();
      }
    },
    syncParticipants,
    hasPendingInput,
    savePending,
  };
}
