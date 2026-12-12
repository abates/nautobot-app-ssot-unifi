"""Jobs for Unifi SSoT integration."""

import csv
import logging
from os import path
from urllib.parse import urlparse

from django.core.exceptions import ValidationError
from diffsync.enum import DiffSyncFlags

from nautobot.apps.jobs import BooleanVar, Job, JSONVar, ObjectVar, register_jobs

from nautobot.dcim.models import Controller, LocationType, Location
from nautobot.ipam.models import Namespace
from nautobot.extras.models import ExternalIntegration, SecretsGroup, SecretsGroupAssociation
from nautobot.extras.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices

from netutils.dns import fqdn_to_ip

from nautobot_ssot.jobs.base import DataSource

from nautobot_ssot_unifi.ssot import adapters
from nautobot_ssot_unifi.ssot._held import _publish_held
from nautobot_ssot_unifi.ssot._vlans import _group_bindings
from nautobot_ssot_unifi.ssot.address_scopes import AddressScopeResolver

name = "Unifi SSoT"  # pylint: disable=invalid-name


class _AddressScopesVar(JSONVar):  # pylint: disable=too-few-public-methods
    """Preserve native empty JSON lists instead of treating them as omitted."""

    def as_field(self):
        """Keep empty collections available to the address-rule validator."""
        field = super().as_field()
        field.empty_values = (None, "")
        return field


