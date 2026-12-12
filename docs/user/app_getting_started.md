# Getting Started with the App

Use the **Unifi to Nautobot** Job to import controller inventory.
Install the app with the [Installation Guide](../admin/install.md).

## Select a namespace

Select the Controller and its destination location.
Use **Namespace** to select an existing namespace for imported prefixes and IP addresses.
Leave Namespace empty to use the existing `Global` namespace.
The Job does not create namespaces.

Run with **Dryrun** enabled first.
Review the prefixes, IP addresses, interface assignments, and primary addresses before you disable Dryrun.

## Select namespaces with address rules

Use **Address scopes** (`address_scopes` in Job data) to select namespaces by address.
Supply a JSON list of rules.
Each rule must have exactly these keys:

| Key | Value |
| --- | --- |
| `prefixes` | A nonempty list of canonical IPv4 or IPv6 CIDRs. |
| `namespace_id` | The UUID of an existing Nautobot Namespace. |

This example uses synthetic namespace UUIDs.
Replace them with UUIDs from your installation.

```json
[
  {
    "prefixes": ["192.0.2.0/24", "2001:db8:1::/48"],
    "namespace_id": "00000000-0000-4000-8000-000000000004"
  },
  {
    "prefixes": ["198.51.100.0/24", "2001:db8:2::/48"],
    "namespace_id": "00000000-0000-4000-8000-000000000005"
  }
]
```

Each reported address must match exactly one distinct namespace.
Overlapping rules for the same namespace are permitted.
Matches in different namespaces cause an error, including matches with different prefix lengths.
Rule order does not select a namespace.

Rules select the namespace only.
The reported subnet mask determines the imported prefix and IP address mask.
Use canonical CIDRs, such as `192.0.2.0/24` and `2001:db8::/32`.
The Job rejects host bits, omitted prefix lengths, dotted netmasks, and noncanonical CIDR text.

| Address scopes input | Behavior |
| --- | --- |
| Omitted, blank, or JSON `null` | Use Namespace, or the existing Global namespace when Namespace is empty. |
| `[]` | Accept inventory without addresses. Reject any reported address. |
| Nonempty rule list | Require one matching namespace for every address. Do not use Namespace as a fallback. |

Malformed rules and missing namespaces fail before source collection.
Unmatched or ambiguous addresses fail during source collection, before inventory changes.
Correct the rule keys, CIDRs, or namespace UUIDs, then repeat Dryrun.

## Address identities and primary addresses

Prefix, IP address, and interface assignment identities include the namespace.
An IP address identity contains its namespace and host.
A mask change updates the address without replacing its identity.
When the source repeats a host within one namespace, the first address and interface assignment take precedence.

The Job saves primary addresses after interface assignments exist.
IPv4 and IPv6 changes are independent.
An explicit null primary address clears only that address family.
Nautobot validates that each selected primary address has an interface assignment on the device.

Assignment creation requires an address and interface with the UniFi ownership tag.
Assignment loading requires the same ownership on both endpoints.
Deferred primary selection requires a device and address with the UniFi ownership tag.

Changing address rules does not move existing inventory between namespaces.
Review existing inventory before you change its destination namespace.

## Exact source identity

Devices and interfaces use native UUIDs for synchronization.
The binding key includes the external integration UUID, UniFi site ID, and source object ID.
Device names and interface labels remain editable attributes.
Interface keys use the device source ID and a port index or an exact operating system interface name.
A separate key identifies a logical management interface.

The JSON metadata type `UniFi inventory ownership` must exist for Device and Interface objects.
Each binding uses whole-object scope (`scoped_fields=[]`).
Its JSON value has this form:

```json
{
  "schema_version": 1,
  "integration_id": "00000000-0000-0000-0000-000000000001",
  "site_id": "site-a",
  "source_object_id": "device-a",
  "field_paths": []
}
```

The values above are synthetic.
An empty `field_paths` list does not claim extension fields.
Preview reads binding metadata without writing inventory.
Synchronization creates a new record and its binding in one transaction.
It checks ownership again before each update.
Name collisions and ambiguous bindings block admission.
Existing inventory requires an exact binding; a matching name or label does not authorize adoption.
Missing source objects remain in Nautobot.

