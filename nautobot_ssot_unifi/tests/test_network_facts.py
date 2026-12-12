"""Validate configured subnet and DHCP facts without native inventory writes."""

from ipaddress import ip_network
from types import SimpleNamespace
from unittest import TestCase

from nautobot_ssot_unifi.ssot._network_facts import (
    _configured_subnet,
    _configured_dhcp_span,
    _namespace_covers_subnet,
)


class NetworkFactsTests(TestCase):
    """Check explicit source facts and complete namespace coverage."""

    @staticmethod
    def resolver(rules=None):
        """Resolve synthetic addresses without a database lookup."""
        return SimpleNamespace(rules=rules, resolve=lambda _host: "Scope A")

    def test_configured_gateway_defines_its_ipv4_subnet(self):
        subnet, namespace = _configured_subnet({"ip_subnet": "192.0.2.1/24"}, self.resolver())
        self.assertEqual(str(subnet.network), "192.0.2.0/24")
        self.assertEqual(str(subnet.ip), "192.0.2.1")
        self.assertEqual(namespace, "Scope A")

    def test_missing_malformed_and_ipv6_subnets_are_rejected(self):
        for value in (None, 123, "", "invalid", "2001:db8::1/64"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    _configured_subnet({"ip_subnet": value}, self.resolver())

    def test_subnet_boundaries_must_resolve_to_the_gateway_namespace(self):
        resolver = self.resolver()
        resolver.resolve = lambda host: "Scope B" if host == "192.0.2.255" else "Scope A"
        with self.assertRaises(ValueError):
            _configured_subnet({"ip_subnet": "192.0.2.1/24"}, resolver)

    def test_dhcp_requires_an_explicit_enabled_boolean(self):
        for enabled in (None, False, 1, "true"):
            with self.subTest(enabled=enabled):
                self.assertIsNone(_configured_dhcp_span({"dhcpd_enabled": enabled}, ip_network("192.0.2.0/24")))

    def test_explicit_dhcp_span_keeps_reported_endpoints(self):
        span = _configured_dhcp_span(
            {"dhcpd_enabled": True, "dhcpd_start": "192.0.2.10", "dhcpd_stop": "192.0.2.100"},
            ip_network("192.0.2.0/24"),
        )
        self.assertEqual(tuple(map(str, span)), ("192.0.2.10", "192.0.2.100"))

    def test_incomplete_reversed_foreign_and_ipv6_dhcp_endpoints_are_rejected(self):
        for start, end in (
            (None, "192.0.2.100"),
            ("192.0.2.10", None),
            (123, "192.0.2.100"),
            ("invalid", "192.0.2.100"),
            ("192.0.2.100", "192.0.2.10"),
            ("198.51.100.10", "198.51.100.100"),
            ("192.0.2.10", "198.51.100.100"),
            ("2001:db8::1", "2001:db8::2"),
        ):
            with self.subTest(start=start, end=end):
                with self.assertRaises(ValueError):
                    _configured_dhcp_span(
                        {"dhcpd_enabled": True, "dhcpd_start": start, "dhcpd_stop": end},
                        ip_network("192.0.2.0/24"),
                    )

    def test_absent_scope_rules_use_the_selected_namespace(self):
        self.assertTrue(_namespace_covers_subnet(self.resolver(), ip_network("192.0.2.0/24"), "scope-a"))

    def test_adjacent_rules_and_same_namespace_overlap_cover_the_subnet(self):
        for networks in (
            ["192.0.2.0/25", "192.0.2.128/25"],
            ["192.0.2.0/24", "192.0.2.64/26"],
        ):
            with self.subTest(networks=networks):
                resolver = self.resolver([([ip_network(value) for value in networks], "scope-a", "Scope A")])
                self.assertTrue(_namespace_covers_subnet(resolver, ip_network("192.0.2.0/24"), "scope-a"))

    def test_scope_gaps_and_foreign_interior_intervals_are_rejected(self):
        for rules in (
            [],
            [([ip_network("192.0.2.0/26"), ip_network("192.0.2.192/26")], "scope-a", "Scope A")],
            [
                ([ip_network("192.0.2.0/24")], "scope-a", "Scope A"),
                ([ip_network("192.0.2.64/26")], "scope-b", "Scope B"),
            ],
        ):
            with self.subTest(rules=rules):
                self.assertFalse(_namespace_covers_subnet(self.resolver(rules), ip_network("192.0.2.0/24"), "scope-a"))
