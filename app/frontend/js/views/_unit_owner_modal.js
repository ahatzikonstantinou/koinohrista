/**
 * Koinohrista v2 — Native `<dialog>` Modal for UnitOwner CRUD with step-up payout IBAN.
 * Keeps `data-guide-id` strictly outside `<dialog>`.
 */

import {
  ApiError,
  createApartmentOwner,
  deleteApartmentOwner,
  fetchApartmentOwners,
  updateApartmentOwner,
  withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatDecimalDisplay, parseDecimalInput } from "../utils.js";

function makeField(id, labelText, inputEl) {
  return createEl("div", { className: "field" }, [
    createEl("label", { for: id, text: labelText }),
    inputEl,
  ]);
}

function makeDecimalInput(id, initialVal, { decimals = 2 } = {}) {
  const lang = getLanguage();
  const textVal =
    initialVal !== null && initialVal !== undefined && initialVal !== ""
      ? formatDecimalDisplay(initialVal, lang, { decimals })
      : "";
  return createEl("input", { type: "text", id, inputmode: "decimal", value: textVal });
}

/**
 * Create a UnitOwner Create/Edit `<dialog>` controller with step-up payout IBAN.
 *
 * @param {{ hostContainer: HTMLElement, onSaved: () => Promise<void> | void }} opts
 */
