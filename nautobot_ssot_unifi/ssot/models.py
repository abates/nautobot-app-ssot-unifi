"""Nautobot DiffSync models for Unifi SSoT."""

from typing import TYPE_CHECKING, Annotated, ClassVar, cast
import uuid

from nautobot.apps.models import PrimaryModel
from nautobot.dcim.models import ControllerManagedDeviceGroup, Device, DeviceType, Interface, Location
from nautobot.extras.models import Status, Tag
from nautobot.ipam.choices import PrefixTypeChoices
from nautobot.ipam.models import IPAddress, IPAddressToInterface, Prefix
from nautobot_ssot.contrib import CustomFieldAnnotation, NautobotModel

from nautobot_ssot_unifi.const import UNIFI_MANUFACTURER, UNIFI_SSOT_TAG


class BaseUnifiModel(NautobotModel):
    """Base model class to help with type hinting."""

    _model: ClassVar[type[PrimaryModel]]  # type: ignore

    @classmethod
    def create(cls, adapter: "UnifiNautobotAdapter", ids: dict, attrs: dict) -> NautobotModel:  # type: ignore
        """Overridden create method to handle type-checking of the adapter type."""
        return super().create(adapter, ids, attrs)  # type: ignore


if TYPE_CHECKING:
    from nautobot_ssot_unifi.ssot.adapters import UnifiNautobotAdapter

    BaseMixin = BaseUnifiModel
else:
    BaseMixin = object


class ActiveStatusMixin(BaseMixin):
    """A mixin that sets the status to active upon creation."""

    @classmethod
    def create(cls, adapter: "UnifiNautobotAdapter", ids, attrs):
        """This overridden method makes sure to set the object status as `Active` when created."""
        attrs["status_id"] = Status.objects.get(name="Active").id
        return super().create(adapter, ids, attrs)


class UnifiModelMixin(BaseMixin):
    """Mixin to provide standard functionality for all Unifi Nautobot models."""

    @classmethod
    def get_queryset(cls):
        """All synchronized objects are tagged with the UNIFI_SSOT_TAG."""
        return super().get_queryset().filter(tags__name=UNIFI_SSOT_TAG)

    @classmethod
    def create(cls, adapter: "UnifiNautobotAdapter", ids, attrs) -> NautobotModel:
        """Create will either create or update a Nautobot object.

        This method will first look for a corresponding object in the
        database (by identifier). If found, rather than "creating" a
        new object the existing object will be tagged with the UNIFI_SSOT_TAG
        and then updated with the attributes. If not found then
        the object is created.

        Args:
            adapter (UnifiNautobotAdapter): The diffsync adapter.
            ids (dict): Dictionary of fields and values to find the object.
            attrs (dict): Dictionary of fields and values that need to be assigned.

        Returns:
            NautobotModel: The diffsync model created/updated.
        """
        try:
            obj = cls._model.objects.get(**ids)
            obj.tags.add(Tag.objects.get(name=UNIFI_SSOT_TAG))
            return cls(**{**ids, **attrs, "pk": obj.pk})
        except cls._model.DoesNotExist:
            model = super().create(adapter, ids, attrs)
            cls._model.objects.get(**ids).tags.add(Tag.objects.get(name=UNIFI_SSOT_TAG))
            return model

    def delete(self):
        """Remove the UNIFI_SSOT_TAG from a model.

        Returns:
            NautobotModel: Returns `self`
        """
        self.get_from_db().tags.remove(Tag.objects.get(name=UNIFI_SSOT_TAG))
        if getattr(self, "_perform_delete", False):
            return super().delete()
        return self


class SiteModel(ActiveStatusMixin, UnifiModelMixin, BaseUnifiModel):
    """Location model for sites."""

    _model = Location
    _modelname = "site"
    _identifiers = ("name",)
    _attributes = ("location_type__name",)

    name: str
    status_id: uuid.UUID | None = None
    location_type__name: str = ""

    def update(self, attrs):
        """Apply the default location type only when the location is first created.

        An existing location (whether already tracked by this integration or
        adopted by name via `UnifiModelMixin.create`) keeps whatever location
        type it already has; only a brand-new location gets the configured
        default.
        """
        attrs.pop("location_type__name", None)
        return super().update(attrs)


class DeviceTypeModel(UnifiModelMixin, BaseUnifiModel):
    """DeviceType model."""

    _model = DeviceType
    _modelname = "device_type"
    _identifiers = (
        "manufacturer__name",
        "model",
    )
    _attributes = ("part_number",)

    manufacturer__name: str = UNIFI_MANUFACTURER
    model: str

    part_number: str = ""


