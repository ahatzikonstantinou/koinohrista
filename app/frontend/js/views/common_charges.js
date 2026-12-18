/**
 * Koinohrista v2 — Common Charges View (Vanilla ES6+).
 * Responds to `periodChanged` & `buildingChanged`, enforces Read-Only guards
 * (`vm.can_write`), supports Calculate, Issue, Recalculate & Transfer Adjustment,
 * Manual +/- Adjustment, PDF downloads, 1-tap Web Share, and Table-to-Card (<768px).
 */

import {
  ApiError,
  calculateCommonCharges,
  fetchCommonCharges,
  issueCommonChargesStatement,
  recalculateCommonChargesAdjustment,
  withButtonLock,
} from "../core/api.js";
import { getLanguage, onLanguageChange, t } from "../core/i18n.js";
import {
  canWebShare,
  createEl,
  renderSkeleton,
  setChildren,
  shareContent,
  showToast,
} from "../core/ui_primitives.js";
import {
  buildAdjustmentBanner,
  buildApartmentsTable,
  buildSummaryCards,
  openManualAdjustmentDialog,
} from "./_common_charges_renderers.js";

function resolveTargetOpenPeriod(sourceYear, sourceMonth) {
  const now = new Date();
  let targetYear = now.getFullYear();
  let targetMonth = now.getMonth() + 1;
  if (targetYear === sourceYear && targetMonth === sourceMonth) {
    targetMonth = sourceMonth === 12 ? 1 : sourceMonth + 1;
    targetYear = sourceMonth === 12 ? sourceYear + 1 : sourceYear;
  }
  return { targetYear, targetMonth };
}

/**
 * Mount the Common Charges view.
 * @param {{ root: HTMLElement, store: any }} ctx
 * @returns {Promise<() => void>}
 */
