# pylint: disable=invalid-name
"""Nautobot signal handler functions for panorama_sync."""

import inspect

from django.apps import apps as global_apps
from nautobot.core import settings

from nautobot_ssot_unifi.const import UNIFI_MANUFACTURER, UNIFI_MAP, UNIFI_SSOT_TAG


def _is_unifi_model(model_module, nautobot_model):
    def predicate(obj):
        if not inspect.isclass(obj) or obj.__module__ != model_module.__name__:
            return False
        return issubclass(obj, nautobot_model)

    return predicate


def _setup_dev_environment():
    import os

    from nautobot_ssot_unifi.tests.fixtures import create_controller

    unifi_url = os.getenv("NAUTOBOT_UNIFI_URL")
    unifi_username = os.getenv("NAUTOBOT_UNIFI_USERNAME")
    unifi_password = os.getenv("NAUTOBOT_UNIFI_PASSWORD")

    if unifi_url is None or unifi_username is None or unifi_password is None:
        print(
            "Skipping creation of Unifi Controller and secrets, not all environment variables (NAUTOBOT_UNIFI_URL, NAUTOBOT_UNIFI_USERNAME, NAUTOBOT_UNIFI_PASSWORD) are set"
        )
        return

    create_controller(
        name="Nautobot Unifi",
        remote_url=unifi_url,
        username=unifi_username,
        password=unifi_password,
    )


def nautobot_database_ready_callback(apps=global_apps, **kwargs):
    """Create models needed for this SSoT integration."""
    if settings.DEBUG:
        _setup_dev_environment()

    from nautobot_ssot.contrib import NautobotModel

    from nautobot_ssot_unifi.ssot import models

    predicate = _is_unifi_model(models, NautobotModel)
    ContentType = apps.get_model("contenttypes", "contenttype")
    CustomField = apps.get_model("extras", "customfield")

    Tag = apps.get_model("extras", "tag")
    tag, _ = Tag.objects.get_or_create(name=UNIFI_SSOT_TAG)
    for _, cls in inspect.getmembers(models, predicate):
        if hasattr(cls, "_model"):
            content_type = ContentType.objects.get_for_model(cls._model)  # type: ignore
            tag.content_types.add(content_type)  # type: ignore

    Platform = apps.get_model("dcim", "platform")
    Manufacturer = apps.get_model("dcim", "manufacturer")
    Device = apps.get_model("dcim", "device")
    Interface = apps.get_model("dcim", "interface")

    custom_field, _ = CustomField.objects.get_or_create(
        label="Unifi Port ID",
        key="unifi_port_id",
        type="integer",
    )
    custom_field.content_types.add(ContentType.objects.get_for_model(Interface))  # type: ignore

    manufacturer, _ = Manufacturer.objects.get_or_create(name=UNIFI_MANUFACTURER)

    content_type = ContentType.objects.get_for_model(Device)  # type: ignore
    Role = apps.get_model("extras", "role")
    for info in UNIFI_MAP.values():
        role, _ = Role.objects.get_or_create(name=info["role"])
        role.content_types.add(content_type)  # type: ignore
        Platform.objects.update_or_create(
            name=info["platform"],
            manufacturer=manufacturer,
            defaults={"napalm_driver": info["napalm_driver"]},
        )
