"""Nautobot DiffSync models for Unifi SSoT."""

from nautobot_ssot_unifi.ssot._clients import (
    _ClientHold,
    _prerequisites as _client_prerequisites,
    _read_observation as _read_client_observation,
    _read_unresolved as _read_unresolved_clients,
    _resolve as _resolve_client,
    _retire as _retire_clients,
    _OBSERVATION_TYPE as _CLIENT_OBSERVATION_TYPE,
    _UNRESOLVED_TYPE as _CLIENT_UNRESOLVED_TYPE,
    _RELATIONSHIP_KEY as _CLIENT_RELATIONSHIP_KEY,
    _VM_RELATIONSHIP_KEY as _VM_CLIENT_RELATIONSHIP_KEY,
)
from nautobot.virtualization.models import VMInterface
from typing import TYPE_CHECKING, Annotated, Optional, Any, TypedDict, ClassVar
import uuid

from diffsync.exceptions import ObjectNotCreated, ObjectNotUpdated, ObjectNotDeleted
from django.db import transaction
from django.core.exceptions import ValidationError
from nautobot_ssot.contrib import NautobotModel, CustomFieldAnnotation, ObjectMetadataAnnotation

from nautobot.extras.models import Tag, Status, Relationship, RelationshipAssociation, ExternalIntegration
from nautobot.dcim.models import DeviceType, Device, Location, ControllerManagedDeviceGroup, Interface
from nautobot.ipam.models import IPAddress, Prefix, IPAddressToInterface, VLAN
from nautobot.ipam.choices import PrefixTypeChoices

from nautobot_ssot_unifi.const import UNIFI_MANUFACTURER, UNIFI_SSOT_TAG
from nautobot_ssot_unifi.ssot._bindings import _BindingHold, _OWNERSHIP_TYPE
from nautobot_ssot_unifi.ssot._ownership import _claim_available

if TYPE_CHECKING:
    from nautobot_ssot_unifi.ssot.adapters import UnifiNautobotAdapter


class ActiveStatusMixin:
    """A mixin that sets the status to active upon creation."""

    @classmethod
    def create(cls, adapter: "UnifiNautobotAdapter", ids, attrs):
        """This overridden method makes sure to set the object status as `Active` when created."""
        attrs["status_id"] = Status.objects.get(name="Active").id
        return super().create(adapter, ids, attrs)


class UnifiModelMixin:
    """Mixin to provide standard functionality for all Unifi Nautobot models."""

    @classmethod
    def get_queryset(cls):
        """All synchronized objects are tagged with the UNIFI_SSOT_TAG."""
        return super().get_queryset().filter(tags__name=UNIFI_SSOT_TAG)

    @classmethod
    def create(cls, adapter: "UnifiNautobotAdapter", ids, attrs):
        """Create will either create or update a Nautobot object.

        This method will first look for a corresponding object in the
        database (by identifier). If found, rather than "creating" a
        new object the existing object must already have UNIFI_SSOT_TAG.
        Untagged objects are not adopted. If not found then the object is created.

        Args:
            adapter (UnifiNautobotAdapter): The diffsync adapter.
            ids (dict): Dictionary of fields and values to find the object.
            attrs (dict): Dictionary of fields and values that need to be assigned.

        Returns:
            NautobotModel: The diffsync model created/updated.
        """
        try:
            obj = cls._model.objects.get(**ids)
            if not obj.tags.filter(name=UNIFI_SSOT_TAG).exists():
                raise ObjectNotCreated("Matching inventory exists outside UniFi ownership; refusing to adopt it.")
            return cls(**{**ids, **attrs, "pk": obj.pk, "adapter": adapter})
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


class SiteModel(ActiveStatusMixin, UnifiModelMixin, NautobotModel):
    """Location model for sites."""

    _model = Location
    _modelname = "site"
    _identifiers = ("name",)
    _attributes = ("location_type__name",)

    name: str
    status_id: uuid.UUID = None
    location_type__name: str = ""


class DeviceTypeModel(UnifiModelMixin, NautobotModel):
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


