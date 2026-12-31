import { ApiError, fetchPayments, fetchRentTabOverview } from "../core/api.js";
import { t } from "../core/i18n.js";
import { closeDialog, showToast } from "../core/ui_primitives.js";
import { formatRentCoverage } from "./_lease_rent_tab.js";
import { openCreatePaymentDialog } from "./_payments_modals.js";
import { createRentPaymentDialog } from "./_rent_payment_dialog.js";

export function createUnitCollections({ dialogHost, rentHost, store, getData, onCommitted }) {
  let controller = null;
  const rentPayment = createRentPaymentDialog({
    hostContainer: rentHost, formatCoverage: formatRentCoverage, onCommitted,
  });

  async function open(prefill = {}, returnFocusTo = null) {
    const { buildingUuid } = store.getState();
    const data = getData();
    if (!buildingUuid || !data) return;
    const { year, month } = store.getPeriod();
    const collectionType = prefill.target_type && prefill.target_type !== "mixed"
      ? prefill.target_type
      : data.can_collect_common_charges ? "common_charge_assessment" : "rent";
    if (collectionType === "common_charge_assessment" && !data.can_collect_common_charges) return;
    if (collectionType === "rent" && !data.can_collect_rent) return;
    const paymentYear = prefill.year ?? year;
    const paymentMonth = prefill.month ?? month;
    controller?.abort();
    controller = new AbortController();
    const { signal } = controller;
    try {
      if (collectionType === "rent") {
        const currency = data.base_currency;
        const windowStart = new Date(Date.UTC(paymentYear, paymentMonth - 1, 1)).toISOString().slice(0, 10);
        const windowEnd = new Date(Date.UTC(paymentYear, paymentMonth, 1)).toISOString().slice(0, 10);
        const overview = await fetchRentTabOverview({
          buildingUuid, apartmentUuid: prefill.apartment_uuid, windowStart, windowEnd,
        }, { signal });
        if (signal.aborted) return;
        const chargeUuid = prefill.target_uuid || null;
        const leaseOptions = overview.items.flatMap((item) => {
          const target = item.targets.find((charge) => charge.currency === currency
            && (!chargeUuid || charge.target_uuid === chargeUuid));
          if (!target) return [];
          return [{
            public_uuid: item.lease_uuid, apartment_uuid: item.apartment_uuid, apartment_name: item.apartment_name,
            tenant_name: item.tenant_name, start_date: target.period_start,
          }];
        });
        if (!leaseOptions.length) {
          showToast(t("quick_payment.no_open_targets"), { variant: "info" });
          return;
        }
        await rentPayment.open({
          leaseOptions, buildingUuid, year: paymentYear, month: paymentMonth,
          currency, windowEnd, chargeUuid, returnFocusTo,
        });
        return;
      }
      const vm = await fetchPayments({
        buildingUuid, year: paymentYear, month: paymentMonth, scope: "period", apartmentUuid: prefill.apartment_uuid,
        paymentDomain: collectionType === "specific_bill" ? "private_bill" : "common_charges",
      }, { signal });
      if (signal.aborted) return;
      openCreatePaymentDialog({
        dialogHost, vm, lockedApartmentUuid: prefill.apartment_uuid || null,
        collectionType, preferredTargetUuid: prefill.target_uuid, returnFocusTo,
        onCommitted: () => onCommitted(prefill.apartment_uuid),
      });
    } catch (err) {
      if (!signal.aborted && !(err instanceof ApiError && (err.isAborted || err.isAuthError))) {
        showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
      }
    }
  }

  function close() {
    controller?.abort();
    rentPayment.close();
    closeDialog(dialogHost.querySelector("dialog[open]"));
  }

  return {
    open,
    openRent: rentPayment.open,
    close,
    destroy() {
      close();
      rentPayment.destroy();
    },
  };
}
