"""Simplified recurring expense templates and occurrence generator.

Zero framework, database, or repository dependencies.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from app.domain.ledger import ExpenseBillRecord
from app.engines._billing_rules import (
    VALID_PAYER_RESPONSIBILITIES,
    clamped_date,
    validate_day_of_month,
    validate_expense_bill,
    validate_period_bounds,
    ym_from_index,
    ym_index,
)
from app.engines._common import EngineValidationError, quantize_money, to_decimal


@dataclass(frozen=True, slots=True)
class RecurringWindow:
    """Inclusive (year, month) window during which a recurring expense may generate bills."""

    start_year: int
    start_month: int
    end_year: int
    end_month: int


@dataclass(frozen=True, slots=True)
class RecurringExpenseTemplate:
    """Simplified recurring expense schedule reusing the bill's own title (no separate rule title)."""

    organization_id: int
    building_id: int
    title: str
    amount_base: Decimal
    start_year: int
    start_month: int
    interval_months: int = 1
    end_year: int | None = None
    end_month: int | None = None
    windows: tuple[RecurringWindow, ...] = ()
    apartment_id: int | None = None
    allocation_profile_id: int | None = None
    category: str = "general"
    payer_responsibility: str = "tenant"
    include_in_monthly_sheet: bool = True
    track_settlement: bool = False
    bill_day: int | None = None
    due_day: int | None = None
    reminder_day: int | None = None
    reminder_days_before_due: int | None = None
    omit_bill_date_for_future: bool = True
    provider_name: str | None = None
    currency_original: str = "EUR"
    amount_original: Decimal | None = None
    exchange_rate_to_base: Decimal = Decimal("1.0000")
    base_currency: str = "EUR"
    notes: str | None = None


def recurring_template_from_bill(
    bill: ExpenseBillRecord,
    *,
    interval_months: int = 1,
    end_year: int | None = None,
    end_month: int | None = None,
    windows: Sequence[RecurringWindow] = (),
    bill_day: int | None = None,
    due_day: int | None = None,
    reminder_day: int | None = None,
    reminder_days_before_due: int | None = None,
    omit_bill_date_for_future: bool = True,
) -> RecurringExpenseTemplate:
    """Build a simplified recurring template directly from an ``ExpenseBillRecord`` without a separate rule title."""
    return RecurringExpenseTemplate(
        organization_id=bill.organization_id,
        building_id=bill.building_id,
        title=bill.title,
        amount_base=bill.amount_base,
        start_year=bill.billing_year,
        start_month=bill.billing_month,
        interval_months=interval_months,
        end_year=end_year,
        end_month=end_month,
        windows=tuple(windows),
        apartment_id=bill.apartment_id,
        allocation_profile_id=bill.allocation_profile_id,
        category=bill.category,
        payer_responsibility=bill.payer_responsibility,
        include_in_monthly_sheet=bill.include_in_monthly_sheet,
        track_settlement=bill.track_settlement,
        bill_day=bill_day if bill_day is not None else (bill.bill_date.day if bill.bill_date else None),
        due_day=due_day if due_day is not None else (bill.due_date.day if bill.due_date else None),
        reminder_day=reminder_day,
        reminder_days_before_due=reminder_days_before_due,
        omit_bill_date_for_future=omit_bill_date_for_future,
        provider_name=bill.provider_name,
        currency_original=bill.currency_original,
        amount_original=bill.amount_original,
        exchange_rate_to_base=bill.exchange_rate_to_base,
        base_currency=bill.base_currency,
        notes=bill.notes,
    )


def _validate_recurring_template(template: RecurringExpenseTemplate) -> tuple[int, int | None]:
    if not isinstance(template.title, str) or not template.title.strip():
        raise EngineValidationError("Recurring expense template title must not be empty")
    if (
        isinstance(template.interval_months, bool)
        or not isinstance(template.interval_months, int)
        or template.interval_months < 1
    ):
        raise EngineValidationError(
            f"interval_months must be an integer >= 1, got {template.interval_months!r}"
        )
    if template.payer_responsibility not in VALID_PAYER_RESPONSIBILITIES:
        raise EngineValidationError(
            f"Unsupported payer_responsibility {template.payer_responsibility!r}"
        )
    if template.include_in_monthly_sheet and template.track_settlement:
        raise EngineValidationError("Monthly-sheet recurring expenses cannot enable track_settlement=True")
    if to_decimal(template.amount_base, field_name="amount_base") < 0:
        raise EngineValidationError("Recurring expense amount_base must be non-negative")
    if to_decimal(template.exchange_rate_to_base, field_name="exchange_rate_to_base") <= 0:
        raise EngineValidationError("Recurring expense exchange_rate_to_base must be positive")
    if (
        template.amount_original is not None
        and to_decimal(template.amount_original, field_name="amount_original") < 0
    ):
        raise EngineValidationError("Recurring expense amount_original must be non-negative")

    validate_period_bounds(template.start_year, template.start_month, label="start")
    start_idx = ym_index(template.start_year, template.start_month)

    end_idx: int | None = None
    if (template.end_year is None) != (template.end_month is None):
        raise EngineValidationError("end_year and end_month must either both be provided or both be None")
    if template.end_year is not None and template.end_month is not None:
        validate_period_bounds(template.end_year, template.end_month, label="end")
        end_idx = ym_index(template.end_year, template.end_month)
        if end_idx < start_idx:
            raise EngineValidationError("Recurring end period cannot precede start period")

    for idx, win in enumerate(template.windows):
        validate_period_bounds(win.start_year, win.start_month, label=f"windows[{idx}].start")
        validate_period_bounds(win.end_year, win.end_month, label=f"windows[{idx}].end")
        if ym_index(win.end_year, win.end_month) < ym_index(win.start_year, win.start_month):
            raise EngineValidationError(f"Recurring window[{idx}] end period precedes start period")

    validate_day_of_month(template.bill_day, field_name="bill_day")
    validate_day_of_month(template.due_day, field_name="due_day")
    validate_day_of_month(template.reminder_day, field_name="reminder_day")
    if template.reminder_day is not None and template.reminder_days_before_due is not None:
        raise EngineValidationError("Specify at most one of reminder_day or reminder_days_before_due")
    if template.reminder_days_before_due is not None:
        if (
            isinstance(template.reminder_days_before_due, bool)
            or not isinstance(template.reminder_days_before_due, int)
            or template.reminder_days_before_due < 0
        ):
            raise EngineValidationError(
                f"reminder_days_before_due must be a non-negative integer, got {template.reminder_days_before_due!r}"
            )
    return start_idx, end_idx