class _BoundModelMixin:
    """Keep native SSoT writes, guarded by exact ownership in each transaction."""

    @classmethod
    def get_queryset(cls):
        """Load only inventory tagged for UniFi synchronization."""
        return super().get_queryset().filter(tags__name=UNIFI_SSOT_TAG)

    @classmethod
    def create(cls, adapter, ids, attrs):
        """Create inventory and its exact binding in one transaction."""
        session = adapter.job._unifi_bindings
        try:
            with transaction.atomic():
                session.lock()
                if cls._modelname == "interface":
                    session.check_parent(ids["id"], attrs["device__id"])
                cls._guard_extension_fields(adapter, ids["id"], attrs)
                result = session.admit(
                    getattr(cls, "_binding_kind", cls._modelname),
                    ids["id"],
                    lambda: super(_BoundModelMixin, cls).create(adapter, ids, attrs),
                )
                obj = cls._model.objects.get(pk=ids["id"])
                obj.tags.add(Tag.objects.get(name=UNIFI_SSOT_TAG))
                result.pk = obj.pk
                return result
        except _BindingHold as error:
            raise ObjectNotCreated(error.reason) from None

    def update(self, attrs):
        """Require current ownership before each native update."""
        session = self.adapter.job._unifi_bindings
        try:
            with transaction.atomic():
                session.lock()
                session.check(getattr(type(self), "_binding_kind", self._modelname), self.id)
                self._model.objects.select_for_update().get(pk=self.id)
                # Do not reuse a stale ORM object cached during preview.
                self.adapter.cache.invalidate_cache()
                if self._modelname == "interface":
                    session.check_native_parent(self.id, attrs.get("device__id", self.device__id))
                self._guard_extension_fields(self.adapter, self.id, attrs)
                return super().update(attrs)
        except _BindingHold as error:
            raise ObjectNotUpdated(error.reason) from None

    @classmethod
    def _guard_extension_fields(cls, adapter, target_id, attrs):
        """Check only VLAN fields being written or newly claimed."""
        if cls._modelname not in {"interface", "vlan"}:
            return
        ownership = attrs.get("unifi_ownership") or {}
        paths = (
            {"mode", "untagged_vlan", "tagged_vlans"}
            if cls._modelname == "interface"
            else {"name", "vid", "vlan_group", "status"}
        )
        if cls._modelname == "interface":
            session = adapter.job._unifi_bindings
            written = {key.split("__")[0] for key in attrs}
            newly_claimed = set(ownership.get("field_paths", [])) - session.index.claimed_paths("interface", target_id)
            paths &= written | newly_claimed
        if "unifi_ownership" in attrs or any(key.split("__")[0] in paths for key in attrs):
            _claim_available(
                target_id, adapter.job._unifi_bindings.integration_id, lock=True, model=cls._model, paths=paths
            )

    def delete(self):
        """This inventory increment never deletes a Device or Interface."""
        raise ObjectNotDeleted("Automatic UniFi inventory deletion is not enabled.")