class UnifiDataSource(DataSource, Job):
    """Unifi SSoT Data Source."""

    def __init__(self):
        """Retain last-known inventory when a source object disappears."""
        super().__init__()
        self.diffsync_flags |= DiffSyncFlags.SKIP_UNMATCHED_DST

    sync_wireless = BooleanVar(
        description="Import configured wireless networks (SSIDs), their VLANs, and the access-point group. "
        "Requires sync_vlans and the UniFi wireless schema.",
        default=False,
    )
    debug: bool = BooleanVar(description="Enable for more verbose debug logging", default=False)
    controller: Controller = ObjectVar(description="Unifi Controller to sync with", model=Controller)
    location_type: LocationType = ObjectVar(
        description="Default location type. If locations are added, this location type will be used for the new locations.",
        model=LocationType,
        required=False,
    )
    default_location: Location = ObjectVar(
        description="Override the 'default' site with this location. If not specified, the controller's location will be used.",
        model=Location,
        required=False,
    )

    namespace: Namespace = ObjectVar(
        description="Namespace for imported networks and addresses. Defaults to the existing Global namespace.",
        model=Namespace,
        required=False,
    )
    address_scopes = _AddressScopesVar(
        description="Optional address rules: each has prefixes (canonical CIDRs) and namespace_id (existing UUID). "
        "Null uses Namespace; an empty list admits no IPs. Rules have no fallback.",
        required=False,
    )

    sync_vlans = BooleanVar(description="Import site-scoped VLANs and effective interface membership.", default=False)
    vlan_groups = JSONVar(
        description="Optional entries with site_id and existing vlan_group_id UUID; one group per source site.",
        required=False,
    )

    class Meta:  # pylint: disable=too-few-public-methods
        """Meta data for Unifi."""

        name = "Unifi to Nautobot"
        data_source = "Unifi"
        data_target = "Nautobot"
        description = "Sync information from Unifi to Nautobot"
        has_sensitive_variables = False

    @classmethod
    def validate_data(cls, data, files=None):
        """Validate that the controller and secrets are appropriate for Unifi."""
        validated_data = super().validate_data(data, files)
        controller: Controller = validated_data["controller"]
        remote_url = controller.external_integration.remote_url
        url = urlparse(remote_url)
        if url.scheme not in ["http", "https"]:
            raise ValidationError(
                {
                    "controller": f"Unifi SSoT requires either HTTP or HTTPS for the external integration, not {url.scheme} that is currently specified in the remote url {remote_url}"
                }
            )

        try:
            secrets_group: SecretsGroup = controller.external_integration.secrets_group
            for secret_type in [
                SecretsGroupSecretTypeChoices.TYPE_USERNAME,
                SecretsGroupSecretTypeChoices.TYPE_PASSWORD,
            ]:
                secrets_group.get_secret_value(
                    access_type=SecretsGroupAccessTypeChoices.TYPE_HTTP, secret_type=secret_type
                )
        except SecretsGroupAssociation.DoesNotExist as error:
            raise ValidationError(
                {
                    "controller": "The controller's external integration must include a secrets group with HTTP username and password."
                }
            ) from error

        return validated_data

    def load_source_adapter(self):
        """Load data from Unifi into DiffSync models."""
        external_integration: ExternalIntegration = self.controller.external_integration
        url = urlparse(external_integration.remote_url)
        secrets_group: SecretsGroup = external_integration.secrets_group
        username = secrets_group.get_secret_value(
            access_type=SecretsGroupAccessTypeChoices.TYPE_HTTP, secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME
        )
        password = secrets_group.get_secret_value(
            access_type=SecretsGroupAccessTypeChoices.TYPE_HTTP, secret_type=SecretsGroupSecretTypeChoices.TYPE_PASSWORD
        )

        default_location_name = self.default_location.name
        default_location_type = self.default_location_type.name
        self.source_adapter = adapters.UnifiAdapter(
            job=self,
            controller_name=self.controller.name,
            default_location_type=default_location_type,
            default_location_name=default_location_name,
            namespace_name=self.namespace.name,
            address_scope_resolver=self.address_scope_resolver,
        )
        self.source_adapter.load(
            host=fqdn_to_ip(url.hostname),
            port=(url.port or 443),
            username=username,
            password=password,
            verify_cert=external_integration.verify_ssl,
            timeout=external_integration.timeout,
        )

    def load_target_adapter(self):
        """Load data from Nautobot into DiffSync models."""
        self.target_adapter = adapters.UnifiNautobotAdapter(job=self, sync=self.sync)
        self.target_adapter.load()

    @staticmethod
    def _read_hardware_models():
        with open(path.join(path.dirname(__file__), "hardware_models.csv"), encoding="utf-8") as csvfile:
            return {record["model"]: record for record in csv.DictReader(csvfile)}

    def run(
        self,
        dryrun,
        debug,
        controller,
        default_location,
        location_type,
        *args,
        namespace=None,
        address_scopes=None,
        sync_wireless=False,
        sync_vlans=False,
        vlan_groups=None,
        **kwargs,
    ):  # pylint: disable=arguments-differ,too-many-arguments,too-many-positional-arguments,attribute-defined-outside-init
        """Perform data synchronization."""
        if not isinstance(sync_wireless, bool):
            raise ValidationError({"sync_wireless": "Must be a boolean."})
        if sync_wireless and not sync_vlans:
            raise ValidationError({"sync_wireless": "Requires sync_vlans for the networks SSIDs carry."})
        self.sync_wireless = sync_wireless
        self.dryrun = dryrun
        self.debug = debug
        self.controller = controller
        if not isinstance(sync_vlans, bool):
            raise ValidationError({"sync_vlans": "Must be a boolean."})
        self.sync_vlans = sync_vlans
        self.vlan_groups = vlan_groups
        self._unifi_vlan_groups = _group_bindings(vlan_groups) if sync_vlans else {}
        self.namespace = namespace if namespace is not None else Namespace.objects.get(name="Global")
        self.address_scope_resolver = AddressScopeResolver(address_scopes, self.namespace.name)
        self.default_location = default_location or controller.location
        self.default_location_type = location_type or self.default_location.location_type
        self.hardware_models = self._read_hardware_models()
        if self.debug:
            self.logger.setLevel(logging.DEBUG)
        else:
            self.logger.setLevel(logging.INFO)

        try:
            super().run(dryrun=self.dryrun, *args, **kwargs)
        finally:
            if getattr(self, "source_adapter", None) is not None:
                _publish_held(self)


register_jobs(UnifiDataSource)