export function createOwnerCrudDialog({ hostContainer, onSaved }) {
  const titleEl = createEl("h2", { id: "owner-crud-modal-title", text: t("owners_crud.add_title") });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const bodyHost = createEl("div", { className: "dialog-body stack" });
  const deleteBtn = createEl("button", { type: "button", className: "btn btn-danger", text: t("actions.delete"), hidden: true });
  const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save") });

  const formEl = createEl("form", { id: "owner-crud-form", autocomplete: "off", novalidate: true }, [
    bodyHost,
    createEl("div", { className: "dialog-footer" }, [
      deleteBtn,
      createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }),
      saveBtn,
    ]),
  ]);

  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id: "owner-crud-modal", "aria-labelledby": "owner-crud-modal-title" }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      formEl,
    ])
  );
  hostContainer.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });

  let ctx = null;

  function markFieldInvalid(inputEl, isInvalid) {
    if (!inputEl) return;
    if (isInvalid) {
      inputEl.setAttribute("aria-invalid", "true");
      inputEl.style.borderColor = "var(--color-danger, #dc2626)";
      inputEl.style.boxShadow = "0 0 0 2px color-mix(in srgb, var(--color-danger, #dc2626) 22%, transparent)";
    } else {
      inputEl.removeAttribute("aria-invalid");
      inputEl.style.borderColor = "";
      inputEl.style.boxShadow = "";
    }
  }

  function renderForm(ownerDetail = null) {
    const owner = ownerDetail || ctx.owner;
    const isEdit = Boolean(ctx.owner);
    const isCoOwner = Boolean(ctx.isCoOwner);
    const hasIban = Boolean(owner?.has_payout_iban);
    titleEl.textContent = isEdit
      ? t(isCoOwner ? "owners_crud.edit_title" : "owners_crud.edit_owner_title")
      : t(isCoOwner ? "owners_crud.add_title" : "owners_crud.add_owner_title");
    deleteBtn.hidden = !isEdit;
    saveBtn.hidden = false;
    errorEl.hidden = true;

    const nameInput = createEl("input", {
      type: "text",
      id: "owner-crud-name",
      required: true,
      maxlength: "200",
      value: owner?.full_name || owner?.owner_name || "",
    });
    const typeSelect = createEl(
      "select",
      { id: "owner-crud-type" },
      ["full_ownership", "usufruct", "bare_ownership"].map((val) =>
        createEl("option", {
          value: val,
          selected: (owner?.ownership_type || "full_ownership") === val,
          text: t(`owners_crud.type_${val}`),
        }),
      ),
    );
    const pctInput = makeDecimalInput("owner-crud-pct", owner?.ownership_pct ?? owner?.ownership_share_pct ?? 100, { decimals: 2 });
    const emailInput = createEl("input", {
      type: "email", id: "owner-crud-email", maxlength: "254", autocomplete: "off", value: owner?.email || "",
      className: ctx.focusEmail ? "owner-link-email" : "",
      "aria-describedby": ctx.focusEmail ? "owner-crud-email-hint" : null,
    });
    const emailField = makeField("owner-crud-email", t("owners_crud.email_label"), emailInput);
    if (ctx.focusEmail) {
      emailField.append(createEl("p", {
        id: "owner-crud-email-hint", className: "text-sm text-secondary", text: t("owners_crud.link_email_hint"),
      }));
    }
    const phoneInput = createEl("input", { type: "tel", id: "owner-crud-phone", maxlength: "64", autocomplete: "off", value: owner?.phone || "" });
    const fromInput = createEl("input", { type: "date", id: "owner-crud-from", required: true, value: owner?.valid_from || "" });
    const toInput = createEl("input", { type: "date", id: "owner-crud-to", value: owner?.valid_to || "" });

    const ibanInput = createEl("input", { type: "text", id: "owner-crud-iban", maxlength: "64", autocomplete: "off" });
    const clearIbanCb = createEl("input", { type: "checkbox", id: "owner-crud-clear-iban" });
    const totpInput = createEl("input", { type: "text", id: "owner-crud-totp", inputmode: "numeric", maxlength: "16", autocomplete: "one-time-code" });
    const pwdInput = createEl("input", { type: "password", id: "owner-crud-pwd", maxlength: "256", autocomplete: "new-password" });

    const ibanSectionChildren = [
      createEl("p", { className: "text-xs text-secondary", text: t("owners_crud.iban_stepup_hint") }),
      hasIban
        ? createEl("p", { className: "text-xs", text: `${t("owners_crud.current_iban")}: ${owner.payout_iban_masked || "****"}` })
        : null,
      makeField("owner-crud-iban", t("owners_crud.payout_iban_label"), ibanInput),
      isEdit && hasIban
        ? createEl("label", { className: "checkbox-field", for: "owner-crud-clear-iban" }, [
            clearIbanCb,
            createEl("span", { text: t("owners_crud.clear_payout_iban") }),
          ])
        : null,
      createEl("div", { className: "form-grid-2" }, [
        makeField("owner-crud-totp", t("building.totp_code_label"), totpInput),
        makeField("owner-crud-pwd", t("building.current_password_label"), pwdInput),
      ]),
    ].filter(Boolean);

    setChildren(bodyHost, [
      errorEl,
      makeField("owner-crud-name", t("owners_crud.full_name_label"), nameInput),
      createEl("div", { className: "form-grid-2" }, [
        makeField("owner-crud-type", t("owners_crud.ownership_type_label"), typeSelect),
        makeField("owner-crud-pct", t("owners_crud.ownership_pct_label"), pctInput),
      ]),
      createEl("div", { className: "form-grid-2" }, [
        emailField,
        makeField("owner-crud-phone", t("owners_crud.phone_label"), phoneInput),
      ]),
      createEl("div", { className: "form-grid-2" }, [
        makeField("owner-crud-from", t("owners_crud.valid_from_label"), fromInput),
        makeField("owner-crud-to", t("owners_crud.valid_to_label"), toInput),
      ]),
      createEl("details", { className: "disclosure" }, [
        createEl("summary", {}, [createEl("span", { text: t("owners_crud.payout_iban_section") })]),
        createEl("div", { className: "stack" }, ibanSectionChildren),
      ]),
    ]);

    ctx.collect = () => {
      [nameInput, pctInput, fromInput, totpInput, pwdInput].forEach((el) => markFieldInvalid(el, false));
      const fullName = nameInput.value.trim();
      if (!fullName) {
        markFieldInvalid(nameInput, true);
        nameInput.focus();
        return { error: t("owners_crud.name_required") };
      }
      const pctParsed = parseDecimalInput(pctInput.value.trim());
      const pctNum = pctParsed !== null ? Number(pctParsed) : NaN;
      if (!Number.isFinite(pctNum) || pctNum <= 0 || pctNum > 100) {
        markFieldInvalid(pctInput, true);
        pctInput.focus();
        return { error: t("owners_crud.invalid_pct") };
      }
      if (!fromInput.value) {
        markFieldInvalid(fromInput, true);
        fromInput.focus();
        return { error: t("owners_crud.valid_from_required") };
      }
      const iban = ibanInput.value.trim() || null;
      const clearIban = Boolean(clearIbanCb.checked);
      const totp = totpInput.value.trim() || null;
      const pwd = pwdInput.value || null;
      if ((iban || clearIban) && !totp && !pwd) {
        markFieldInvalid(totpInput, true);
        markFieldInvalid(pwdInput, true);
        totpInput.focus();
        return { error: t("building.stepup_required") };
      }
      const payload = {
        full_name: fullName,
        ownership_type: typeSelect.value || "full_ownership",
        ownership_pct: pctParsed,
        email: emailInput.value.trim() || null,
        phone: phoneInput.value.trim() || null,
        valid_from: fromInput.value,
        valid_to: toInput.value || null,
      };

      if (iban) {
        payload.payout_iban = iban;
        payload.totp_code = totp;
        payload.current_password = pwd;
      } else if (isEdit && clearIban) {
        payload.clear_payout_iban = true;
        payload.totp_code = totp;
        payload.current_password = pwd;
      }
      return { payload };
    };
  }

  formEl.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!ctx?.collect) {
      return;
    }
    errorEl.hidden = true;
    const { error, payload } = ctx.collect();
    if (error) {
      errorEl.textContent = error;
      errorEl.hidden = false;
      return;
    }
    await withButtonLock(saveBtn, async () => {
      try {
        if (ctx.owner) {
          const ownerUuid = ctx.owner.public_uuid || ctx.owner.unit_owner_uuid;
          await updateApartmentOwner(ctx.buildingUuid, ctx.apartmentUuid, ownerUuid, payload);
          showToast(t("owners_crud.updated_toast"), { variant: "success" });
        } else {
          await createApartmentOwner(ctx.buildingUuid, ctx.apartmentUuid, payload);
          showToast(t("owners_crud.created_toast"), { variant: "success" });
        }
        closeDialog(dialogEl, "saved");
        await onSaved?.();
      } catch (err) {
        if (err instanceof ApiError) {
          const rawDetail = typeof err.detail === "string" ? err.detail : "";
          if (rawDetail.includes("cannot exceed 100")) {
            const pctField = /** @type {HTMLInputElement | null} */ (formEl.querySelector("#owner-crud-pct"));
            markFieldInvalid(pctField, true);
            pctField?.focus();
            errorEl.textContent = t("owners_crud.pct_exceeds_100");
          } else {
            const detailText =
              rawDetail ||
              (Array.isArray(err.detail)
                ? err.detail.map((d) => `${(d.loc || []).slice(-1)[0] || ""}: ${d.msg || ""}`).join(" · ")
                : "");
            errorEl.textContent = detailText ? `${err.userMessage} (${detailText})` : err.userMessage;
          }
        } else {
          errorEl.textContent = t("errors.unknown_error");
        }
        errorEl.hidden = false;
      }
    });
  });

  deleteBtn.addEventListener("click", async () => {
    if (!ctx?.owner || !globalThis.confirm(t("owners_crud.delete_confirm"))) {
      return;
    }
    const ownerUuid = ctx.owner.public_uuid || ctx.owner.unit_owner_uuid;
    await withButtonLock(deleteBtn, async () => {
      try {
        await deleteApartmentOwner(ctx.buildingUuid, ctx.apartmentUuid, ownerUuid);
        showToast(t("owners_crud.deleted_toast"), { variant: "success" });
        closeDialog(dialogEl, "deleted");
        await onSaved?.();
      } catch (err) {
        errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errorEl.hidden = false;
      }
    });
  });

  return {
    openCreate({ buildingUuid, apartmentUuid, isCoOwner = false }, returnFocusTo = null) {
      ctx = { buildingUuid, apartmentUuid, owner: null, isCoOwner, collect: null };
      renderForm();
      openDialog(dialogEl, { closeOnBackdrop: true, returnFocusTo });
    },
    async openEdit({ buildingUuid, apartmentUuid, owner, isCoOwner = false }, returnFocusTo = null) {
      ctx = { buildingUuid, apartmentUuid, owner, isCoOwner, collect: null };
      renderForm();
      openDialog(dialogEl, { closeOnBackdrop: true, returnFocusTo });
      try {
        const list = await fetchApartmentOwners(buildingUuid, apartmentUuid);
        const ownerUuid = owner.public_uuid || owner.unit_owner_uuid;
        const fresh = Array.isArray(list) ? list.find((it) => it.public_uuid === ownerUuid) : null;
        if (fresh && dialogEl.open && ctx?.owner === owner) {
          renderForm(fresh);
        }
      } catch {
        // Keep summary prefill if detail fetch fails
      }
    },
    async openLink({ buildingUuid, apartmentUuid, referenceDate }, returnFocusTo = null) {
      const linkContext = { buildingUuid, apartmentUuid, focusEmail: true, owner: null, collect: null };
      ctx = linkContext;
      titleEl.textContent = t("owners_crud.link_title");
      saveBtn.hidden = deleteBtn.hidden = true;
      setChildren(bodyHost, [createEl("p", { role: "status", text: t("owners_crud.link_loading") })]);
      openDialog(dialogEl, { closeOnBackdrop: true, returnFocusTo });
      try {
        const owners = await fetchApartmentOwners(buildingUuid, apartmentUuid);
        if (!dialogEl.open || ctx !== linkContext) return;
        const currentOwners = owners.filter((owner) =>
          (!owner.valid_from || owner.valid_from <= referenceDate) &&
          (!owner.valid_to || owner.valid_to >= referenceDate),
        );
        const unlinked = currentOwners.filter((owner) => !owner.email);
        const openForm = (owner) => {
          ctx = { ...linkContext, owner, isCoOwner: currentOwners.length > 1 };
          renderForm();
          bodyHost.querySelector("#owner-crud-email")?.focus();
        };
        if (!currentOwners.length) {
          openForm(null);
        } else if (unlinked.length === 1) {
          openForm(unlinked[0]);
        } else if (unlinked.length) {
          setChildren(bodyHost, [
            createEl("p", { text: t("owners_crud.link_choose_owner") }),
            ...unlinked.map((owner) => createEl("button", {
              type: "button", className: "btn btn-secondary", text: owner.full_name,
              onClick: () => openForm(owner),
            })),
          ]);
          bodyHost.querySelector("button")?.focus();
        } else {
          setChildren(bodyHost, [createEl("p", { role: "status", text: t("owners_crud.link_already_set") })]);
        }
      } catch (err) {
        if (!dialogEl.open || ctx !== linkContext) return;
        setChildren(bodyHost, [createEl("p", {
          role: "alert", className: "alert alert-danger",
          text: err instanceof ApiError ? err.userMessage : t("errors.unknown_error"),
        })]);
      }
    },
    close() {
      closeDialog(dialogEl, "close");
    },
    destroy() {
      teardown();
      dialogEl.remove();
    },
  };
}