class DeviceModel(ActiveStatusMixin, _BoundModelMixin, NautobotModel):
    """Device model."""

    _model = Device
    _modelname = "device"
    _identifiers = ("id",)
    _attributes = (
        "name",
        "controller_managed_device_group__name",
        "controller_managed_device_group__controller__name",
        "device_type__model",
        "role__name",
        "location__name",
        "serial",
        "platform__name",
        "primary_ip4__host",
        "primary_ip6__host",
        "primary_ip4__parent__namespace__name",
        "primary_ip6__parent__namespace__name",
    )
    _perform_delete = True

    id: uuid.UUID
    name: str
    controller_managed_device_group__name: str = None
    controller_managed_device_group__controller__name: str = None
    device_type__model: str
    role__name: str
    location__name: str
    serial: str
    platform__name: str
    primary_ip4__host: Optional[str] = None
    primary_ip6__host: Optional[str] = None
    primary_ip4__parent__namespace__name: Optional[str] = None
    primary_ip6__parent__namespace__name: Optional[str] = None

    status_id: uuid.UUID = None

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
        attrs = dict(attrs)
        primary_attrs = cls._pop_primary_attrs(attrs)
        result = super().create(adapter, ids, attrs)
        if result is not None:
            result._defer_primary_attrs(adapter, primary_attrs)
        return result

    @classmethod
    def _pop_primary_attrs(cls, attrs, current=None):
        primary_attrs = {}
        for family in ("primary_ip4", "primary_ip6"):
            host_field = f"{family}__host"
            namespace_field = f"{family}__parent__namespace__name"
            if host_field in attrs or namespace_field in attrs:
                host = attrs.pop(host_field, getattr(current, host_field, None))
                namespace = attrs.pop(namespace_field, getattr(current, namespace_field, None))
                primary_attrs[host_field] = host
                primary_attrs[namespace_field] = namespace if host else None
        return primary_attrs

    def _defer_primary_attrs(self, adapter, attrs):
        session = getattr(adapter.job, "_unifi_bindings", None)
        if not attrs or (session is not None and self.id in session.retained_primaries):
            return
        info = {"device": self.get_identifiers()}
        for family in ("primary_ip4", "primary_ip6"):
            if f"{family}__host" in attrs:
                host = attrs[f"{family}__host"]
                info[family] = (
                    {
                        "host": host,
                        "parent__namespace__name": attrs[f"{family}__parent__namespace__name"],
                    }
                    if host
                    else None
                )
        adapter._primary_ips.append(info)
        for field, value in attrs.items():
            setattr(self, field, value)

    def update(self, attrs):
        """Defer primary updates until native interface assignments exist."""
        attrs = dict(attrs)
        primary_attrs = self._pop_primary_attrs(attrs, current=self)
        result = super().update(attrs)
        if result is not None:
            self._defer_primary_attrs(self.adapter, primary_attrs)
        return result


class DeviceGroupModel(UnifiModelMixin, NautobotModel):
    """DeviceGroup model."""

    _model = ControllerManagedDeviceGroup
    _modelname = "device_group"
    _identifiers = (
        "controller__name",
        "name",
    )
    _attributes = tuple()

    controller__name: str
    name: str


class InterfaceModel(ActiveStatusMixin, _BoundModelMixin, NautobotModel):
    """Native UUID identity, separate from the editable source label."""

    _model = Interface
    _modelname = "interface"
    _identifiers = ("id",)
    _attributes = (
        "label",
        "device__id",
        "type",
        "unifi_port_id",
    )
    _perform_delete = True

    id: uuid.UUID
    label: str
    name: str = ""
    device__id: uuid.UUID

    type: str
    unifi_port_id: Annotated[Optional[int], CustomFieldAnnotation(name="unifi_port_id")] = None

    status_id: uuid.UUID = None

    @classmethod
    def create(cls, adapter: "UnifiNautobotAdapter", ids, attrs):
        """Create a new interface.

        This overridden create will set the interface name. That way the interface name
        can be changed (so that Napalm stuff matches Nautobot) but the ssot job
        can still find the interfaces.
        """
        attrs = {**attrs, "name": attrs["label"]}
        return super().create(adapter, ids, attrs)


class _VlanReference(TypedDict):
    id: uuid.UUID


class VlanInterfaceModel(InterfaceModel):
    """Opt-in presence-aware native VLAN membership with transactional claims."""

    _attributes = InterfaceModel._attributes + ("mode", "untagged_vlan__id", "tagged_vlans", "unifi_ownership")
    mode: str = ""
    untagged_vlan__id: Optional[uuid.UUID] = None
    tagged_vlans: list[_VlanReference] = []
    unifi_ownership: Annotated[
        Optional[dict[str, Any]], ObjectMetadataAnnotation(metadata_type_name=_OWNERSHIP_TYPE, data_type="json")
    ] = None

    def update(self, attrs):
        """Only authoritative membership fields may change after target loading."""
        attrs = dict(attrs)
        base_field_count = len(InterfaceModel._attributes)
        fields = self._attributes[base_field_count:]
        if self.id in self.adapter.job._unifi_bindings.retained_membership:
            authoritative = self.adapter.job._unifi_bindings.membership_fields.get(self.id, frozenset())
            for field in fields:
                if field not in authoritative and not (field == "unifi_ownership" and authoritative):
                    attrs.pop(field, None)
        elif any(field in attrs for field in fields):
            for field in fields:
                attrs.setdefault(field, getattr(self, field))
        return super().update(attrs)

    @classmethod
    def _update_obj_with_parameters(cls, obj, parameters, adapter):
        # Native validation sees the desired mode, not a stale tagged set that
        # would forbid an otherwise valid tagged -> access transition.
        if (
            "mode" in parameters
            and "tagged_vlans" in parameters
            and obj.pk
            and Interface.objects.filter(pk=obj.pk).exists()
        ):
            obj.tagged_vlans.clear()
        return super()._update_obj_with_parameters(obj, parameters, adapter)


