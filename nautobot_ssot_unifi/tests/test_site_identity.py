"""Network 11 site aliases must preserve exact existing binding identities."""

# These tests exercise private source identity contracts without database access.
# pylint: disable=protected-access

from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from aiounifi.models.site import Site
from django.core.exceptions import ValidationError

from nautobot_ssot_unifi.ssot._bindings import _BindingHold, _BindingIndex, _BindingSession, _interface_id
from nautobot_ssot_unifi.ssot._site_identity import _site_scopes
from nautobot_ssot_unifi.tests.test_source_bindings import (
    INTEGRATION,
    OTHER_INTEGRATION,
    OTHER_TARGET,
    TARGET,
    record,
)

LEGACY = "0123456789abcdef01234567"
CURRENT = "11111111-1111-4111-8111-111111111111"
SECOND = "22222222-2222-4222-8222-222222222222"


def site(current=CURRENT, legacy=LEGACY, name="synthetic-site"):
    """Build one synthetic controller site without changing SDK semantics."""
    return Site({"_id": current, "legacy_id": legacy, "name": name})


class SiteAliasTests(TestCase):
    """Use only exact migration evidence and reject ambiguous scopes."""

    def test_recorded_legacy_scope_survives_a_network_11_site_uuid(self):
        self.assertEqual(_site_scopes([site()], {LEGACY}), {CURRENT: LEGACY})

    def test_new_and_currently_recorded_sites_keep_the_current_id(self):
        for recorded in (set(), {CURRENT}):
            with self.subTest(recorded=recorded):
                self.assertEqual(_site_scopes([site()], recorded), {CURRENT: CURRENT})

    def test_site_name_does_not_establish_an_alias(self):
        raw = Site({"_id": CURRENT, "name": LEGACY})
        self.assertEqual(_site_scopes([raw], {LEGACY}), {CURRENT: CURRENT})
        self.assertEqual(_site_scopes([site(name=LEGACY)], {"synthetic-site"}), {CURRENT: CURRENT})

    def test_only_exact_lowercase_legacy_id_shapes_establish_an_alias(self):
        for legacy in (
            None,
            True,
            123,
            [],
            {},
            "",
            LEGACY[:-1],
            LEGACY + "0",
            LEGACY.upper(),
            LEGACY + "\n",
            " " + LEGACY,
            CURRENT,
        ):
            with self.subTest(legacy=legacy):
                self.assertEqual(_site_scopes([site(legacy=legacy)], {LEGACY}), {CURRENT: CURRENT})

    def test_only_a_current_uuid_shape_can_use_a_legacy_alias(self):
        for current in (LEGACY, "synthetic-site", CURRENT.replace("-", ""), "a" + CURRENT, CURRENT + "\n"):
            with self.subTest(current=current):
                self.assertEqual(_site_scopes([site(current=current)], {LEGACY}), {current: current})

    def test_uuid_shape_is_not_normalized_before_matching(self):
        current = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        self.assertEqual(_site_scopes([site(current=current.upper())], {LEGACY}), {current.upper(): current.upper()})
        self.assertEqual(_site_scopes([site(current=current)], {LEGACY}), {current: LEGACY})

    def test_unrecorded_legacy_evidence_does_not_merge_distinct_sites(self):
        self.assertEqual(_site_scopes([site(), site(current=SECOND)], set()), {CURRENT: CURRENT, SECOND: SECOND})

    def test_distinct_sites_keep_distinct_recorded_scopes(self):
        other_legacy = "abcdef0123456789abcdef01"
        self.assertEqual(
            _site_scopes([site(), site(current=SECOND, legacy=other_legacy)], {LEGACY, other_legacy}),
            {CURRENT: LEGACY, SECOND: other_legacy},
        )

    def test_empty_site_report_has_no_scopes(self):
        self.assertEqual(_site_scopes([], {LEGACY}), {})

    def test_conflicting_site_evidence_fails_with_the_existing_safe_error(self):
        cases = (
            ([site(), site()], set()),
            ([site()], {LEGACY, CURRENT}),
            ([site(), site(current=SECOND)], {LEGACY}),
            ([site(), site(current=LEGACY, legacy=None)], {LEGACY}),
        )
        for sites, recorded in cases:
            with self.subTest(sites=sites, recorded=recorded):
                with self.assertRaises(ValidationError) as raised:
                    _site_scopes(sites, recorded)
                self.assertEqual(
                    raised.exception.message_dict,
                    {"vlan_groups": ["UniFi site identity evidence is ambiguous."]},
                )
                for value in (LEGACY, CURRENT, SECOND, "synthetic-site"):
                    self.assertNotIn(value, str(raised.exception))

    def test_resolution_keeps_raw_sites_and_recorded_ids_unchanged(self):
        sites, recorded = [site()], {LEGACY}
        original_raw, original_recorded = deepcopy(sites[0].raw), recorded.copy()
        self.assertEqual(_site_scopes(sites, recorded), {CURRENT: LEGACY})
        self.assertEqual(sites[0].raw, original_raw)
        self.assertEqual(sites[0].site_id, CURRENT)
        self.assertEqual(recorded, original_recorded)


