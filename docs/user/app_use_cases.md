# Using the App

This document describes common use-cases and scenarios for this App.

## General Usage

## Use-cases and common workflows

## Site identity after a Network 11 upgrade

UniFi Network 11 can replace a site ID with a UUID and report the previous ID in `legacy_id`.
The connector uses that previous ID when it already owns bindings for the site.
Device and interface UUIDs and ownership records remain stable during collection and synchronization.
A new site uses its current ID.

The connector requires exact ID formats and existing bindings from the same external integration.
Duplicate sites, conflicting aliases, and bindings under both IDs stop collection before device requests or inventory writes.
Device and interface source IDs must continue to match exactly.

## Screenshots

!!! warning "Developer Note - Remove Me!"
    Ideally captures every view exposed by the App. Should include a relevant dataset.

## Observe client networks and attachments

`sync_clients` (default `false`, requires `sync_vlans`) reads the active-client
report with a GET-only request and records what each client reports: its
network, its reported VLAN, and its switch port or access point and SSID. Every
reported client is in scope. The connector never creates a Device or Virtual
Machine for a client, and it never writes a client interface's mode, untagged
VLAN, or tagged VLANs. An SSID default or the VLANs a trunk allows are not a
client's network; switch-port configuration still imports only through the
membership path above.

A client is matched in this order:

1. An established binding: the interface already carries a **UniFi client
   observations** document with the same integration, site, and MAC.
2. Otherwise exactly one interface, across Interface and VMInterface, whose
   MAC address matches exactly.

Hostname and IP address are never used. A locally administered MAC is matched
like any other. Several matching interfaces, a MAC already bound elsewhere, or
an interface whose MAC no longer agrees with its binding is retained for review.

A matched client's interface receives the **UniFi client observations**
document: `schema_version`, `integration_id`, `site_id`, `mac`, `presence`,
`last_seen_at`, `network` (`source_network_id`, `vlan`, `vlan_id`), and
`attachment` (`kind`, `source_device_id`, `interface_id`, `port_idx`, `essid`,
`radio_name`). `last_seen_at` is the controller-reported client time. Sync time
comes from native ObjectMetadata and SSoT history. The attachment point is
linked to the client with a native Relationship (one attachment point can hold
many clients; a client has one current attachment). A roam moves it.

Clients that cannot be matched, are ambiguous, or have incomplete evidence are
kept in the **UniFi unresolved client observations** JSON record on the
controller's External Integration (Object Metadata tab). The stock screen shows
the JSON; it has no searchable client table. Each entry has `site_id`, `mac`,
`reason` (`no-match`, `ambiguous-binding`, `identity-conflict`, `foreign-owner`,
`unresolved-endpoint`, `incomplete-membership`, or `invalid-vlan`),
`candidates`, `presence`, `last_seen_at`, `network`, and `attachment`. After a
client later matches, its matched write must succeed and equal the intended
facts before the entry is removed.

A client omitted from a complete report becomes `not-observed` and keeps its
last facts and attachment. A failed or incomplete collection writes nothing. A
report older than the stored `last_seen_at` is held as `incomplete-membership`.
A report containing a row without a valid MAC fails the collection, because an
unidentifiable row cannot show that an earlier client disappeared. SSoT does not wrap a sync in one transaction: each client write is
atomic, and a run that stops midway leaves both records for the next run.


Required native definitions:

| Definition | Native scope |
| --- | --- |
| UniFi client observations | JSON MetadataType on Interface and VMInterface |
| UniFi unresolved client observations | JSON MetadataType on External Integration |
| unifi_observed_client_attachment | One-to-many Relationship from Interface to Interface |
| unifi_observed_vm_client_attachment | One-to-many Relationship from Interface to VMInterface |

The connector validates these definitions before collection. It does not create them.