class VLANModel(ActiveStatusMixin, _BoundModelMixin, NautobotModel):
    """Exact source network identity, distinct from mutable VID and name."""

    _model = VLAN
    _modelname = "vlan"
    _identifiers = ("id",)
    _attributes = ("name", "vid", "vlan_group__id", "status__name", "unifi_ownership")
    id: uuid.UUID
    name: str
    vid: int
    vlan_group__id: uuid.UUID
    status__name: str = "Active"
    status_id: Optional[uuid.UUID] = None
    unifi_ownership: Annotated[
        dict[str, Any], ObjectMetadataAnnotation(metadata_type_name=_OWNERSHIP_TYPE, data_type="json")
    ]


class _ClientObservationMixin:
    """Observation write for a client interface: one metadata document plus its attachment association.

    SSoT does not wrap a sync in one transaction; this write is atomic per client only.
    """

    _kind: ClassVar[str] = ""
    _relationship_key: ClassVar[str] = ""

    @classmethod
    def _update_obj_with_parameters(cls, obj, parameters, adapter):
        """Use the framework's metadata writer without saving the client's interface."""
        if set(parameters) != {"client_observations"}:
            raise ValueError("Unsupported UniFi client mutation.")
        cls._set_object_metadata_fields(
            {
                "client_observations": (
                    cls.get_attr_annotation("client_observations"),
                    parameters["client_observations"],
                )
            },
            obj,
            adapter,
        )

    @classmethod
    def create(cls, adapter, ids, attrs):
        """A first observation lands on an existing interface, never a new one."""
        instance = cls(adapter=adapter, pk=ids["id"], **ids)
        try:
            return instance.update(attrs)
        except ObjectNotUpdated:
            raise ObjectNotCreated("UniFi client observation transaction failed.") from None

    def update(self, attrs):
        """Re-resolve identity, move the single attachment, then write the document."""
        session = self.adapter.job._unifi_bindings
        proof = self.adapter.job._unifi_client_proofs[self.id]
        document = attrs["client_observations"]
        try:
            with transaction.atomic():
                session.lock()
                previous = _read_client_observation(
                    self._model, self.id, session.integration_id, proof["site_id"], lock=True
                )
                if previous != self.client_observations:
                    # The diff used a different baseline; do not erase newer history.
                    raise _ClientHold("incomplete-membership")
                _client_prerequisites()
                self._model.objects.select_for_update().get(pk=self.id)
                if document["presence"] == "observed":
                    if _resolve_client(document["mac"], session.integration_id, proof["site_id"]) != (
                        self._kind,
                        self.id,
                    ):
                        raise _ClientHold("identity-conflict")
                    self._move_attachment(session, document["attachment"]["interface_id"])
                self.adapter.cache.invalidate_cache()
                return super().update(attrs)
        except (
            _BindingHold,
            _ClientHold,
            ValueError,
            ValidationError,
            Interface.DoesNotExist,
            Relationship.DoesNotExist,
        ):
            raise ObjectNotUpdated("UniFi client observation transaction failed.") from None

    def _move_attachment(self, session, attachment_id):
        relationship = Relationship.objects.get(key=self._relationship_key)
        current = RelationshipAssociation.objects.filter(relationship=relationship, destination_id=self.id)
        if attachment_id is None:
            # Reported on a radio that does not resolve to one AP-radio interface.
            current.delete()
            return
        target = uuid.UUID(attachment_id)
        session.check("interface", target)
        session.check_native_parent(target)
        Interface.objects.select_for_update().get(pk=target)
        current.exclude(source_id=target).delete()
        if not current.filter(source_id=target).exists():
            RelationshipAssociation(
                relationship=relationship,
                source_type=relationship.source_type,
                destination_type=relationship.destination_type,
                source_id=target,
                destination_id=self.id,
            ).validated_save()

    def delete(self):
        """Last-known client observations are retained."""
        raise ObjectNotDeleted("UniFi client observations are retained.")


