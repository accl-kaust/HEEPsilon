"""Typed declarations for OpenEdgeCGRA's target-owned fabric boundary."""

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Tuple


class FabricError(ValueError):
    """The fabric, mapping package, or native program is not representable."""


@dataclass(frozen=True)
class Resource:
    id: str
    kind: str
    width: Optional[int] = None
    capacity: Optional[int] = None

    def __post_init__(self):
        if not self.id or self.kind not in ("pin", "internal"):
            raise FabricError("resource needs an id and pin/internal kind")
        if self.kind == "pin":
            if (
                isinstance(self.width, bool)
                or not isinstance(self.width, int)
                or self.width < 1
                or self.capacity is not None
            ):
                raise FabricError(f"pin {self.id} needs positive width and no capacity")
        elif (
            isinstance(self.capacity, bool)
            or not isinstance(self.capacity, int)
            or self.capacity < 1
            or self.width is not None
        ):
            raise FabricError(f"internal {self.id} needs positive capacity and no width")

    def to_wire(self):
        result = {"id": self.id, "kind": self.kind}
        result["width" if self.kind == "pin" else "cap"] = (
            self.width if self.kind == "pin" else self.capacity
        )
        return result


@dataclass(frozen=True)
class Allocation:
    resource: str
    units: int = 1
    at: Optional[int] = None
    span: Optional[Tuple[int, int]] = None

    def __post_init__(self):
        if not self.resource or isinstance(self.units, bool) or self.units < 1:
            raise FabricError("allocation needs a resource and positive units")
        if (self.at is None) == (self.span is None):
            raise FabricError("allocation needs exactly one of at or span")
        if self.at is not None and self.at < 0:
            raise FabricError("allocation time must be nonnegative")
        if self.span is not None:
            low, high = self.span
            if low < 0 or high < low:
                raise FabricError("allocation span must be nonnegative and ordered")

    def to_wire(self):
        result = {"res": self.resource, "n": self.units}
        if self.at is not None:
            result["at"] = self.at
        else:
            result["span"] = list(self.span)
        return result

@dataclass(frozen=True)
class Bind:
    name: str
    source: str
    parameter: Optional[str] = None

    def __post_init__(self):
        if not self.name or self.source not in ("node_literal", "node_parameter"):
            raise FabricError("bind needs a name and explicit node source")
        if self.source == "node_literal" and self.parameter is not None:
            raise FabricError("node_literal bind cannot name a parameter")
        if self.source == "node_parameter" and not self.parameter:
            raise FabricError("node_parameter bind needs a parameter key")

    def to_wire(self):
        result = {"name": self.name, "source": self.source}
        if self.parameter is not None:
            result["parameter"] = self.parameter
        return result



