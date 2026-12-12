"""Client IPv4 candidates require complete namespace and source network evidence."""

from ipaddress import IPv4Address, ip_network
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import UUID

from nautobot.ipam.models import Namespace
from nautobot_ssot_unifi.ssot._client_ips import _facts
from nautobot_ssot_unifi.ssot._clients import _ClientHold
from nautobot_ssot_unifi.ssot.address_scopes import AddressScopeResolver


class ClientIPFactTests(TestCase):
    """Reject uncertain address evidence before assignment planning."""

    namespace_id = UUID("00000000-0000-4000-8000-000000000004")

    def setUp(self):
        self.namespace = Namespace(pk=self.namespace_id, name="routing-a")
        self.resolver = AddressScopeResolver(None, "routing-a")
        self.network = {"purpose": "corporate", "ip_subnet": "192.0.2.1/24"}

    def test_valid_host_has_canonical_namespace_and_subnet(self):
        with patch.object(Namespace.objects, "get", return_value=self.namespace):
            result = _facts(self.resolver, {"ip": "192.0.2.10"}, self.network)
        self.assertEqual(
            result, {"host": "192.0.2.10", "network": "192.0.2.0/24", "namespace_id": str(self.namespace_id)}
        )

    def test_missing_ip_does_not_create_a_candidate(self):
        with patch.object(Namespace.objects, "get") as lookup:
            for row in ({}, {"ip": None}, {"ip": ""}):
                with self.subTest(row=row):
                    self.assertIsNone(_facts(self.resolver, row, self.network))
        lookup.assert_not_called()

    def test_invalid_or_non_host_addresses_are_held(self):
        for host in (
            False,
            7,
            "not-an-address",
            "192.0.2.10/24",
            "192.0.2.0",
            "192.0.2.255",
            "192.0.2.1",
            "198.51.100.10",
            str(IPv4Address(0)),
            "127.0.0.1",
            "169.254.1.1",
            "224.0.0.1",
            "2001:db8::10",
        ):
            with self.subTest(host=host), self.assertRaises(_ClientHold) as error:
                _facts(self.resolver, {"ip": host}, self.network)
            self.assertEqual(error.exception.reason, "invalid-network")

    def test_missing_malformed_or_wan_subnets_are_held(self):
        for network in (
            {},
            {"ip_subnet": None},
            {"ip_subnet": "invalid"},
            {"ip_subnet": "2001:db8::1/64"},
            {**self.network, "purpose": "wan"},
            {**self.network, "purpose": "wan2"},
        ):
            with self.subTest(network=network), self.assertRaises(_ClientHold) as error:
                _facts(self.resolver, {"ip": "192.0.2.10"}, network)
            self.assertEqual(error.exception.reason, "invalid-network")

    def test_unmatched_address_rules_are_held(self):
        with self.assertRaises(_ClientHold) as error:
            _facts(AddressScopeResolver([], "routing-a"), {"ip": "192.0.2.10"}, self.network)
        self.assertEqual(error.exception.reason, "invalid-network")

    def test_whole_subnet_requires_one_namespace_without_rule_gaps(self):
        other = UUID("00000000-0000-4000-8000-000000000005")
        covered_half = ([ip_network("192.0.2.0/25")], self.namespace_id, "routing-a")
        for rules in ([covered_half], [covered_half, ([ip_network("192.0.2.128/25")], other, "routing-b")]):
            resolver = SimpleNamespace(resolve=Mock(return_value="routing-a"), rules=rules)
            with self.subTest(rule_count=len(rules)), patch.object(
                Namespace.objects, "get", return_value=self.namespace
            ):
                with self.assertRaises(_ClientHold) as error:
                    _facts(resolver, {"ip": "192.0.2.10"}, self.network)
            self.assertEqual(error.exception.reason, "invalid-network")

    def test_adjacent_same_namespace_rules_cover_the_subnet(self):
        resolver = SimpleNamespace(
            resolve=Mock(return_value="routing-a"),
            rules=[([ip_network("192.0.2.0/25"), ip_network("192.0.2.128/25")], self.namespace_id, "routing-a")],
        )
        with patch.object(Namespace.objects, "get", return_value=self.namespace):
            result = _facts(resolver, {"ip": "192.0.2.10"}, self.network)
        self.assertEqual(result["namespace_id"], str(self.namespace_id))
