# Using the App

## Import configured wireless networks

`sync_wireless` (default `false`, requires `sync_vlans`) reads each site's
wireless configuration with a GET-only request. The response also carries
pre-shared keys and RADIUS secrets; the connector keeps only the listed fields
below and discards the rest on receipt, so no secret reaches a cache, log, diff,
or metadata record. `WirelessNetwork.secrets_group` is never set.

The JSON metadata types **UniFi inventory ownership** and **UniFi source authentication**
must allow `WirelessNetwork` objects. Ownership uses whole-object scope.
Source authentication metadata uses only the `authentication` field scope.

| Source fact | Native record |
| --- | --- |
| WLAN `_id` | Binding in the **UniFi inventory ownership** document |
| `name` | `WirelessNetwork.ssid`; `name` is `<controller>/<site>/<ssid>` |
| `enabled`, `hide_ssid` | `enabled`, `hidden` |
| Security fields | `authentication` (table below) |
| `networkconf_id` | VLAN on the access-point group assignment |

`WirelessNetwork.name` is unique across Nautobot, so the connector generates it
from the controller, the Nautobot site name, and the SSID. Identity is the
source WLAN ID: renaming the controller, site, or SSID renames the same record.
A rename onto a name held by any other record is held as `identity-conflict`;
an existing record with the generated name is never adopted. `mode` is always
`Central`, a fixed modeling choice: UniFi reports no equivalent field.

| UniFi `security`, `wpa_mode`, WPA3 flags | `authentication` |
| --- | --- |
| `open`, WPA3 off | Open |
| `wpapsk`, `wpa2`, WPA3 off | WPA2 Personal |
| `wpapsk`, `wpa2`, WPA3 support and transition on | WPA3 Personal, with source facts recorded |
| `wpaeap`, `wpa2`, WPA3 off | WPA2 Enterprise |
| `wpaeap`, `wpa2`, WPA3 support and transition on | WPA3 Enterprise, with source facts recorded |

Nautobot 3.2.4 has no WPA2/WPA3 transition choice. A transition network
therefore takes its WPA3 choice, and the source `security`, `wpa_mode`, and
WPA3 flags are stored in **UniFi source authentication** metadata scoped to the
`authentication` field. The record is removed when the network stops using a
transition mode. Any other combination, including WPA3-only networks, is held
as `unsupported-security`.

Every Access Point moves into the connector-owned **access-points** group, a
wireless-capable child of **default**, so an SSID assignment never claims that a
switch or gateway broadcasts it. A wireless network broadcast by all APs
(`ap_group_mode` `all`) on a single-site controller is assigned to that group
with its network's VLAN. AP-group scoping, or a controller with several sites,
is held as `unsupported-scope`: one controller-wide group cannot express a
subset of APs without proven disjoint membership. A network whose VLAN is not
imported is held as `unresolved-network`.

A held network or assignment keeps its last-known record. A network omitted
from a complete report is retained. Turning `sync_wireless` off keeps APs in
the access-points group and leaves wireless records unchanged.

Assignment writes require the UniFi ownership tag on the AP group.
The group must belong to the selected controller and external integration.