@dataclass(frozen=True)
class Template:
    id: str
    role: str
    operation: str
    inputs: Tuple[Tuple[str, int], ...] = ()
    outputs: Tuple[Tuple[str, int], ...] = ()
    allocations: Tuple[Allocation, ...] = ()
    symmetric: Tuple[Tuple[str, ...], ...] = ()
    binds: Tuple[Bind, ...] = ()
    immediates: Tuple[Tuple[str, str], ...] = ()
    hop_weight: Optional[int] = None
    attrs: Mapping[str, Any] = field(default_factory=dict)
    coupled_outputs: Tuple[Tuple[str, ...], ...] = ()

    def __post_init__(self):
        if not self.id or self.role not in ("exec", "route") or not self.operation:
            raise FabricError("template needs id, exec/route role, and operation")
        if self.role == "route":
            if len(self.inputs) != 1 or len(self.outputs) != 1:
                raise FabricError(f"route {self.id} needs one input and one output")
            if isinstance(self.hop_weight, bool) or not isinstance(self.hop_weight, int) or self.hop_weight < 0:
                raise FabricError(f"route {self.id} needs nonnegative hop_weight")
        elif self.hop_weight is not None:
            raise FabricError(f"execution {self.id} cannot declare hop_weight")
        bind_names = [bind.name for bind in self.binds]
        if len(set(bind_names)) != len(bind_names):
            raise FabricError(f"template {self.id} has duplicate binds")
        immediate_inputs = [pin for pin, _ in self.immediates]
        immediate_binds = [bind for _, bind in self.immediates]
        if (
            len(set(immediate_inputs)) != len(immediate_inputs)
            or len(set(immediate_binds)) != len(immediate_binds)
            or set(immediate_binds) & set(bind_names)
        ):
            raise FabricError(f"template {self.id} has invalid immediates")
        if not set(immediate_inputs) <= {pin for pin, _ in self.inputs}:
            raise FabricError(f"template {self.id} immediate input is not declared")
        if any(offset != 0 for _, offset in self.inputs):
            raise FabricError(f"template {self.id} inputs must be consumed at offset zero")
        if any(offset < 0 for _, offset in self.outputs):
            raise FabricError(f"template {self.id} has a negative output offset")
        output_times = {pin: offset for pin, offset in self.outputs}
        coupled_pins = []
        for group in self.coupled_outputs:
            if len(group) < 2:
                raise FabricError(
                    f"template {self.id} coupled output groups need at least two pins"
                )
            if not set(group) <= set(output_times):
                raise FabricError(
                    f"template {self.id} coupled output groups must name "
                    "declared outputs"
                )
            if len({output_times[pin] for pin in group}) != 1:
                raise FabricError(
                    f"template {self.id} coupled outputs need equal access time"
                )
            coupled_pins.extend(group)
        if len(set(coupled_pins)) != len(coupled_pins):
            raise FabricError(
                f"template {self.id} coupled output groups must be disjoint"
            )

    def to_wire(self):
        result = {
            "id": self.id,
            "role": self.role,
            "op": self.operation,
            "ins": [list(item) for item in self.inputs],
            "outs": [list(item) for item in self.outputs],
            "am": [allocation.to_wire() for allocation in self.allocations],
        }
        if self.coupled_outputs:
            result["coupledOutputs"] = [
                list(group) for group in self.coupled_outputs
            ]
        if self.symmetric:
            result["sym"] = [list(group) for group in self.symmetric]
        if self.binds:
            result["binds"] = [bind.to_wire() for bind in self.binds]
        if self.immediates:
            result["immediates"] = [
                {"input": pin, "bind": bind} for pin, bind in self.immediates
            ]
        if self.hop_weight is not None:
            result["hop_weight"] = self.hop_weight
        if self.attrs:
            result["attrs"] = dict(self.attrs)
        return result


@dataclass(frozen=True)
class ComponentSpec:
    name: str
    resources: Tuple[Resource, ...]
    templates: Tuple[Template, ...]
    attrs: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        resources = {resource.id: resource for resource in self.resources}
        if not self.name or len(resources) != len(self.resources):
            raise FabricError(f"component {self.name!r} has invalid resources")
        template_ids = [template.id for template in self.templates]
        if len(template_ids) != len(set(template_ids)):
            raise FabricError(f"component {self.name} has duplicate templates")
        pins = {name for name, resource in resources.items() if resource.kind == "pin"}
        for template in self.templates:
            for pin, _ in template.inputs + template.outputs:
                if pin not in pins:
                    raise FabricError(f"template {template.id} names unknown pin {pin}")
            for allocation in template.allocations:
                resource = resources.get(allocation.resource)
                if resource is None:
                    raise FabricError(
                        f"template {template.id} names unknown resource {allocation.resource}"
                    )
                if resource.kind == "internal" and allocation.units > resource.capacity:
                    raise FabricError(f"template {template.id} exceeds isolated capacity")

    def to_wire(self):
        result = {
            "resources": [resource.to_wire() for resource in self.resources],
            "templates": [template.to_wire() for template in self.templates],
        }
        if self.attrs:
            result["attrs"] = dict(self.attrs)
        return result