class ClientObservationModel(_ClientObservationMixin, NautobotModel):
    """Observed network/attachment on a matched Device interface."""

    _model = Interface
    _modelname = "client_observation"
    _kind: ClassVar[str] = "interface"
    _relationship_key: ClassVar[str] = _CLIENT_RELATIONSHIP_KEY
    _identifiers = ("id",)
    _attributes = ("client_observations",)
    id: uuid.UUID
    client_observations: Annotated[
        Optional[dict[str, Any]],
        ObjectMetadataAnnotation(metadata_type_name=_CLIENT_OBSERVATION_TYPE, data_type="json"),
    ] = None


class VMClientObservationModel(_ClientObservationMixin, NautobotModel):
    """Observed network/attachment on a matched virtual machine interface."""

    _model = VMInterface
    _modelname = "vm_client_observation"
    _kind: ClassVar[str] = "vminterface"
    _relationship_key: ClassVar[str] = _VM_CLIENT_RELATIONSHIP_KEY
    _identifiers = ("id",)
    _attributes = ("client_observations",)
    id: uuid.UUID
    client_observations: Annotated[
        Optional[dict[str, Any]],
        ObjectMetadataAnnotation(metadata_type_name=_CLIENT_OBSERVATION_TYPE, data_type="json"),
    ] = None


class UnresolvedClientsModel(NautobotModel):
    """The integration's pending-review record; entries retire only after the matched write succeeds."""

    _model = ExternalIntegration
    _modelname = "unresolved_clients"
    _identifiers = ("id",)
    _attributes = ("unresolved_clients",)
    id: uuid.UUID
    unresolved_clients: Annotated[
        Optional[dict[str, Any]],
        ObjectMetadataAnnotation(metadata_type_name=_CLIENT_UNRESOLVED_TYPE, data_type="json"),
    ] = None

    @classmethod
    def _update_obj_with_parameters(cls, obj, parameters, adapter):
        """Write the document without saving the integration itself."""
        if set(parameters) != {"unresolved_clients"}:
            raise ValueError("Unsupported UniFi unresolved-client mutation.")
        cls._set_object_metadata_fields(
            {
                "unresolved_clients": (
                    cls.get_attr_annotation("unresolved_clients"),
                    parameters["unresolved_clients"],
                )
            },
            obj,
            adapter,
        )

    @classmethod
    def create(cls, adapter, ids, attrs):
        """The integration always exists; this only writes its document."""
        instance = cls(adapter=adapter, pk=ids["id"], **ids)
        try:
            return instance.update(attrs)
        except ObjectNotUpdated:
            raise ObjectNotCreated("UniFi unresolved-client transaction failed.") from None

    def update(self, attrs):
        """Runs after the matched writes; retains any entry whose matched write is unverified."""
        session = self.adapter.job._unifi_bindings
        try:
            with transaction.atomic():
                session.lock()
                previous = _read_unresolved_clients(self.id, lock=True)
                if previous != self.unresolved_clients:
                    raise _ClientHold("incomplete-membership")
                _client_prerequisites()
                document = _retire_clients(
                    previous,
                    attrs["unresolved_clients"],
                    self.adapter.job._unifi_client_retire,
                    session.integration_id,
                )
                self.adapter.cache.invalidate_cache()
                return super().update({"unresolved_clients": document})
        except (_BindingHold, _ClientHold, ValueError, ValidationError):
            raise ObjectNotUpdated("UniFi unresolved-client transaction failed.") from None

    def delete(self):
        """Pending observations are retained."""
        raise ObjectNotDeleted("UniFi unresolved client observations are retained.")