class SiteBindingContinuityTests(TestCase):
    """Resolve aliases before exact index lookup; never rewrite ownership."""

    def test_device_and_interface_bindings_retain_native_uuids_and_scope(self):
        interface_id = _interface_id("device-a", port_idx=1)
        records = [
            record(site=LEGACY),
            record(OTHER_TARGET, kind="interface", site=LEGACY, source=interface_id),
        ]
        original = deepcopy(records)
        index = _BindingIndex(records)
        session = _BindingSession(INTEGRATION, index=index)
        with self.assertRaises(_BindingHold) as raised:
            index.resolve("device", INTEGRATION, CURRENT, "device-a")
        self.assertEqual(raised.exception.reason, "missing-binding")
        scopes = _site_scopes([site()], session.site_ids())
        stable = scopes[CURRENT]
        with patch.object(_BindingSession, "_model") as native_model:
            device_id = session.plan("device", stable, "device-a", {"name": "synthetic-device"})
            target_interface = session.plan("interface", stable, interface_id, {"name": "synthetic-port"})
        native_model.assert_not_called()
        self.assertEqual((device_id, target_interface), (UUID(TARGET), UUID(OTHER_TARGET)))
        for kind, target, source_id in (
            ("device", device_id, "device-a"),
            ("interface", target_interface, interface_id),
        ):
            self.assertEqual(index.assert_target(kind, target, INTEGRATION, stable, source_id), target)
            self.assertEqual(session.documents[(kind, target)]["site_id"], LEGACY)
            self.assertEqual(session.documents[(kind, target)]["source_object_id"], source_id)
        self.assertEqual(records, original)

    def test_another_integrations_recorded_site_does_not_establish_an_alias(self):
        index = _BindingIndex([record(site=LEGACY, integration=OTHER_INTEGRATION)])
        session = _BindingSession(INTEGRATION, index=index)
        self.assertEqual(session.site_ids(), set())
        self.assertEqual(_site_scopes([site()], session.site_ids()), {CURRENT: CURRENT})

    def test_each_integration_uses_only_its_own_recorded_scope(self):
        index = _BindingIndex([record(site=LEGACY), record(OTHER_TARGET, site=CURRENT, integration=OTHER_INTEGRATION)])
        for integration, expected_scope, target in (
            (INTEGRATION, LEGACY, TARGET),
            (OTHER_INTEGRATION, CURRENT, OTHER_TARGET),
        ):
            with self.subTest(integration=integration):
                session = _BindingSession(integration, index=index)
                scope = _site_scopes([site()], session.site_ids())[CURRENT]
                self.assertEqual(scope, expected_scope)
                self.assertEqual(index.resolve("device", integration, scope, "device-a"), UUID(target))

    def test_alias_resolution_does_not_hide_duplicate_source_bindings(self):
        index = _BindingIndex([record(site=LEGACY), record(OTHER_TARGET, site=LEGACY)])
        session = _BindingSession(INTEGRATION, index=index)
        scope = _site_scopes([site()], session.site_ids())[CURRENT]
        with self.assertRaises(_BindingHold) as raised:
            index.resolve("device", INTEGRATION, scope, "device-a")
        self.assertEqual(raised.exception.reason, "ambiguous-binding")

    def test_dual_recorded_scopes_fail_before_any_binding_plan(self):
        session = _BindingSession(
            INTEGRATION,
            index=_BindingIndex([record(site=LEGACY), record(OTHER_TARGET, site=CURRENT)]),
        )
        with self.assertRaises(ValidationError):
            _site_scopes([site()], session.site_ids())
        self.assertEqual(session.documents, {})

    def test_resolved_site_does_not_alias_device_or_interface_source_ids(self):
        index = _BindingIndex([record(site=LEGACY)])
        session = _BindingSession(INTEGRATION, index=index)
        scope = _site_scopes([site()], session.site_ids())[CURRENT]
        for kind, source in (("device", "different-device"), ("interface", _interface_id("device-a", port_idx=1))):
            with self.subTest(kind=kind):
                with self.assertRaises(_BindingHold) as raised:
                    index.resolve(kind, INTEGRATION, scope, source)
                self.assertEqual(raised.exception.reason, "missing-binding")