export async function mount({ root, store }) {
  const mainArea = createEl("div", { className: "stack" });
  const dialogHost = createEl("div", {});
  setChildren(root, [mainArea, dialogHost]);

  let unmounted = false;
  let lastVm = null;

  async function handleCalculate(btn) {
    const state = store.getState();
    if (!state.buildingUuid) {
      return;
    }
    await withButtonLock(btn, async () => {
      try {
        await calculateCommonCharges({
          building_uuid: state.buildingUuid,
          year: state.year,
          month: state.month,
        });
        showToast(t("common_charges.calculated_toast"), { variant: "success" });
        await loadAndRender();
      } catch (err) {
        showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
          variant: "danger",
        });
      }
    });
  }

  async function handleIssue(btn) {
    if (!lastVm?.statement_uuid) {
      return;
    }
    await withButtonLock(btn, async () => {
      try {
        await issueCommonChargesStatement(lastVm.statement_uuid, {});
        showToast(t("common_charges.issued_toast"), { variant: "success" });
        await loadAndRender();
      } catch (err) {
        showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
          variant: "danger",
        });
      }
    });
  }

  async function handleRecalculateAdjustment(btn) {
    if (!lastVm) {
      return;
    }
    const { targetYear, targetMonth } = resolveTargetOpenPeriod(
      lastVm.billing_year,
      lastVm.billing_month,
    );
    await withButtonLock(btn, async () => {
      try {
        const res = await recalculateCommonChargesAdjustment({
          building_uuid: lastVm.building_uuid,
          source_year: lastVm.billing_year,
          source_month: lastVm.billing_month,
          target_year: targetYear,
          target_month: targetMonth,
        });
        showToast(
          t("common_charges.adjustment_transferred_toast", {
            count: Number(res?.transferred_count || 0),
          }),
          { variant: "success" },
        );
        await loadAndRender();
      } catch (err) {
        showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
          variant: "danger",
        });
      }
    });
  }

  function renderView() {
    if (unmounted || !lastVm) {
      return;
    }
    const vm = lastVm;
    const lang = getLanguage();

    const headerActions = [];
    if (vm.can_write) {
      const canCalc = vm.statement_status === "preview" || vm.statement_status === "draft";
      if (canCalc) {
        headerActions.push(
          createEl("button", {
            type: "button",
            className: "btn btn-primary",
            "data-guide-id": "common-charges-calculate-btn",
            text: t("common_charges.calculate_btn"),
            onClick: (ev) => handleCalculate(ev.currentTarget),
          }),
        );
      }
      if (vm.statement_uuid && vm.statement_status === "draft") {
        headerActions.push(
          createEl("button", {
            type: "button",
            className: "btn btn-success",
            "data-guide-id": "common-charges-issue-btn",
            text: t("common_charges.issue_btn"),
            onClick: (ev) => handleIssue(ev.currentTarget),
          }),
        );
      }
      headerActions.push(
        createEl("button", {
          type: "button",
          className: "btn btn-secondary",
          "data-guide-id": "common-charges-manual-adjustment-btn",
          text: t("common_charges.manual_adjustment_btn"),
          onClick: () =>
            openManualAdjustmentDialog({
              dialogHost,
              vm,
              onSaved: () => loadAndRender(),
            }),
        }),
      );
    }

    if (vm.utilities_table_pdf_url) {
      headerActions.push(
        createEl("a", {
          className: "btn btn-secondary",
          href: vm.utilities_table_pdf_url,
          target: "_blank",
          rel: "noopener",
          "data-guide-id": "common-charges-pdf-table-btn",
          text: t("common_charges.pdf_table_btn"),
        }),
      );
      if (canWebShare()) {
        headerActions.push(
          createEl("button", {
            type: "button",
            className: "btn btn-ghost",
            text: t("common_charges.share_btn"),
            onClick: () =>
              shareContent({
                title: `${t("common_charges.title")} (${vm.building_name})`,
                url: `${globalThis.location?.origin || ""}${vm.utilities_table_pdf_url}`,
              }),
          }),
        );
      }
    }

    const header = createEl("div", { className: "view-header", "data-guide-id": "common-charges-header" }, [
      createEl("div", { className: "stack-xs" }, [
        createEl("h1", { className: "view-title", text: t("common_charges.title") }),
        createEl("p", { className: "text-muted", text: t("common_charges.subtitle") }),
      ]),
      createEl("div", { className: "cluster" }, headerActions),
    ]);

    const summary = buildSummaryCards(vm, lang);
    const banner = buildAdjustmentBanner(vm, {
      onRecalculateAdjustment: handleRecalculateAdjustment,
    });
    const content =
      Array.isArray(vm.apartments) && vm.apartments.length > 0
        ? buildApartmentsTable(vm, lang, {
            onShareNotice: (row) =>
              shareContent({
                title: `${t("common_charges.notice_pdf_btn")} — ${row.display_name || row.apartment_name}`,
                url: `${globalThis.location?.origin || ""}${row.notice_pdf_url}`,
              }),
          })
        : createEl("div", { className: "card empty-state" }, [
            createEl("p", { className: "text-muted", text: t("common_charges.empty_state") }),
          ]);

    const nodes = [header, summary];
    if (banner) {
      nodes.push(banner);
    }
    nodes.push(content);
    setChildren(mainArea, nodes);
  }

  async function loadAndRender() {
    if (unmounted) {
      return;
    }
    const state = store.getState();
    if (!state.buildingUuid) {
      return;
    }
    renderSkeleton(mainArea, 4, "card");
    try {
      const vm = await fetchCommonCharges({
        buildingUuid: state.buildingUuid,
        year: state.year,
        month: state.month,
      });
      if (unmounted) {
        return;
      }
      lastVm = vm;
      renderView();
    } catch (err) {
      if (unmounted) {
        return;
      }
      setChildren(mainArea, [
        createEl("div", { className: "alert alert-danger" }, [
          createEl("span", {
            text: err instanceof ApiError ? err.userMessage : t("errors.unknown_error"),
          }),
        ]),
      ]);
    }
  }

  const unsubPeriod = store.on("periodChanged", () => loadAndRender());
  const unsubBuilding = store.on("buildingChanged", () => loadAndRender());
  const unsubLang = onLanguageChange(() => renderView());

  await loadAndRender();

  return () => {
    unmounted = true;
    unsubPeriod();
    unsubBuilding();
    unsubLang();
  };
}
