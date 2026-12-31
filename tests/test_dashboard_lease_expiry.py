"""Focused tests for owner-only lease expiry reminders."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app.presenters._dashboard_lease_reminders import build_lease_reminders


class Actor:
    def __init__(self, roles):
        self.active_roles = roles
        self.active_role = roles[0]

    def model_copy(self, *, update):
        return Actor(update["active_roles"])


class LeaseExpiryReminderTests(TestCase):
    NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
    TODAY = date(2026, 12, 30)

    def make_lease(self, name, days, apartment_id=1, **overrides):
        values = dict(public_uuid=name, apartment_id=apartment_id, is_active=True,
                      is_owner_occupied=False, start_date=self.TODAY - timedelta(days=100),
                      end_date=None if days is None else self.TODAY + timedelta(days=days))
        return SimpleNamespace(**(values | overrides))

    def make_scope(self, leases, role="unit_owner", writable=(1,)):
        return SimpleNamespace(effective_role=role, writable_apartment_ids=frozenset(writable),
                               visible_apartments=(SimpleNamespace(id=1, name="A1"), SimpleNamespace(id=2, name="B1")),
                               accessible_leases=tuple(leases), is_read_only=not writable)

    def project(self, roles, scopes):
        with patch("app.presenters._dashboard_lease_reminders.resolve_lease_scope", side_effect=scopes) as resolve, \
             patch("app.presenters._dashboard_lease_reminders.filing_history", return_value=[]):
            filings, expiry = build_lease_reminders(actor=Actor(roles), org_id=1,
                building=SimpleNamespace(time_zone="Europe/Athens"), building_repo=None,
                policy_engine=None, iam_repo=None, now=self.NOW)
        return expiry, resolve

    def test_owner_only_current_window_and_writable_apartment(self):
        candidates = [self.make_lease("day30", 30), self.make_lease("today", 0),
                      self.make_lease("outside", 31), self.make_lease("expired", -1),
                      self.make_lease("open", None), self.make_lease("inactive", 2, is_active=False),
                      self.make_lease("own-occupancy", 4, is_owner_occupied=True),
                      self.make_lease("other-unit", 1, apartment_id=2),
                      self.make_lease("future", 2, start_date=self.TODAY + timedelta(days=1))]
        items, _ = self.project(("unit_owner",), [self.make_scope(candidates)])
        self.assertEqual([(i.lease_uuid, i.days_remaining) for i in items], [("today", 0), ("day30", 30)])

    def test_other_active_roles_cannot_see_expiry_even_if_scope_writable(self):
        for role in ("org_admin", "building_admin", "property_manager", "tenant", "accountant"):
            with self.subTest(role=role):
                items, _ = self.project((role, "unit_owner"), [self.make_scope([self.make_lease("lease", 5)])])
                self.assertEqual(items, ())

    def test_owner_with_another_role_uses_selected_role_only(self):
        own = self.make_lease("own", 10)
        other = self.make_lease("other", 8, apartment_id=2)
        items, resolve = self.project(("unit_owner", "org_admin"), [
            self.make_scope([own, other], "org_admin", (1, 2)), self.make_scope([own, other])])
        self.assertEqual([i.lease_uuid for i in items], ["own"])
        self.assertEqual(resolve.call_args.kwargs["actor"].active_roles, ("unit_owner",))

    def test_co_owner_and_read_only(self):
        lease = self.make_lease("shared", 7)
        items, _ = self.project(("co_owner",), [self.make_scope([lease], "co_owner")])
        self.assertEqual([i.lease_uuid for i in items], ["shared"])
        items, _ = self.project(("co_owner",), [self.make_scope([lease], "co_owner", ())])
        self.assertEqual(items, ())
