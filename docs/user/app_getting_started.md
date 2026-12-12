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

## Import reported firmware

Enable **Sync firmware** (`sync_firmware` in Job data) to import the version reported by each device.
This option is disabled by default.

The Job matches a native Software Version by platform and version.
It reuses an existing match without changing its catalog fields.
It creates an absent version with Active status.
It does not create software images or infer image metadata.
The device platform must already exist.

The device binding records a claim for the `software_version` field.
A different integration's field claim blocks firmware changes.
Missing or invalid version evidence and missing platforms also hold the firmware change.
The Job retains the current native firmware assignment when it holds a change.

Run with **Dryrun** enabled first.
Review the Software Version and device changes before you disable Dryrun.
Dryrun does not create version records or assign firmware.