The job writes `unifi-held.json` with the approved held-report schema.
The report includes closed reason codes and source identities for enabled dependent features.
It excludes site IDs, source configuration, and exception messages.

## Import VLAN inventory and interface membership

Enable **Sync VLANs** (`sync_vlans`) to import explicit VLAN inventory and effective interface membership.
The option defaults to false.
The connector reads configuration with GET requests; it does not configure UniFi.

Supply **VLAN groups** (`vlan_groups`) with one existing VLANGroup for every included source site.
Use exact source site IDs.
Do not reuse one VLANGroup across sites.
This example uses a synthetic site ID and VLANGroup UUID:

```json
[
  {
    "site_id": "synthetic-site-a",
    "vlan_group_id": "00000000-0000-4000-8000-000000000004"
  }
]
```

Bindings must match the complete discovered site list before inventory synchronization starts.
VLAN identity uses the integration, site, and source network ID.
A name or VID match does not authorize adoption.
The ownership metadata type must support VLAN objects as well as devices and interfaces.

The connector resolves effective port configuration from its profile, port values, and explicit overrides.
It applies independently verified fields and retains missing peer fields.
An omitted native VLAN does not clear the existing native VLAN.
An omitted tagged policy does not clear the existing tagged policy.
A native-only update requires an existing nonblank interface mode.
Incomplete evidence does not invent an access or trunk policy.

Agreeing explicit allow-all policies can establish tagged-all mode without an exclusion array.
An explicit empty native reference clears the native VLAN when the remaining policy is valid.
An explicit complete access policy clears tagged membership.
Unresolved VLAN references, duplicate identities, and conflicting field claims produce held items.
Held or omitted source VLANs retain existing destination inventory.

Preview the complete SSoT diff with Dryrun before you apply changes.
The same option imports configured IPv4 prefixes and explicit DHCP pools.
The parser recognizes a protected untagged corporate LAN as VLAN 1 only when all source facts agree.


## Import configured IPv4 prefixes and DHCP pools

Sync VLANs also imports a network's reported IPv4 subnet as a native Prefix linked to its native VLAN.
The ownership metadata type must support Prefix and IPAddressRange objects.
A matching CIDR does not authorize adoption of an existing unbound Prefix.

Address scope rules must cover the complete subnet in exactly one namespace.
A missing interval or an interval assigned to another namespace holds the subnet.
WAN networks do not create LAN prefixes or DHCP pools.
The connector does not derive a subnet from a lease, negotiated link, or guessed gateway.

An explicit enabled DHCP configuration creates an IPAddressRange from the reported start and stop addresses.
Both endpoints must be IPv4 addresses inside the configured subnet, with the start at or before the stop.
The range does not imply utilization or exclusive allocation.
Range endpoint and name updates keep the native range UUID.

The connector rechecks exact parent ownership and foreign field claims during each write.
A prefix write cannot reparent a retained or foreign address range.
Invalid, held, or omitted subnet and pool facts retain their last-known native records under the default job flags.
Address-derived prefixes do not duplicate prefixes already represented by configured network bindings.

## Import observed client IPv4 assignments

Set `sync_client_ips` to true only when `sync_clients` and `sync_vlans` are true.
The option defaults to false.
It imports observed IPv4 addresses for matched physical and virtual machine interfaces.

The JSON metadata type `UniFi client IP assignments` must exist for physical and virtual machine interfaces.
Its records identify only assignment links created by this integration.
Client observation metadata remains separate.

The observed address must belong to the reported source network and one namespace across the entire subnet.
Gateway, network, broadcast, multicast, loopback, link-local, and unspecified addresses are not client candidates.
Conflicting address evidence produces a held item.

An address change creates or reuses its replacement before deleting only assignment links recorded in this integration's metadata.
Compatible existing links can be reused without becoming owned links.
Missing or invalid address evidence retains the last-known assignment.
Foreign claims, conflicting endpoints, protected assignment roles, and primary address protection prevent automatic replacement.
Apply checks the current primary address under a lock before replacing a link.

Use Dryrun to review address and assignment changes before apply.
The feature retains IP address records when it replaces an owned assignment.
