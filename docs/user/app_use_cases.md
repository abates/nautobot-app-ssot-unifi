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