def generate_recurring_expenses(
    template: RecurringExpenseTemplate,
    *,
    from_year: int,
    from_month: int,
    to_year: int,
    to_month: int,
    reference_date: date | None = None,
    existing_bills: Sequence[ExpenseBillRecord] = (),
) -> tuple[ExpenseBillRecord, ...]:
    """Generate validated ``ExpenseBillRecord`` occurrences from a simplified recurring template."""
    ref = date.today() if reference_date is None else reference_date
    if isinstance(ref, datetime) or not isinstance(ref, date):
        raise EngineValidationError(f"reference_date must be a date, got {type(ref).__name__}")

    start_idx, template_end_idx = _validate_recurring_template(template)
    validate_period_bounds(from_year, from_month, label="from")
    validate_period_bounds(to_year, to_month, label="to")

    range_start_idx = ym_index(from_year, from_month)
    range_end_idx = ym_index(to_year, to_month)
    if range_end_idx < range_start_idx:
        raise EngineValidationError("to_year/to_month cannot precede from_year/from_month")

    effective_end_idx = (
        min(range_end_idx, template_end_idx) if template_end_idx is not None else range_end_idx
    )
    if effective_end_idx < start_idx or effective_end_idx < range_start_idx:
        return ()

    norm_title = template.title.strip().lower()
    existing_keys = {
        (
            b.organization_id,
            b.building_id,
            b.billing_year,
            b.billing_month,
            b.title.strip().lower(),
            b.category.strip().lower(),
            b.payer_responsibility,
            b.apartment_id,
        )
        for b in existing_bills
    }
    window_bounds = [
        (ym_index(w.start_year, w.start_month), ym_index(w.end_year, w.end_month))
        for w in template.windows
    ]

    cur_idx = start_idx
    if cur_idx < range_start_idx:
        steps = (range_start_idx - cur_idx + template.interval_months - 1) // template.interval_months
        cur_idx += steps * template.interval_months

    generated: list[ExpenseBillRecord] = []
    while cur_idx <= effective_end_idx:
        if window_bounds and not any(lo <= cur_idx <= hi for lo, hi in window_bounds):
            cur_idx += template.interval_months
            continue

        year, month = ym_from_index(cur_idx)
        key = (
            template.organization_id,
            template.building_id,
            year,
            month,
            norm_title,
            template.category.strip().lower(),
            template.payer_responsibility,
            template.apartment_id,
        )
        if key in existing_keys:
            cur_idx += template.interval_months
            continue

        is_future_period = (year, month) > (ref.year, ref.month)
        bill_date = (
            None
            if (is_future_period and template.omit_bill_date_for_future)
            else clamped_date(year, month, template.bill_day or 1)
        )
        due_date = clamped_date(year, month, template.due_day) if template.due_day is not None else None

        reminder_date: date | None = None
        if template.reminder_day is not None:
            reminder_date = clamped_date(year, month, template.reminder_day)
        elif template.reminder_days_before_due is not None:
            anchor = due_date if due_date is not None else clamped_date(year, month, 31)
            reminder_date = anchor - timedelta(days=template.reminder_days_before_due)

        candidate = ExpenseBillRecord(
            organization_id=template.organization_id,
            building_id=template.building_id,
            apartment_id=template.apartment_id,
            allocation_profile_id=template.allocation_profile_id,
            title=template.title.strip(),
            category=template.category,
            payer_responsibility=template.payer_responsibility,
            include_in_monthly_sheet=template.include_in_monthly_sheet,
            track_settlement=template.track_settlement,
            billing_year=year,
            billing_month=month,
            bill_date=bill_date,
            due_date=due_date,
            reminder_start_date=reminder_date,
            provider_name=template.provider_name,
            currency_original=template.currency_original,
            amount_original=template.amount_original,
            exchange_rate_to_base=template.exchange_rate_to_base,
            base_currency=template.base_currency,
            amount_base=quantize_money(template.amount_base, decimals=2),
            notes=template.notes,
        )
        validate_expense_bill(candidate, ref)
        generated.append(candidate)
        existing_keys.add(key)
        cur_idx += template.interval_months

    return tuple(generated)