class DeviceModel(ActiveStatusMixin, UnifiModelMixin, BaseUnifiModel):
    """Device model."""

    _model = Device
    _modelname = "device"
    _identifiers = (
        "name",
        "controller_managed_device_group__name",
        "controller_managed_device_group__controller__name",
    )
    _attributes = (
        "device_type__model",
        "role__name",
        "location__name",
        "serial",
        "platform__name",
        "primary_ip4__host",
        "primary_ip6__host",
    )
    _perform_delete = True

    name: str
    controller_managed_device_group__name: str | None = None
    controller_managed_device_group__controller__name: str | None = None
    device_type__model: str
    role__name: str
    location__name: str
    serial: str
    platform__name: str
    primary_ip4__host: str | None = None
    primary_ip6__host: str | None = None

    status_id: uuid.UUID | None = None

    @classmethod
    def create(cls, adapter: "UnifiNautobotAdapter", ids, attrs):
        """Create the device.

        This overridden method removes the primary IP addresses since those
        cannot be set until after the interfaces are created. The primary IPs
        are set in the `sync_complete` callback of the adapter.

        Args:
            adapter (UnifiNautobotAdapter): The nautobot sync adapter.
            ids (dict[str, Any]): The natural keys for the device.
            attrs (dict[str, Any]): The attributes to assign to the newly created
                device.

        Returns:
            DeviceModel: The device model.
        """
        if attrs["primary_ip4__host"] or attrs["primary_ip6__host"]:
            adapter._primary_ips.append(
                {
                    "device": {**ids},
                    "primary_ip4": attrs.pop("primary_ip4__host", None),
                    "primary_ip6": attrs.pop("primary_ip6__host", None),
                }
            )
        return super().create(adapter, ids, attrs)

    def update(self, attrs):
        """Defer primary IP assignment, same as `create`.

        On a resync, the interfaces and IP-to-interface assignments for this
        cycle may not exist yet when devices are updated (devices are
        processed before interfaces in `top_level`), so Nautobot would reject
        a primary IP that isn't yet assigned to one of the device's
        interfaces. The primary IPs are set in the `sync_complete` callback
        of the adapter instead.
        """
        primary_ip4 = attrs.pop("primary_ip4__host", None)
        primary_ip6 = attrs.pop("primary_ip6__host", None)
        if primary_ip4 or primary_ip6:
            cast("UnifiNautobotAdapter", self.adapter)._primary_ips.append(
                {
                    "device": {**self.get_identifiers()},
                    "primary_ip4": primary_ip4,
                    "primary_ip6": primary_ip6,
                }
            )
        return super().update(attrs)


class DeviceGroupModel(UnifiModelMixin, BaseUnifiModel):
    """DeviceGroup model."""

    _model = ControllerManagedDeviceGroup
    _modelname = "device_group"
    _identifiers = (
        "controller__name",
        "name",
    )
    _attributes = ()

    controller__name: str
    name: str


class InterfaceModel(ActiveStatusMixin, UnifiModelMixin, BaseUnifiModel):
    """DeviceGroup model."""

    _model = Interface
    _modelname = "interface"
    _identifiers = (
        "label",
        "device__name",
        "device__controller_managed_device_group__name",
        "device__controller_managed_device_group__controller__name",
    )

    _attributes = (
        "type",
        "unifi_port_id",
    )
    _perform_delete = True

    label: str
    name: str = ""
    device__name: str
    device__controller_managed_device_group__name: str
    device__controller_managed_device_group__controller__name: str

    type: str
    unifi_port_id: Annotated[int | None, CustomFieldAnnotation(key="unifi_port_id")]

    status_id: uuid.UUID | None = None

    @classmethod
    def create(cls, adapter: "UnifiNautobotAdapter", ids, attrs):
        """Create a new interface.

        This overridden create will set the interface name. That way the interface name
        can be changed (so that Napalm stuff matches Nautobot) but the ssot job
        can still find the interfaces.
        """
        attrs["name"] = ids["label"]
        return super().create(adapter, ids, attrs)


class PrefixModel(ActiveStatusMixin, UnifiModelMixin, BaseUnifiModel):
    """DiffSync model for Prefix."""

    _model = Prefix
    _modelname = "prefix"
    _identifiers = ("network", "prefix_length")
    _attributes = ()

    network: str
    prefix_length: int

    status_id: uuid.UUID | None = None
    type: str | None = None

    @classmethod
    def create(cls, adapter: "UnifiNautobotAdapter", ids, attrs):
        """This overridden method makes sure to set the prefix type when created."""
        attrs["type"] = PrefixTypeChoices.TYPE_NETWORK
        return super().create(adapter, ids, attrs)


class IPAddressModel(ActiveStatusMixin, UnifiModelMixin, BaseUnifiModel):
    """DiffSync model for IP Addresses."""

    _model = IPAddress
    _modelname = "ip_address"
    _identifiers = (
        "host",
        "mask_length",
    )
    _attributes = (
        "parent__network",
        "parent__prefix_length",
    )

    host: str
    mask_length: int
    parent__network: str
    parent__prefix_length: int

    status_id: uuid.UUID | None = None


class IPAddressToInterfaceModel(NautobotModel):
    """DiffSync model for assigning IP Addresses to interfaces."""

    _model = IPAddressToInterface  # type: ignore
    _modelname = "ip_address_to_interface"
    _identifiers = (
        "ip_address__host",
        "interface__label",
        "interface__device__name",
        "interface__device__controller_managed_device_group__name",
        "interface__device__controller_managed_device_group__controller__name",
    )

    _attributes = ()

    ip_address__host: str
    interface__label: str
    interface__device__name: str
    interface__device__controller_managed_device_group__name: str
    interface__device__controller_managed_device_group__controller__name: str
