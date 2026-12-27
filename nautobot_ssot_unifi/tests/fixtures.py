"""Test helpers for building a Controller/ExternalIntegration/SecretsGroup for the UniFi job."""

import os
import secrets

from django.contrib.contenttypes.models import ContentType
from django.db.models import Model
from nautobot.circuits.models import CircuitTermination
from nautobot.dcim.models import (
    Cable,
    Controller,
    Device,
    DeviceRedundancyGroup,
    Location,
    LocationType,
    PowerPanel,
    Rack,
    RackGroup,
)
from nautobot.extras.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices
from nautobot.extras.models import ExternalIntegration, Secret, SecretsGroup, SecretsGroupAssociation, Status
from nautobot.ipam.models import VLAN, Prefix, VLANGroup
from nautobot.virtualization.models import Cluster


def create_status(name: str, *model_types: type[Model]):
    content_types = []
    for model_type in model_types:
        content_types.append(ContentType.objects.get_for_model(model_type))
    status, _ = Status.objects.get_or_create(name=name)
    status.content_types.add(*content_types)
    return status


def create_secret(name: str, env_var: str, value: str) -> Secret:
    """Create an Environment Variable Secret for the testing username and password."""
    os.environ[env_var] = value
    secret, _ = Secret.objects.get_or_create(
        name=name,
        defaults={"provider": "environment-variable", "parameters": {"variable": env_var}},
    )
    return secret


def create_location(status: Status, name: str, location_type_name: str, *model_types: type[Model]) -> Location:
    location_type, _ = LocationType.objects.get_or_create(name=location_type_name)
    content_types = []
    for model_type in model_types:
        content_types.append(ContentType.objects.get_for_model(model_type))
    location_type.content_types.add(*content_types)

    location, _ = Location.objects.get_or_create(
        name=name,
        location_type=location_type,
        defaults={"status": status},
    )
    return location


def create_secrets_group(name: str, username: str, password: str) -> SecretsGroup:
    """Create a SecretsGroup with HTTP username/password secrets for testing."""
    secrets_group, _ = SecretsGroup.objects.get_or_create(name=name)
    env_prefix = name.upper().replace(" ", "_")
    username_secret = create_secret(f"{name} Username", f"{env_prefix}_USERNAME", username)
    password_secret = create_secret(f"{name} Password", f"{env_prefix}_PASSWORD", password)

    SecretsGroupAssociation.objects.get_or_create(
        secrets_group=secrets_group,
        access_type=SecretsGroupAccessTypeChoices.TYPE_HTTP,
        secret_type=SecretsGroupSecretTypeChoices.TYPE_USERNAME,
        defaults={"secret": username_secret},
    )
    SecretsGroupAssociation.objects.get_or_create(
        secrets_group=secrets_group,
        access_type=SecretsGroupAccessTypeChoices.TYPE_HTTP,
        secret_type=SecretsGroupSecretTypeChoices.TYPE_PASSWORD,
        defaults={"secret": password_secret},
    )
    return secrets_group


def create_controller(
    name: str = "Test UniFi Controller",
    remote_url: str = "https://unifi.example.com",
    username: str = "test-user",
    password: str | None = None,
    verify_ssl: bool = True,
    timeout: int = 30,
) -> Controller:
    """Create a Controller with correctly initialized ExternalIntegration and SecretsGroup for testing."""
    if password is None:
        password = secrets.token_hex(16)
    active = create_status("Active", Location, Controller)
    secrets_group = create_secrets_group(name, username=username, password=password)
    location = create_location(
        active,
        f"{name} Location",
        "Site",
        Device,
        Rack,
        RackGroup,
        PowerPanel,
        Cable,
        Controller,
        DeviceRedundancyGroup,
        Prefix,
        VLANGroup,
        VLAN,
        CircuitTermination,
        Cluster,
    )
    external_integration, _ = ExternalIntegration.objects.get_or_create(
        name=f"{name} Integration",
        defaults={
            "remote_url": remote_url,
            "secrets_group": secrets_group,
            "verify_ssl": verify_ssl,
            "timeout": timeout,
        },
    )
    controller, _ = Controller.objects.get_or_create(
        name=name,
        defaults={
            "status": active,
            "location": location,
            "external_integration": external_integration,
        },
    )
    return controller