class PrefixModel(ActiveStatusMixin, UnifiModelMixin, NautobotModel):
    """DiffSync model for Prefix."""

    _model = Prefix
    _modelname = "prefix"
    _identifiers = ("namespace__name", "network", "prefix_length")
    _attributes = tuple()

    network: str
    prefix_length: int
    namespace__name: str = "Global"

    status_id: uuid.UUID = None
    type: str = None

    @classmethod
    def create(cls, adapter: "UnifiNautobotAdapter", ids, attrs):
        """This overridden method makes sure to set the prefix type when created."""
        attrs["type"] = PrefixTypeChoices.TYPE_NETWORK
        return super().create(adapter, ids, attrs)


class IPAddressModel(ActiveStatusMixin, UnifiModelMixin, NautobotModel):
    """DiffSync model for IP Addresses."""

    _model = IPAddress
    _modelname = "ip_address"
    _identifiers = (
        "parent__namespace__name",
        "host",
    )
    _attributes = (
        "mask_length",
        "parent__network",
        "parent__prefix_length",
    )

    host: str
    parent__namespace__name: str = "Global"
    mask_length: int
    parent__network: str
    parent__prefix_length: int

    status_id: uuid.UUID = None

    def update(self, attrs):
        """Resolve parent changes with their complete namespace-scoped identity."""
        if "parent__network" in attrs or "parent__prefix_length" in attrs:
            attrs = {
                "parent__namespace__name": self.parent__namespace__name,
                "parent__network": self.parent__network,
                "parent__prefix_length": self.parent__prefix_length,
                **attrs,
            }
        return super().update(attrs)


class IPAddressToInterfaceModel(NautobotModel):
    """DiffSync model for assigning IP Addresses to interfaces."""

    _model = IPAddressToInterface
    _modelname = "ip_address_to_interface"
    _identifiers = (
        "ip_address__parent__namespace__name",
        "ip_address__host",
        "interface__id",
    )

    _attributes = tuple()

    @classmethod
    def create(cls, adapter: "UnifiNautobotAdapter", ids, attrs):
        """Keep assignment ownership checks inside the binding transaction."""
        with transaction.atomic():
            adapter.job._unifi_bindings.lock()
            return cls._create_assignment(adapter, ids, attrs)

    @classmethod
    def _create_assignment(cls, adapter, ids, attrs):
        """Require owned endpoints even when native sync continues after a failed create."""
        parameters = {**ids, **attrs}
        for relation, model in (("ip_address", IPAddressModel), ("interface", InterfaceModel)):
            lookup = {
                key.removeprefix(f"{relation}__"): value
                for key, value in parameters.items()
                if key.startswith(f"{relation}__")
            }
            try:
                model.get_queryset().get(**lookup)
            except model._model.DoesNotExist:
                raise ObjectNotCreated("Assignment endpoints must exist and be UniFi-owned.") from None
        try:
            adapter.job._unifi_bindings.check("interface", parameters["interface__id"])
            adapter.job._unifi_bindings.check_native_parent(parameters["interface__id"])
        except _BindingHold as error:
            raise ObjectNotCreated(error.reason) from None
        return super().create(adapter, ids, attrs)

    @classmethod
    def get_queryset(cls):
        """Read only assignments whose address and interface are UniFi-owned."""
        # Native assignment records do not support tags. Ownership belongs to
        # both endpoints; loading unrelated assignments can fail when their
        # interfaces have no UniFi controller-managed device group.
        return (
            super()
            .get_queryset()
            .filter(
                interface__tags__name=UNIFI_SSOT_TAG,
                ip_address__tags__name=UNIFI_SSOT_TAG,
            )
            .distinct()
        )

    ip_address__host: str
    ip_address__parent__namespace__name: str = "Global"
    interface__id: uuid.UUID
