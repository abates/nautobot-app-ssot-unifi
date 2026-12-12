"""Normalize configured network facts without reading or writing inventory."""

from collections import Counter, defaultdict
from ipaddress import ip_address, ip_interface


def _configured_subnet(row, resolver):
    """Require a reported IPv4 subnet with one namespace at its boundaries."""
    if not isinstance(row.get("ip_subnet"), str):
        raise ValueError("Invalid configured subnet.")
    subnet = ip_interface(row["ip_subnet"])
    if subnet.version != 4:
        raise ValueError("Invalid configured subnet.")
    namespace_name = resolver.resolve(str(subnet.ip))
    if any(
        resolver.resolve(str(address)) != namespace_name
        for address in (subnet.network.network_address, subnet.network.broadcast_address)
    ):
        raise ValueError("Invalid configured subnet.")
    return subnet, namespace_name


def _configured_dhcp_span(row, subnet):
    """Require explicit enabled DHCP endpoints inside the reported subnet."""
    if row.get("dhcpd_enabled") is not True:
        return None
    if not all(isinstance(row.get(key), str) for key in ("dhcpd_start", "dhcpd_stop")):
        raise ValueError("Invalid configured DHCP range.")
    start, end = ip_address(row["dhcpd_start"]), ip_address(row["dhcpd_stop"])
    if start.version != 4 or end.version != 4 or start > end or start not in subnet or end not in subnet:
        raise ValueError("Invalid configured DHCP range.")
    return start, end


def _namespace_covers_subnet(resolver, subnet, namespace_id):
    """Require one namespace across every interval, including rule gaps."""
    if resolver.rules is None:
        return True
    first, stop = int(subnet.network_address), int(subnet.broadcast_address) + 1
    events = defaultdict(Counter, {first: Counter(), stop: Counter()})
    for networks, rule_namespace_id, _name in resolver.rules:
        for network in networks:
            if network.version != subnet.version:
                continue
            start = max(first, int(network.network_address))
            end = min(stop, int(network.broadcast_address) + 1)
            if start < end:
                events[start][rule_namespace_id] += 1
                events[end][rule_namespace_id] -= 1
    active = Counter()
    points = sorted(events)
    for point in points[:-1]:
        active.update(events[point])
        if {key for key, count in active.items() if count > 0} != {namespace_id}:
            return False
    return True
