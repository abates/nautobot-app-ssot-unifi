"""Jobs for Unifi SSoT integration."""

import csv
import logging
from os import path
from typing import cast
from urllib.parse import urlparse

from django.core.exceptions import ValidationError
from nautobot.apps.jobs import BooleanVar, Job, ObjectVar, register_jobs
from nautobot.dcim.models import Controller, Location, LocationType
from nautobot.extras.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices
from nautobot.extras.models import ExternalIntegration, SecretsGroup, SecretsGroupAssociation
from nautobot_ssot.jobs.base import DataSource

from nautobot_ssot_unifi.ssot import adapters

name = "Unifi SSoT"  # pylint: disable=invalid-name


class UnifiDataSource(DataSource, Job):
    """Unifi SSoT Data Source."""

    debug_var = BooleanVar(label="Debug", description="Enable for more verbose debug logging", default=False)
    debug: bool

    controller_var = ObjectVar(label="Controller", description="Unifi Controller to sync with", model=Controller)
    controller: Controller

    location_type_var = ObjectVar(
        label="Location Type",
        description="Default location type. If locations are added, this location type will be used for the new locations.",
        model=LocationType,
        required=False,
    )
    location_type: LocationType

    default_location_var = ObjectVar(
        label="Default Location",
        description="Override the 'default' site with this location. If not specified, the controller's location will be used.",
        model=Location,
        required=False,
    )
    default_location: Location

    class Meta:  # type: ignore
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
        remote_url = cast(ExternalIntegration, controller.external_integration).remote_url
        url = urlparse(remote_url)
        if url.scheme not in ["http", "https"]:
            raise ValidationError(
                {
                    "controller": f"Unifi SSoT requires either HTTP or HTTPS for the external integration, not {url.scheme} that is currently specified in the remote url {remote_url}"
                }
            )

        try:
            secrets_group: SecretsGroup = cast(
                SecretsGroup, cast(ExternalIntegration, controller.external_integration).secrets_group
            )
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
        default_location_name = self.default_location.name
        default_location_type = self.default_location_type.name
        self.source_adapter = adapters.UnifiAdapter(
            job=self,
            controller=self.controller,
            default_location_type=default_location_type,
            default_location_name=default_location_name,
        )
        self.source_adapter.load()

    def load_target_adapter(self):
        """Load data from Nautobot into DiffSync models."""
        self.target_adapter = adapters.UnifiNautobotAdapter(job=self, sync=self.sync)
        self.target_adapter.load()

    def run(
        self,
        dryrun: bool,
        debug_var: bool,
        controller_var: Controller,
        default_location_var: Location,
        location_type_var: LocationType,
        *args,
        **kwargs,
    ):  # pylint: disable=arguments-differ,too-many-arguments,too-many-positional-arguments,attribute-defined-outside-init
        """Perform data synchronization."""
        self.dryrun = dryrun
        self.debug = debug_var
        self.controller = controller_var
        self.default_location = default_location_var or self.controller.location
        self.default_location_type = location_type_var or self.default_location.location_type
        self.hardware_models = {}
        if self.debug:
            self.logger.setLevel(logging.DEBUG)
        else:
            self.logger.setLevel(logging.INFO)
        with open(path.join(path.dirname(__file__), "hardware_models.csv"), encoding="utf-8") as csvfile:
            reader = csv.DictReader(csvfile)
            for record in reader:
                self.hardware_models[record["model"]] = record

        super().run(dryrun=self.dryrun, *args, **kwargs)


register_jobs(UnifiDataSource)
