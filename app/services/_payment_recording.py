"""Record and replay payments and serialize their audited ledger snapshots."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.domain.building import ApartmentRecord, BuildingRecord, LeasePayerRecord, LeaseRecord
from app.domain.ledger import (
    ActualPayerRef,
    CommonChargeAssessmentRecord,
    FinancialRelationshipKey,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.domain.rent import RentChargeRecord
from app.engines._common import EngineValidationError, currency_minor_units, quantize_money, to_decimal
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, PolicyTarget
from app.services import _payment_allocations as _alloc
from app.services import _payment_auth as _auth
from app.services import _payment_reconcile as _reconcile
from app.services._payment_auth import (
    ALLOWED_PAYER_TYPES,
    ALLOWED_TARGET_TYPES,
    PaymentActorScope,
    PaymentAllocationView,
    PaymentConflictError,
    PaymentTargetType,
    PaymentValidationError,
    PaymentView,
)
from app.services._property_auth import normalize_uuid_or_404, resolve_org_and_user
from app.services._payment_replay import (
    compute_request_fingerprint, deserialize_replay_view, serialize_payment_view,
)

_ONE_FX = Decimal("1.000000")
_IDEMPOTENCY_AUDIT_ACTIONS = frozenset({"quick_payment_recorded", "payment_recorded"})


def payment_amount(value: Decimal | int | str | float, currency: str, *, credit: bool = False) -> Decimal:
    """Reject fractions of a minor unit before calculating or fingerprinting a receipt."""
    try:
        raw = to_decimal(value)
        amount = quantize_money(raw, currency=currency)
    except EngineValidationError as exc:
        raise PaymentValidationError(str(exc)) from exc
    if amount != raw or amount < 0 or (not credit and amount == 0):
        raise PaymentValidationError(f"Invalid payment amount for {currency}.")
    return amount


def _check_idempotent_replay(
    service, *, actor: ActorContext, org_id: int, actor_user_id: int, idempotency_key: str,
    fingerprint: str, ip_address: str | None, operation: str,
) -> PaymentView | None:
    uuid = service._ledger_repo.payment_request_uuid(operation, idempotency_key, organization_id=org_id)
    if uuid is None:
        return None
    creator, payload = service._ledger_repo.payment_request(uuid, operation, organization_id=org_id)
    if creator != actor_user_id:
        raise SiloAccessDeniedError("Target not found.")
    if service._ledger_repo.get_payment_by_uuid(uuid, organization_id=org_id) is None:
        raise PaymentConflictError("The original payment was deleted.")
    _, _, payment, _, _, allocs = service._load_authorized_payment(
        actor, uuid, ip_address=ip_address, submitting=True,
    )
    if payload.get("request_fingerprint") != fingerprint:
        raise PaymentConflictError("Idempotency-Key was already used with a different request payload.")
    original = payload["payment_snapshot"]
    current = service._ledger_repo.payment_snapshot(uuid, organization_id=org_id)
    replay_keys = (
        "payment_domain", "base_currency", "amount_base", "credit_amount",
        "payment_date", "payment_method", "notes", "reference_code",
    )
    if current is None or any(current.get(k) != original.get(k) for k in replay_keys):
        raise PaymentConflictError("Payment changed after recording.")
    replay = deserialize_replay_view(payment=payment, snapshot=original, idempotency_key=idempotency_key)
    records = {a.public_uuid: a for a in allocs}
    if len(records) != len(replay.allocations) or any(
        a.allocation.public_uuid not in records
        or records[a.allocation.public_uuid].allocated_amount != a.allocation.allocated_amount
        or records[a.allocation.public_uuid].payment_domain != a.allocation.payment_domain
        or records[a.allocation.public_uuid].target_type != a.allocation.target_type
        for a in replay.allocations
    ):
        raise PaymentConflictError("Payment allocations changed after recording.")
    return replace(replay, allocations=tuple(
        replace(a, allocation=records[a.allocation.public_uuid]) for a in replay.allocations
    ))


def _beneficiary_amounts(
    service, payment: PaymentRecord, charge: RentChargeRecord, installment: Decimal,
) -> dict[str, str]:
    """Apportion minor units against the issued rights left by other verified receipts."""
    assert service._rent_repo is not None and charge.id is not None
    org_id = payment.organization_id
    rights = service._rent_repo.list_charge_beneficiaries(charge.id, organization_id=org_id)
    remaining = {right.public_uuid: right.amount_expected for right in rights}
    if not rights or sum(remaining.values()) != charge.amount_due:
        raise PaymentConflictError("Rent beneficiary rights require review.")
    for amount, split in service._ledger_repo.verified_rent_splits(
        charge.id, organization_id=org_id, exclude_payment=payment.public_uuid,
    ):
        if not split.keys() <= remaining.keys() or sum(map(Decimal, split.values())) != amount:
            raise PaymentConflictError("Rent receipt history requires review.")
        for key, value in split.items():
            remaining[key] -= Decimal(value)
    unit = Decimal(1).scaleb(-currency_minor_units(charge.currency))
    if installment % unit or any(value < 0 or value % unit for value in remaining.values()):
        raise PaymentConflictError("Invalid precision for rent beneficiary rights.")
    weights = {key: int(value / unit) for key, value in remaining.items()}
    total = sum(weights.values())
    units = int(installment / unit)
    if not 0 < units <= total:
        raise PaymentConflictError("Insufficient remaining beneficiary rights.")
    quotas = {key: divmod(units * weight, total) for key, weight in weights.items()}
    amounts = {key: count * unit for key, (count, _) in quotas.items()}
    extra = units - sum(count for count, _ in quotas.values())
    for key in sorted(quotas, key=lambda k: quotas[k][1], reverse=True)[:extra]:
        amounts[key] += unit
    return {key: str(value) for key, value in amounts.items()}


def payment_snapshot(service, view: PaymentView, previous: Mapping[str, Any] | None = None) -> dict[str, Any]:
    payment = view.payment
    credit = payment.amount_base - sum((a.allocation.allocated_amount for a in view.allocations), Decimal(0))
    if credit < 0:
        raise PaymentConflictError("Allocations exceed the receipt.")
    snapshot = serialize_payment_view(view)
    old = {a["public_uuid"]: a for a in (previous or {}).get("allocations", ())}
    for item, line in zip(snapshot["allocations"], view.allocations, strict=True):
        allocation = line.allocation
        if (
            payment.verification_status == "verified"
            and allocation.payment_domain == "rent"
            and allocation.target_type == "rent"
        ):
            assert service._rent_repo is not None and line.target_uuid
            org_id = payment.organization_id
            charge = service._rent_repo.get_rent_charge_by_uuid(line.target_uuid, organization_id=org_id)
            if charge is None or charge.id is None or charge.currency != payment.base_currency:
                raise PaymentConflictError("Rent charge unavailable.")
            prior = old.get(allocation.public_uuid, {})
            if "rent_previous_verified_paid" in prior:
                item["rent_previous_verified_paid"] = prior["rent_previous_verified_paid"]
            else:
                earlier = service._rent_repo.list_payments_by_charge_ids((charge.id,), organization_id=org_id)
                item["rent_previous_verified_paid"] = str(quantize_money(sum((
                    entry.allocated_amount for receipt, entry in earlier
                    if receipt.id != payment.id and receipt.verification_status == "verified"
                    and receipt.lease_id == payment.lease_id and receipt.apartment_id == payment.apartment_id
                    and receipt.building_id == payment.building_id and receipt.base_currency == charge.currency
                    and receipt.lease_payer_id == entry.lease_payer_id == allocation.lease_payer_id
                    and entry.target_type == "rent" and entry.payment_domain == "rent" and entry.allocated_amount > 0
                    and entry.rent_charge_payer_id == allocation.rent_charge_payer_id
                ), Decimal(0)), currency=charge.currency))
            if prior.get("beneficiary_amounts") and Decimal(prior["allocated_amount"]) == allocation.allocated_amount:
                item["beneficiary_amounts"] = prior["beneficiary_amounts"]
            else:
                item["beneficiary_amounts"] = _beneficiary_amounts(service, payment, charge, allocation.allocated_amount)
    return snapshot


def _resolve_mixed_scope_and_collector(
    service, *, actor: ActorContext, user_id: int, scope: PaymentActorScope,
    building: BuildingRecord, apartment: ApartmentRecord,
    apt_leases: Sequence[LeaseRecord], now: datetime,
) -> tuple[PaymentActorScope, str, bool]:
    """Return ``(planning_scope, collector_key, is_dual_silo)`` for mixed target selections."""
    assert building.id is not None and apartment.id is not None
    if scope.is_tenant:
        return scope, f"tenant_combined:{building.id}:{apartment.id}", False
    try:
        service._policy_engine.evaluate_dual_silo(
            actor, PolicyTarget(building.public_uuid, apartment.public_uuid),
            AccessMode.WRITE, as_of=now, session_roles_only=True,
        )
    except SiloAccessDeniedError:
        if scope.is_building_admin and not scope.is_owner:
            return scope, f"building:{building.id}", False
        return scope, f"single_actor:{building.id}:{user_id}", False
    return (
        PaymentActorScope(
            is_building_admin=True,
            is_owner=True,
            is_tenant=False,
            accessible_leases=tuple(apt_leases),
            accessible_lease_ids=frozenset(),
            is_org_admin=False,
        ),
        f"dual_silo:{building.id}:{apartment.id}:{user_id}",
        True,
    )


def _resolve_beneficiaries(
    service, *, org_id: int, apt_id: int, allocations: Sequence[PaymentAllocationRecord],
    surplus_relationship: FinancialRelationshipKey | None = None,
) -> tuple[set[tuple[str, int | None]], str, int | None]:
    """Collect target beneficiaries and derive single-beneficiary payment header fields."""
    bens: set[tuple[str, int | None]] = set()
    for rec in allocations:
        if rec.target_type == "rent":
            if service._rent_repo is None or rec.rent_charge_payer_id is None:
                continue
            charge_uuid = service._ledger_repo.rent_targets(
                (rec.rent_charge_payer_id,), organization_id=org_id,
            ).get(rec.rent_charge_payer_id)
            charge = (
                service._rent_repo.get_rent_charge_by_uuid(charge_uuid, organization_id=org_id)
                if charge_uuid else None
            )
            if charge is not None and charge.id is not None:
                for right in service._rent_repo.list_charge_beneficiaries(charge.id, organization_id=org_id):
                    bens.add(("unit_owner", right.beneficiary_id))
        elif rec.target_type == "specific_bill":
            bill = (
                service._ledger_repo.get_expense_bill_by_id(rec.expense_bill_id, organization_id=org_id)
                if rec.expense_bill_id is not None else None
            )
            if bill is not None:
                bens.add((bill.beneficiary_type, bill.beneficiary_unit_owner_id))
        else:
            bens.add(("building", None))

    if not bens and surplus_relationship is not None:
        bens.add((
            surplus_relationship.beneficiary_type,
            None if surplus_relationship.beneficiary_type == "building" else surplus_relationship.beneficiary_id,
        ))
    if len(bens) == 1:
        b_type, b_owner_id = next(iter(bens))
        if b_type == "unit_owner" and b_owner_id is not None:
            apt_owner_ids = {
                o.id for o in service._building_repo.list_unit_owners_for_apartment(
                    apt_id, organization_id=org_id, active_only=False,
                )
                if o.id is not None
            }
            if b_owner_id in apt_owner_ids:
                return bens, "unit_owner", b_owner_id
    return bens, "building", None


def _resolve_target_apartment(
    service, *, org_id: int, building_uuid: str | None, apartment_uuid: str | None, lease_uuid: str | None
) -> tuple[BuildingRecord, ApartmentRecord]:
    if apartment_uuid is None and lease_uuid is None:
        raise PaymentValidationError("Either apartment_uuid or lease_uuid must be provided.")
    if apartment_uuid is not None:
        apt = service._building_repo.get_apartment_by_uuid(normalize_uuid_or_404(apartment_uuid), organization_id=org_id)
        if apt is None or apt.id is None or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
    else:
        assert lease_uuid is not None
        lease = service._building_repo.get_lease_by_uuid(normalize_uuid_or_404(lease_uuid), organization_id=org_id)
        if lease is None or lease.id is None:
            raise SiloAccessDeniedError("Target not found.")
        apt = service._building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org_id)
        if apt is None or apt.id is None or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")

    bld = service._building_repo.get_building_by_id(apt.building_id, organization_id=org_id)
    if bld is None or bld.id is None or not bld.is_active:
        raise SiloAccessDeniedError("Target not found.")
    if building_uuid is not None and bld.public_uuid != normalize_uuid_or_404(building_uuid):
        raise SiloAccessDeniedError("Target not found.")
    return bld, apt


def record_payment(
    service, actor: ActorContext, *, apartment_uuid: str | None = None, building_uuid: str | None = None,
    amount: Decimal | int | str | float, payment_date: date | None = None,
    payment_method: str = "bank_transfer", currency: str | None = None,
    target_type: PaymentTargetType = "mixed", target_uuid: str | None = None,
    selected_amounts: Mapping[str, Decimal | int | str | float] | None = None,
    credit_amount: Decimal | int | str | float = 0,
    year: int | None = None, month: int | None = None, payer_type: str | None = None,
    lease_uuid: str | None = None, lease_payer_uuid: str | None = None,
    unit_owner_uuid: str | None = None, reference_code: str | None = None,
    actual_payer_name: str | None = None,
    notes: str | None = None, idempotency_key: str | None = None,
    audit_action: str = "payment_recorded", ip_address: str | None = None,
) -> PaymentView:
    """Authorize, validate, idempotently record, allocate, reconcile & audit a payment."""
    norm_idem_key = _auth.normalize_idempotency_key(idempotency_key)
    if audit_action not in _IDEMPOTENCY_AUDIT_ACTIONS:
        raise PaymentValidationError("Unknown payment operation.")
    cleaned_method = _auth.validate_payment_method(payment_method)
    if target_type not in ALLOWED_TARGET_TYPES:
        raise PaymentValidationError(f"Unsupported target_type {target_type!r}.")
    if payer_type is not None and payer_type not in ALLOWED_PAYER_TYPES:
        raise PaymentValidationError(f"Unsupported payer_type {payer_type!r}.")
    cleaned_target_uuid = _auth.clean_optional_str(target_uuid, max_len=64, field_name="target_uuid")
    cleaned_lp_uuid = _auth.clean_optional_str(lease_payer_uuid, max_len=64, field_name="lease_payer_uuid")
    cleaned_own_uuid = _auth.clean_optional_str(unit_owner_uuid, max_len=64, field_name="unit_owner_uuid")
    cleaned_ref = _auth.clean_optional_str(reference_code, max_len=128, field_name="reference_code")
    cleaned_notes = _auth.clean_optional_str(notes, max_len=2000, field_name="notes")
    payer_name = _auth.clean_optional_str(actual_payer_name, max_len=200, field_name="actual_payer_name")
    if cleaned_lp_uuid and cleaned_own_uuid:
        raise PaymentValidationError("Cannot specify both lease_payer_uuid and unit_owner_uuid.")

    org, user, _ = resolve_org_and_user(actor=actor, iam_repo=service._iam_repo)
    assert org.id is not None and user.id is not None
    now = service._now()
    effective_date = payment_date or now.date()

    bld, apt = _resolve_target_apartment(service,
        org_id=org.id, building_uuid=building_uuid, apartment_uuid=apartment_uuid, lease_uuid=lease_uuid
    )
    assert bld.id is not None and apt.id is not None
    _auth.validate_currency(currency, expected=bld.base_currency)
    parsed_amount = payment_amount(amount, bld.base_currency)
    credit = payment_amount(credit_amount, bld.base_currency, credit=True)
    selection = None
    if selected_amounts is not None:
        if not isinstance(selected_amounts, Mapping) or not selected_amounts or cleaned_target_uuid:
            raise PaymentValidationError("Provide either one target or an allocation map.")
        selection = {
            normalize_uuid_or_404(key): payment_amount(value, bld.base_currency)
            for key, value in selected_amounts.items()
        }
        if len(selection) != len(selected_amounts):
            raise PaymentValidationError("Duplicate payment target.")

    apt_leases = service._building_repo.list_leases_for_apartment(apt.id, organization_id=org.id)
    selected_lease = None
    if lease_uuid is not None:
        norm_ls_uuid = normalize_uuid_or_404(lease_uuid)
        selected_lease = next((lease for lease in apt_leases if lease.public_uuid == norm_ls_uuid), None)
        if selected_lease is None:
            raise SiloAccessDeniedError("Target not found.")

    scope_target: PaymentTargetType = (
        "common_charge_assessment" if target_type == "mixed" and selection is None else target_type
    )
    scope = _auth.resolve_payment_actor_scope(
        actor=actor, building=bld, apartment=apt, target_type=scope_target,
        apt_leases=apt_leases, policy_engine=service._policy_engine, building_repo=service._building_repo, user_id=user.id,
        now=now, ip_address=ip_address,
    )
    if scope.is_tenant and (payer_type not in {None, *_auth.TENANT_PAYMENT_ROLES} or cleaned_own_uuid is not None):
        raise SiloAccessDeniedError("Target not found.")
    selected_payer = None
    if cleaned_lp_uuid is not None:
        selected_payer = service._building_repo.get_lease_payer_by_uuid(
            normalize_uuid_or_404(cleaned_lp_uuid), organization_id=org.id,
        )
        if (
            selected_payer is None or selected_payer.lease_id not in {lease.id for lease in apt_leases}
            or (scope.is_tenant and selected_payer.id not in scope.accessible_payer_ids)
            or (selected_lease is not None and selected_payer.lease_id != selected_lease.id)
        ):
            raise SiloAccessDeniedError("Target not found.")

    fingerprint = compute_request_fingerprint(
        apartment_uuid=apt.public_uuid, amount=parsed_amount, currency=bld.base_currency,
        effective_date=payment_date or date.min, use_default_date=payment_date is None,
        payment_method=cleaned_method, target_type=target_type, target_uuid=cleaned_target_uuid,
        selected_amounts=selection, credit_amount=credit, year=year, month=month,
        payer_type=payer_type, lease_payer_uuid=cleaned_lp_uuid,
        unit_owner_uuid=cleaned_own_uuid, reference_code=cleaned_ref, notes=cleaned_notes,
        lease_uuid=selected_lease.public_uuid if selected_lease else None,
        actual_payer_name=payer_name,
    )
    if norm_idem_key is not None:
        replay = _check_idempotent_replay(service,
            actor=actor, org_id=org.id, actor_user_id=user.id, idempotency_key=norm_idem_key,
            fingerprint=fingerprint, ip_address=ip_address, operation=audit_action,
        )
        if replay is not None:
            return replay

    req_year, req_month, period_start, period_end = _auth.resolve_period_bounds(
        year=year, month=month, reference_date=effective_date
    )
    lease_id_filter = selected_lease.id if selected_lease else selected_payer.lease_id if selected_payer else None
    is_dual_silo = False
    if target_type == "rent":
        rent_leases = scope.accessible_leases if scope.is_tenant else apt_leases
        plan = _alloc.plan_rent_target(
            rent_repo=service._rent_repo, org_id=org.id, scope=scope,
            ledger_repo=service._ledger_repo, building_id=bld.id, credit_amount=credit, selected_amounts=selection,
            leases=tuple(lease for lease in rent_leases if lease_id_filter is None or lease.id == lease_id_filter),
            target_uuid=cleaned_target_uuid, lease_payer_id=selected_payer.id if selected_payer else None,
            period_start=period_start, period_end=period_end, amount=parsed_amount, currency=bld.base_currency,
        )
    else:
        owner_id = None
        if cleaned_own_uuid:
            owner = service._building_repo.get_unit_owner_by_uuid(
                normalize_uuid_or_404(cleaned_own_uuid), organization_id=org.id,
            )
            if owner is None or owner.id is None or owner.apartment_id != apt.id:
                raise SiloAccessDeniedError("Target not found.")
            owner_id = owner.id
        if target_type == "mixed" and selection is not None:
            mixed_scope, collector_key, is_dual_silo = _resolve_mixed_scope_and_collector(
                service, actor=actor, user_id=user.id, scope=scope, building=bld,
                apartment=apt, apt_leases=apt_leases, now=now,
            )
            plan = _alloc.plan_combined_allocations(
                selected_amounts=selection, amount=parsed_amount, apt=apt, building=bld,
                org_id=org.id, scope=mixed_scope, ledger_repo=service._ledger_repo,
                building_repo=service._building_repo, rent_repo=service._rent_repo,
                apt_leases=apt_leases, collector_key=collector_key,
                lease_id_filter=lease_id_filter,
                payer_id=selected_payer.id if selected_payer else None,
                owner_id=owner_id, payer_type=payer_type, credit_amount=credit,
            )
        else:
            plan = _alloc.plan_payment_allocations(
                target_type=target_type, target_uuid=cleaned_target_uuid, req_year=req_year, req_month=req_month,
                amount=parsed_amount, apt=apt, building=bld, org_id=org.id, scope=scope,
                ledger_repo=service._ledger_repo, apt_leases=apt_leases, building_repo=service._building_repo,
                credit_amount=credit, selected_amounts=selection, lease_id_filter=lease_id_filter,
                payer_id=selected_payer.id if selected_payer else None, owner_id=owner_id, payer_type=payer_type,
            )

    tenant_role = actor.active_role if scope.is_tenant else None
    eff_payer_type = payer_type or tenant_role or plan.inferred_payer_type or ("tenant" if apt_leases else "owner")
    if (
        ((eff_payer_type == "owner") != (plan.inferred_payer_type == "owner"))
        or (eff_payer_type == "owner" and selected_payer is not None)
        or (eff_payer_type != "owner" and cleaned_own_uuid is not None)
    ):
        raise SiloAccessDeniedError("Target not found.")

    lease_id, lease_payer_id, unit_owner_id = _resolve_payer_fks(service,
        org_id=org.id, apt_id=apt.id, eff_payer_type=eff_payer_type, plan=plan,
        scope=scope, apt_leases=apt_leases, effective_date=effective_date,
        period_start=period_start, period_end=period_end,
        selected_payer=selected_payer, selected_lease=selected_lease,
    )

    domains = {line.record.payment_domain for line in plan.lines}
    if len(domains) > 1:
        payment_domain = "combined"
    elif len(domains) == 1:
        payment_domain = next(iter(domains))
    elif plan.payment_domain in {"common_charges", "private_bill", "rent"}:
        payment_domain = plan.payment_domain
    else:
        raise PaymentValidationError("Cannot determine payment domain.")

    allocations = tuple(
        replace(
            line.record,
            lease_payer_id=line.record.lease_payer_id or (lease_payer_id if line.record.unit_owner_id is None else None),
            unit_owner_id=line.record.unit_owner_id or (unit_owner_id if line.record.lease_payer_id is None else None),
        )
        for line in plan.lines
    )
    target_beneficiaries, ben_type, ben_owner_id = _resolve_beneficiaries(
        service, org_id=org.id, apt_id=apt.id, allocations=allocations,
        surplus_relationship=plan.surplus_relationship,
    )
    verification_status = "pending_review" if scope.is_tenant else "verified"
    draft = PaymentRecord(
        organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
        payment_domain=payment_domain,
        idempotency_operation=audit_action, idempotency_key=norm_idem_key,
        lease_id=lease_id, lease_payer_id=lease_payer_id, unit_owner_id=unit_owner_id,
        payer_type=eff_payer_type, payment_date=effective_date, payment_method=cleaned_method,
        currency_original=bld.base_currency, amount_original=parsed_amount,
        exchange_rate_to_base=_ONE_FX, base_currency=bld.base_currency, amount_base=parsed_amount,
        verification_status=verification_status, reference_code=cleaned_ref, notes=cleaned_notes,
        recorded_by_user_id=user.id,
        actual_payer=ActualPayerRef(payer_name, party_kind="other") if payer_name else None,
        beneficiary_type=ben_type, beneficiary_unit_owner_id=ben_owner_id,
    )
    service._authorize_targets(
        actor, draft, allocations, bld, apt, now=now, ip_address=ip_address,
        submitting=True, actor_user_id=user.id,
    )
    if (
        target_type == "mixed"
        and selection is not None
        and not is_dual_silo
        and not scope.is_tenant
        and len(target_beneficiaries) > 1
    ):
        raise PaymentValidationError("All targets in a receipt must share one eligible collector.")
    created_pmt = service._ledger_repo.create_payment(draft)
    assert created_pmt.id is not None

    alloc_views: list[PaymentAllocationView] = []
    touched_assessments: dict[int, CommonChargeAssessmentRecord] = {}
    for line, rec in zip(plan.lines, allocations, strict=True):
        created_alloc = service._ledger_repo.create_payment_allocation(replace(rec, payment_id=created_pmt.id))
        alloc_views.append(
            PaymentAllocationView(
                allocation=created_alloc,
                target_uuid=line.target_uuid,
                assessment_uuid=line.target_uuid if created_alloc.target_type == "common_charge_assessment" else None,
                expense_bill_uuid=(
                    line.expense_bill_uuid or line.target_uuid
                    if created_alloc.target_type == "specific_bill"
                    else None
                ),
                expense_allocation_uuid=line.expense_allocation_uuid,
            )
        )
        if line.assessment is not None and line.assessment.id is not None:
            touched_assessments[line.assessment.id] = line.assessment

    view = service._build_view(
        org_id=org.id, building=bld, apartment=apt, payment=created_pmt,
        allocations=tuple(alloc_views), idempotency_key=norm_idem_key, idempotent_replay=False,
    )
    if verification_status == "verified":
        if touched_assessments:
            _reconcile.reconcile_assessments_and_statements(
                ledger_repo=service._ledger_repo, building_id=bld.id, org_id=org.id,
                touched_assessments=touched_assessments, finance_repo=service._finance_repo,
            )
        _reconcile.reconcile_expense_allocations(
            ledger_repo=service._ledger_repo, org_id=org.id, before_payment=None, after_payment=view,
            finance_repo=service._finance_repo,
        )
        if (
            service._finance_repo is not None
            and plan.credit_amount > Decimal("0")
            and plan.surplus_relationship is not None
        ):
            _reconcile.sync_payment_surplus_credit_source(
                finance_repo=service._finance_repo,
                org_id=org.id,
                user_id=user.id,
                payment_view=view,
                relationship=plan.surplus_relationship,
                credit_amount=plan.credit_amount,
                source_type="overpayment" if plan.lines else "prepayment",
                idempotency_key=f"pmt-surplus:{created_pmt.public_uuid}",
            )
        _reconcile.sync_oil_move_in_reserve_entries(
            ledger_repo=service._ledger_repo, building_repo=service._building_repo,
            org_id=org.id, user_id=user.id, payment_view=view,
        )
    snapshot = payment_snapshot(service, view)
    service._audit(
        org_id=org.id, user_id=user.id, action=audit_action, entity_uuid=created_pmt.public_uuid, ip=ip_address,
        new_val={
            "idempotency_key": norm_idem_key,
            "request_fingerprint": fingerprint,
            "credit_amount": str(plan.credit_amount),
            "payment_snapshot": snapshot,
        },
    )
    return view


def _resolve_payer_fks(
    service, *, org_id: int, apt_id: int, eff_payer_type: str, plan: _alloc.AllocationPlan,
    scope: PaymentActorScope, apt_leases: Sequence[LeaseRecord], effective_date: date,
    period_start: date, period_end: date, selected_payer: LeasePayerRecord | None,
    selected_lease: LeaseRecord | None,
) -> tuple[int | None, int | None, int | None]:
    if eff_payer_type == "owner":
        unit_owner_id = plan.inferred_owner_id
        if unit_owner_id is None:
            owners = [
                o for o in service._building_repo.list_unit_owners_for_apartment(apt_id, organization_id=org_id, active_only=True)
                if o.id is not None and _alloc.is_owner_active_on(o, effective_date) and o.ownership_type != "bare_ownership"
            ]
            if len(owners) == 1:
                unit_owner_id = owners[0].id
        return None, None, unit_owner_id

    if not scope.is_tenant and selected_payer is None and selected_lease is None and plan.lines and all(
        line.record.target_type == "common_charge_assessment" and line.record.lease_payer_id is None
        for line in plan.lines
    ) and plan.inferred_lease_id is None:
        return None, None, None

    lease_id = plan.inferred_lease_id
    requested_lease_id = selected_lease.id if selected_lease else selected_payer.lease_id if selected_payer else None
    if lease_id is not None and requested_lease_id is not None and lease_id != requested_lease_id:
        raise SiloAccessDeniedError("Target not found.")
    lease_id = lease_id or requested_lease_id
    if lease_id is None:
        candidates = scope.accessible_leases if scope.is_tenant else apt_leases
        picked = _alloc.pick_lease_for_period(candidates, period_start=period_start, period_end=period_end)
        lease_id = picked.id if picked is not None else None
    lease_payer_id = selected_payer.id if selected_payer else plan.inferred_lease_payer_id
    if lease_payer_id is None and scope.is_tenant:
        assigned_ids = {line.record.lease_payer_id for line in plan.lines if line.record.lease_payer_id is not None}
        if len(assigned_ids) == 1:
            lease_payer_id = assigned_ids.pop()
    if lease_payer_id is None and lease_id is not None:
        payers = service._building_repo.list_lease_payers(lease_id, organization_id=org_id, active_only=True)
        if scope.is_tenant:
            own = [p for p in payers if p.id in scope.accessible_payer_ids]
            lease_payer_id = own[0].id if len(own) == 1 else None
        elif len(payers) == 1:
            lease_payer_id = payers[0].id
    return lease_id, lease_payer_id, None
