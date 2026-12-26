/**
 * Koinohrista v2 — Submeter Baselines Section for Allocation Profile Modal.
 * Cohesive helper imported by `./_building_profiles_tab.js` (unidirectional DAG).
 * Zero `data-guide-id` inside `<dialog>`.
 */

import {
  ApiError,
  createProfileSubmeter,
  fetchProfileSubmeters,
  withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { createEl, setChildren, showToast } from "../core/ui_primitives.js";
import { formatDecimalDisplay, parseDecimalInput } from "../utils.js";
import { isSubmeterMethod } from "./_building_profiles_helpers.js";

export function renderSubmeterBaselinesSection({ detail, profile }) {
  const sectionEl = createEl("div", {
    id: "profile-submeters-section",
    className: "stack",
    hidden: !profile?.public_uuid || !isSubmeterMethod(profile?.allocation_method),
  });
  if (sectionEl.hidden) {
    return sectionEl;
  }

  const lang = getLanguage();
  const listEl = createEl("div", { id: "profile-submeters-list", className: "stack" });
  const baselineErrorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const aptMap = new Map((Array.isArray(detail.apartments) ? detail.apartments : []).map((a) => [a.public_uuid, a]));
  const activeParticipants = (Array.isArray(profile.participants) ? profile.participants : [])
    .filter((p) => p.is_active !== false);

  const aptSelect = /** @type {HTMLSelectElement} */ (
    createEl(
      "select",
      { id: "submeter-baseline-apt", "aria-label": t("profiles.apartment_col") },
      activeParticipants.map((p) => {
        const apt = aptMap.get(p.apartment_uuid);
        return createEl("option", {
          value: p.apartment_uuid,
          text: p.apartment_name || apt?.name || p.apartment_uuid,
        });
      }),
    )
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
  const addBtn = /** @type {HTMLButtonElement} */ (
    createEl("button", {
      type: "button",
      id: "submeter-baseline-save-btn",
      className: "btn btn-secondary btn-sm",
      text: t("actions.save"),
    })
  );

  function renderMeters(meters) {
    if (!Array.isArray(meters) || meters.length === 0) {
      setChildren(listEl, [
        createEl("p", { className: "text-xs text-secondary", text: t("finance_v2.submeter_base_without_expense") }),
      ]);
      return;
    }
    setChildren(
      listEl,
      meters.map((m) => {
        const apt = aptMap.get(m.apartment_uuid);
        const readingText = m.initial_reading !== null && m.initial_reading !== undefined
          ? `${formatDecimalDisplay(m.initial_reading, lang, { decimals: 2 })} ${m.unit_of_measure || ""}`.trim()
          : "—";
        const rollText = m.rollover_max !== null && m.rollover_max !== undefined
          ? ` / ${t("finance_v2.submeter_rollover_limit")}: ${formatDecimalDisplay(m.rollover_max, lang, { decimals: 2 })}`
          : "";
        return createEl("div", { className: "cluster text-xs", "data-submeter-uuid": m.public_uuid }, [
          createEl("strong", { text: m.meter_label || m.public_uuid }),
          createEl("span", { text: apt?.name || m.apartment_uuid }),
          createEl("span", { className: "badge badge-neutral num", text: `${readingText}${rollText}` }),
          m.initial_reading_date ? createEl("span", { className: "text-secondary num", text: m.initial_reading_date }) : null,
        ]);
      }),
    );
  }

  async function loadMeters() {
    try {
      const meters = await fetchProfileSubmeters(detail.building_uuid, profile.public_uuid);
      renderMeters(meters);
    } catch {
      renderMeters([]);
    }
  }

  addBtn.addEventListener("click", async () => {
    baselineErrorEl.hidden = true;
    const apartmentUuid = aptSelect.value;
    const meterCode = codeInput.value.trim();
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
      return;
    }
    await withButtonLock(addBtn, async () => {
      try {
        await createProfileSubmeter(detail.building_uuid, profile.public_uuid, {
          apartment_uuid: apartmentUuid,
          meter_code: meterCode,
          unit,
          initial_reading: initialReading,
          initial_reading_date: dateInput.value,
          rollover_max: rolloverMax,
        });
        codeInput.value = "";
        readingInput.value = "";
        rolloverInput.value = "";
        showToast(t("profiles.updated_toast"), { variant: "success" });
        await loadMeters();
      } catch (err) {
        baselineErrorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        baselineErrorEl.hidden = false;
      }
    });
  });

  setChildren(sectionEl, [
    createEl("h3", { className: "text-sm", text: t("finance_v2.submeter_base_without_expense") }),
    listEl,
    baselineErrorEl,
    activeParticipants.length > 0
      ? createEl("div", { className: "form-grid-2" }, [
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
        createEl("div", { className: "cluster" }, [addBtn]),
      ])
      : null,
  ]);
  void loadMeters();
  return sectionEl;
}
