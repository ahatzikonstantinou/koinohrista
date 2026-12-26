import { decideRentReview } from "../core/api.js";
import { formatLocalizedDate, t } from "../core/i18n.js";
import { createEl } from "../core/ui_primitives.js";
import { formatCurrency } from "../utils.js";

const DECISION_KEYS = {
  approved: "rent_ledger.review_approve",
  deferred: "rent_ledger.review_defer",
  rejected: "rent_ledger.review_reject",
};

function valueText(value, fallback = "—") {
  return value === null || value === undefined || value === "" ? fallback : String(value);
}

function reviewDate(value, lang) {
  return value ? formatLocalizedDate(value, lang) : t("rent_ledger.review_not_available");
}

function field(labelKey, value, className = "") {
  return createEl("div", { className: "stack" }, [
    createEl("dt", { className: "text-sm text-secondary", text: t(labelKey) }),
    createEl("dd", { className: className || undefined, text: valueText(value) }),
  ]);
}

function renderEvidenceInputs(review, lang) {
  const documents = review.requirements?.required_documents || [];
  if (!documents.length) return [];
  return [
    createEl("fieldset", { className: "stack" }, [
      createEl("legend", { className: "text-sm text-secondary", text: t("rent_ledger.review_evidence") }),
      ...documents.map((document) => createEl("label", { className: "stack" }, [
        createEl("span", { className: "text-sm", text: t("rent_ledger.review_document", { document }) }),
        createEl("input", {
          className: "form-control",
          name: `review-document-${document}`,
          required: true,
          "aria-label": t("rent_ledger.review_document", { document }),
          placeholder: t("rent_ledger.review_document_placeholder"),
        }),
      ])),
    ]),
  ];
}

function renderReview(entry, { lang, onChanged }) {
  const { lease, review } = entry;
  const calculation = review.calculation || {};
  const observation = calculation.observations?.[0];
  const canDecide = Array.isArray(review.allowed_decisions) && review.allowed_decisions.length > 0;
  const form = createEl("div", { className: "stack" });
  const effective = createEl("input", {
    type: "date", className: "form-control", value: review.effective_from || "",
    "aria-label": t("rent_ledger.review_effective_from"),
  });
  const reason = createEl("input", {
    className: "form-control", placeholder: t("rent_ledger.review_reason"),
    "aria-label": t("rent_ledger.review_reason"),
  });
  const actionButtons = review.allowed_decisions?.map((decision) => createEl("button", {
    type: "button",
    className: decision === "rejected" ? "btn btn-danger btn-sm" : "btn btn-secondary btn-sm",
    text: t(DECISION_KEYS[decision] || "rent_ledger.review_decide"),
    onClick: async () => {
      const payload = { decision };
      if (decision === "approved") {
        payload.effective_from = effective.value || review.effective_from;
        payload.confirmed_version = review.data_version;
        const evidence = {};
        form.querySelectorAll("input[name^=review-document-]").forEach((input) => {
          const key = input.name.slice("review-document-".length);
          if (input.value.trim()) evidence[key] = input.value.trim();
        });
        payload.evidence = { documents: evidence };
      }
      if (reason.value.trim()) payload.reason = reason.value.trim();
      await onChanged(decideRentReview(lease.public_uuid, review.uuid, payload));
    },
  })) || [];

  form.append(
    createEl("div", { className: "cluster" }, actionButtons),
    canDecide && review.allowed_decisions.includes("approved")
      ? createEl("label", { className: "stack" }, [
          createEl("span", { className: "text-sm", text: t("rent_ledger.review_effective_from") }), effective,
        ])
      : null,
    canDecide ? createEl("label", { className: "stack" }, [
      createEl("span", { className: "text-sm", text: t("rent_ledger.review_reason") }), reason,
    ]) : null,
    ...(canDecide && review.allowed_decisions.includes("approved") ? renderEvidenceInputs(review, lang) : []),
  );

  return createEl("article", { className: "card stack", "data-review-uuid": review.uuid }, [
    createEl("div", { className: "cluster cluster-between" }, [
      createEl("h3", { text: `${lease.apartment_name} — ${valueText(lease.tenant_name, t("rent_ledger.review_no_tenant"))}` }),
      createEl("span", { className: "badge badge-neutral", text: t(`rent_ledger.review_status_${review.decision}`) }),
    ]),
    createEl("dl", { className: "cluster" }, [
      field("rent_ledger.review_term", calculation.clause_code),
      field("rent_ledger.review_source", observation?.series_code || calculation.strategy),
      field("rent_ledger.review_period", observation?.reference_period || review.review_date ? reviewDate(observation?.reference_period || review.review_date, lang) : null),
      field("rent_ledger.review_percentage", calculation.raw_change),
      field("rent_ledger.review_difference", calculation.difference, "num"),
      field("rent_ledger.review_amount", review.proposed_amount === null ? null : formatCurrency(review.proposed_amount, calculation.currency, lang), "num"),
      field("rent_ledger.review_effective_from", reviewDate(review.effective_from, lang)),
    ]),
    observation?.source_url ? createEl("a", {
      href: observation.source_url, target: "_blank", rel: "noreferrer", text: t("rent_ledger.review_open_source"),
    }) : null,
    review.requirements?.required_documents?.length ? createEl("p", {
      className: "text-secondary", text: t("rent_ledger.review_required_documents", {
        documents: review.requirements.required_documents.join(", "),
      }),
    }) : null,
    review.corrections?.length ? createEl("p", {
      className: "text-secondary", text: t("rent_ledger.review_corrections", { count: review.corrections.length }),
    }) : null,
    form,
  ]);
}

export function renderLeaseReviews(entries, { lang, unavailable = false, onChanged = () => {} }) {
  if (unavailable) {
    return createEl("section", { id: "rent-review", className: "card stack" }, [
      createEl("h2", { text: t("rent_ledger.revisions") }),
      createEl("p", { className: "text-secondary", text: t("rent_ledger.review_unavailable") }),
    ]);
  }
  return createEl("section", { id: "rent-review", className: "stack" }, [
    createEl("h2", { text: t("rent_ledger.revisions") }),
    entries.length
      ? entries.map((entry) => renderReview(entry, { lang, onChanged }))
      : createEl("p", { className: "card text-secondary", text: t("rent_ledger.review_none") }),
  ]);
}
