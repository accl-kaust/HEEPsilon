"""One OpenEdgeDesign owns fabric identity and exact native lowering."""

import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Mapping, Optional, Union

from .abi import (
    FLAG_SOURCES,
    IMMEDIATE_WIDTH,
    MUX_SOURCES,
    NOP_INSTRUCTION,
    Instruction,
    OpenEdgeParameters,
    encode_instruction,
    assert_rtl_conformance,
    encode_kernel_word,
)
from .mapping import MappingPackage
from .model import Allocation, Bind, ComponentSpec, FabricError, Resource, Template
from .program import (
    InstructionTiming,
    KernelMetadata,
    NativeDecision,
    NativeProgram,
)

FABRIC_SCHEMA = "cgra-fabric/1"
_DATA_SOURCES = tuple(MUX_SOURCES)
_FLAG_SOURCES = tuple(FLAG_SOURCES)
_BINARY_OPERATIONS = {
    "ADD": "SADD",
    "SUB": "SSUB",
    "MUL": "SMUL",
    "FXPMUL": "FXPMUL",
    "SHL": "SLL",
    "LSHR": "SRL",
    "ASHR": "SRA",
    "AND": "LAND",
    "OR": "LOR",
    "XOR": "LXOR",
    "NAND": "LNAND",
    "NOR": "LNOR",
    "XNOR": "LNXOR",
}
_COMMUTATIVE = {
    "ADD", "MUL", "FXPMUL", "AND", "OR", "XOR", "NAND", "NOR", "XNOR"
}
_BRANCH_OPERATIONS = ("BEQ", "BNE", "BLT", "BGE")


@dataclass(frozen=True)
class _Action:
    kind: str
    field: Optional[str] = None
    value: Optional[object] = None
    operation: Optional[str] = None
    memory: Optional[str] = None
    control: Optional[str] = None
    io_direction: Optional[str] = None
    bind: Optional[str] = None


@dataclass(frozen=True)
class _Word:
    mux_a: str = "ZERO"
    mux_b: str = "ZERO"
    operation: str = "NOP"
    register: Optional[int] = None
    flag: str = "SELF"
    immediate: int = 0

    def instruction(self):
        return Instruction(
            self.mux_a,
            self.mux_b,
            self.operation,
            self.register,
            self.flag,
            self.immediate,
        )


class OpenEdgeDesign:
    """Exact boundary for one generated RTL and one native kernel column group.

    Mapping time is a completed program-counter epoch. Physical clock expansion
    is target-owned and reported in ``NativeProgram.timing``; the native PC does
    not advance while the multiplier or column memory interface stalls.
    """

    def __init__(
        self,
        num_rows=4,
        num_columns=4,
        max_columns=4,
        instructions_per_pe=32,
        context_memory_depth=128,
        kernel_memory_depth=16,
        *,
        kernel_id=1,
        kernel_columns=(0,),
        kernel_start_address=0,
        pointer_increment=4,
        rtl_package=None,
    ):
        self.parameters = OpenEdgeParameters(
            num_rows,
            num_columns,
            max_columns,
            instructions_per_pe,
            context_memory_depth,
            kernel_memory_depth,
        )
        self.rtl_package = (
            Path(__file__).resolve().parents[1] / "hw/rtl/cgra_pkg.sv.tpl"
            if rtl_package is None
            else Path(rtl_package)
        )
        assert_rtl_conformance(self.rtl_package)
        if (
            isinstance(kernel_id, bool)
            or not isinstance(kernel_id, int)
            or not 1 <= kernel_id < kernel_memory_depth
        ):
            raise FabricError("kernel_id must be a nonzero KMEM index")
        self.kernel_id = kernel_id
        self.kernel_columns = tuple(kernel_columns)
        encode_kernel_word(
            self.parameters,
            columns=self.kernel_columns,
            start_address=kernel_start_address,
            instruction_count=1,
        )
        if tuple(sorted(self.kernel_columns)) != self.kernel_columns:
            raise FabricError(
                "kernel_columns must be strictly ascending so synchronizer "
                "relocation preserves IMEM column-block order"
            )
        available_contexts = (
            self.parameters.context_memory_depth - kernel_start_address
        )
        self.context_count = min(
            self.parameters.instructions_per_pe,
            available_contexts // len(self.kernel_columns),
        )
        if self.context_count < 1:
            raise FabricError(
                "kernel column blocks leave no complete instruction epoch "
                "in context memory"
            )
        low = -(1 << (IMMEDIATE_WIDTH - 1))
        high = (1 << (IMMEDIATE_WIDTH - 1)) - 1
        if (
            isinstance(pointer_increment, bool)
            or not isinstance(pointer_increment, int)
            or not low <= pointer_increment <= high
        ):
            raise FabricError("pointer_increment must fit signed 13 bits")
        self.kernel_start_address = kernel_start_address
        self.pointer_increment = pointer_increment
        self._pe_spec, self._actions = self._pe_component()
        self._templates = {
            template.id: template for template in self._pe_spec.templates
        }
        self._document = self._compose()
        self.fingerprint = self._fingerprint(self._document)
        self._document["meta"]["fingerprint"] = self.fingerprint

    @staticmethod
    def _fingerprint(document):
        structural = {
            key: value for key, value in document.items() if key not in ("meta", "tech")
        }
        canonical = json.dumps(
            structural, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _pe_component(self):
        resources = []
        templates = []
        actions = {}

        def add(template, action):
            templates.append(template)
            actions[template.id] = action

        for _ in range(1):
            pin_widths = {}
            for source in _DATA_SOURCES:
                pin_widths[f"src_{source}"] = 32
            for source in _FLAG_SOURCES:
                pin_widths[f"flag_{source}"] = 2
            for role, width in (
                ("mux_a", 32),
                ("alu_a", 32),
                ("mux_b", 32),
                ("alu_b", 32),
                ("flag_mux", 2),
                ("alu_flag", 2),
                ("data_out", 32),
                ("flag_out", 2),
            ):
                pin_widths[role] = width
            for register in range(4):
                pin_widths[f"reg{register}_in"] = 32
                pin_widths[f"reg{register}_out"] = 32
            resources.extend(
                Resource(name, "pin", width=width)
                for name, width in pin_widths.items()
            )
            resources.extend(
                (
                    Resource("issue", "internal", capacity=1),
                    Resource("register_write_port", "internal", capacity=1),
                    Resource("mux_a_select", "internal", capacity=1),
                    Resource("mux_b_select", "internal", capacity=1),
                    Resource("flag_select", "internal", capacity=1),
                )
            )
            resources.extend(
                Resource(f"reg{register}", "internal", capacity=1)
                for register in range(4)
            )

            for mux_name in ("a", "b"):
                for source in _DATA_SOURCES:
                    add(
                        Template(
                            f"mux_{mux_name}.{source}",
                            "route",
                            "ROUTE",
                            ((f"src_{source}", 0),),
                            ((f"mux_{mux_name}", 0),),
                            (
                                Allocation(
                                    f"mux_{mux_name}_select", at=0
                                ),
                            ),
                            hop_weight=1,
                            attrs={"native_mux": mux_name.upper(), "source": source},
                        ),
                        _Action("field", f"mux_{mux_name}", source),
                    )
            for source in _FLAG_SOURCES:
                add(
                    Template(
                        f"mux_flag.{source}",
                        "route",
                        "ROUTE_FLAG",
                        ((f"flag_{source}", 0),),
                        (("flag_mux", 0),),
                        (Allocation("flag_select", at=0),),
                        hop_weight=1,
                        attrs={"native_mux": "FLAG", "source": source},
                    ),
                    _Action("field", "flag", source),
                )

            operation_allocations = (
                Allocation("issue", at=0),
            )
            data_outputs = (
                ("data_out", 1),
                ("flag_out", 1),
            )
            result_coupling = (("data_out", "flag_out"),)
            alu_inputs = (
                ("alu_a", 0),
                ("alu_b", 0),
            )
            for generic, native in _BINARY_OPERATIONS.items():
                attrs = {
                    "native_operation": native,
                    "pc_epoch_latency": 1,
                    "minimum_clock_cycles": 3
                    if native in ("SMUL", "FXPMUL")
                    else 1,
                    "stall_scope": "column_group"
                    if native in ("SMUL", "FXPMUL")
                    else "none",
                }
                add(
                    Template(
                        f"exec.{generic}",
                        "exec",
                        generic,
                        alu_inputs,
                        data_outputs,
                        operation_allocations,
                        ((alu_inputs[0][0], alu_inputs[1][0]),)
                        if generic in _COMMUTATIVE
                        else (),
                        attrs=attrs,
                        coupled_outputs=result_coupling,
                    ),
                    _Action("operation", operation=native),
                )
                for side, pin in (
                    ("LHS", alu_inputs[0][0]),
                    ("RHS", alu_inputs[1][0]),
                ):
                    add(
                        Template(
                            f"exec.{generic}_IMM_{side}",
                            "exec",
                            generic,
                            alu_inputs,
                            data_outputs,
                            operation_allocations,
                            immediates=((pin, "immediate"),),
                            attrs=dict(attrs, immediate_operand=side.lower()),
                            coupled_outputs=result_coupling,
                        ),
                        _Action("operation_immediate",
                        field="mux_a" if side == "LHS" else "mux_b",
                        value="IMM",
                        operation=native,
                        bind="immediate",),
                    )

            add(
                Template(
                    "exec.CONST",
                    "exec",
                    "CONST",
                    (),
                    data_outputs,
                    operation_allocations,
                    binds=(Bind("immediate", "node_literal"),),
                    attrs={"native_operation": "SADD", "immediate_operand": "lhs"},
                    coupled_outputs=result_coupling,
                ),
                _Action(
                    "constant",
                    field="mux_a",
                    value="IMM",
                    operation="SADD",
                    bind="immediate",
                ),
            )
            add(
                Template(
                    "exec.SELECT",
                    "exec",
                    "SELECT",
                    (
                        ("alu_flag", 0),
                        ("alu_b", 0),
                        ("alu_a", 0),
                    ),
                    data_outputs,
                    operation_allocations,
                    attrs={
                        "native_operation": "BZFA",
                        "predicate": "zero flag; false/true mux inputs are swapped",
                    },
                    coupled_outputs=result_coupling,
                ),
                _Action("operation", operation="BZFA"),
            )

            memory_allocations = operation_allocations
            memory_attrs = {
                "arbitration": "fixed row priority, ascending row index",
                "scope": "one request port per column",
                "pc_behavior": "entire kernel column group stalls until requests finish",
                "external_wait_states": True,
            }
            memory_templates = (
                ("INPUT", "LWD", (), data_outputs, "direct_read", "input"),
                (
                    "OUTPUT",
                    "SWD",
                    (("alu_a", 0),),
                    (),
                    "direct_write",
                    "output",
                ),
                (
                    "LOAD",
                    "LWI",
                    (("alu_b", 0),),
                    data_outputs,
                    "indirect_read",
                    None,
                ),
                (
                    "STORE",
                    "SWI",
                    (
                        ("alu_b", 0),
                        ("alu_a", 0),
                    ),
                    (),
                    "indirect_write",
                    None,
                ),
            )
            for template_id, operation, inputs, outputs, memory, direction in memory_templates:
                add(
                    Template(
                        f"exec.{template_id}",
                        "exec",
                        template_id,
                        inputs,
                        outputs,
                        memory_allocations,
                        attrs=dict(
                            memory_attrs, native_operation=operation, access=memory
                        ),
                        coupled_outputs=result_coupling if outputs else (),
                    ),
                    _Action(
                        "operation",
                        operation=operation,
                        memory=memory,
                        io_direction=direction,
                    ),
                )

            for branch in _BRANCH_OPERATIONS:
                add(
                    Template(
                        f"exec.{branch}",
                        "exec",
                        branch,
                        alu_inputs,
                        (),
                        operation_allocations,
                        binds=(Bind("target", "node_parameter", "target"),),
                        attrs={
                            "native_operation": branch,
                            "target": "absolute native PC from node parameter target",
                            "scope": "all columns in the kernel group",
                        },
                    ),
                    _Action(
                        "operation_immediate",
                        operation=branch,
                        control=branch.lower(),
                        bind="target",
                    ),
                )
            add(
                Template(
                    "exec.JUMP_IMM",
                    "exec",
                    "JUMP",
                    (),
                    (),
                    operation_allocations,
                    binds=(Bind("target", "node_parameter", "target"),),
                    attrs={
                        "native_operation": "JUMP",
                        "target": "absolute native PC from node parameter target",
                    },
                ),
                _Action(
                    "operation_immediate",
                    field="mux_a",
                    value="IMM",
                    operation="JUMP",
                    control="jump",
                    bind="target",
                ),
            )
            add(
                Template(
                    "exec.JUMP_REG",
                    "exec",
                    "JUMP",
                    alu_inputs,
                    (),
                    operation_allocations,
                    attrs={
                        "native_operation": "JUMP",
                        "target": "(A+B) modulo native PC width",
                    },
                ),
                _Action("operation", operation="JUMP", control="jump_indirect"),
            )
            add(
                Template(
                    "exec.EXIT",
                    "exec",
                    "EXIT",
                    (),
                    (),
                    operation_allocations,
                    attrs={"native_operation": "EXIT", "scope": "kernel column group"},
                ),
                _Action("operation", operation="EXIT", control="exit"),
            )

            for source in _DATA_SOURCES[1:10]:
                add(
                    Template(
                        f"route.{source}",
                        "route",
                        "ROUTE",
                        ((f"src_{source}", 0),),
                        (("data_out", 1),),
                        operation_allocations,
                        hop_weight=1,
                        attrs={"native_operation": "SADD", "source": source},
                    ),
                    _Action(
                        "operation",
                        field="mux_a",
                        value=source,
                        operation="SADD",
                    ),
                )
            for source in _FLAG_SOURCES:
                add(
                    Template(
                        f"route_flag.{source}",
                        "route",
                        "ROUTE_FLAG",
                        ((f"flag_{source}", 0),),
                        (("flag_out", 1),),
                        operation_allocations,
                        hop_weight=1,
                        attrs={
                            "native_operation": "SADD",
                            "source": source,
                            "coupled_data_source": f"src_{source}",
                        },
                    ),
                    _Action(
                        "operation",
                        field="mux_a",
                        value=source,
                        operation="SADD",
                    ),
                )
            for register in range(4):
                for delay in range(self.context_count):
                    add(
                        Template(
                            f"reg{register}.hold{delay}",
                            "route",
                            "ROUTE",
                            ((f"reg{register}_in", 0),),
                            ((f"reg{register}_out", delay),),
                            (
                                Allocation(
                                    f"reg{register}",
                                    span=(0, delay),
                                ),
                                Allocation("register_write_port", at=0),
                            ),
                            hop_weight=1,
                            attrs={
                                "native_register": f"R{register}",
                                "write_pc": "decision time minus one",
                            },
                        ),
                        _Action("register", value=register),
                    )

        return (
            ComponentSpec(
                "OpenEdgePE",
                tuple(resources),
                tuple(templates),
                attrs={
                    "mapping_time_unit": "completed_pc_epoch",
                    "result_register_latency": 1,
                    "multiplier_clock_cycles": 3,
                    "memory_arbitration": {
                        "policy": "fixed_row_priority",
                        "order": "ascending",
                        "minimum_cycles_per_kind": "2 + request_count",
                        "load_store_latency": "summed",
                        "external_wait_states": "unbounded",
                    },
                    "column_group_stall": True,
                    "unsupported_operations": "absent templates fail placement",
                },
            ),
            actions,
        )

    def _compose(self):
        type_id = "openedge_pe"
        instances = [
            {
                "id": f"pe.{column}.{row}",
                "type": type_id,
                "attrs": {
                    "column": column,
                    "row": row,
                },
                "location": [row, column],
            }
            for column in self.kernel_columns
            for row in range(self.parameters.num_rows)
        ]
        nets = []
        active = set(self.kernel_columns)

        def net(width, pins):
            nets.append({"w": width, "pins": list(dict.fromkeys(pins))})

        for column in self.kernel_columns:
            for row in range(self.parameters.num_rows):
                instance = f"pe.{column}.{row}"
                net(32, [f"{instance}.mux_a", f"{instance}.alu_a"])
                net(32, [f"{instance}.mux_b", f"{instance}.alu_b"])
                net(2, [f"{instance}.flag_mux", f"{instance}.alu_flag"])
                data_pins = [
                    f"{instance}.data_out",
                    f"{instance}.src_SELF",
                ]
                flag_pins = [
                    f"{instance}.flag_out",
                    f"{instance}.flag_SELF",
                ]
                above = (row - 1) % self.parameters.num_rows
                below = (row + 1) % self.parameters.num_rows
                data_pins.extend(
                    (
                        f"pe.{column}.{above}.src_RCB",
                        f"pe.{column}.{below}.src_RCT",
                    )
                )
                flag_pins.extend(
                    (
                        f"pe.{column}.{above}.flag_RCB",
                        f"pe.{column}.{below}.flag_RCT",
                    )
                )
                left = (column - 1) % self.parameters.num_columns
                right = (column + 1) % self.parameters.num_columns
                if left in active:
                    data_pins.append(f"pe.{left}.{row}.src_RCR")
                    flag_pins.append(f"pe.{left}.{row}.flag_RCR")
                if right in active:
                    data_pins.append(f"pe.{right}.{row}.src_RCL")
                    flag_pins.append(f"pe.{right}.{row}.flag_RCL")
                data_pins.extend(
                    f"{instance}.reg{register}_in" for register in range(4)
                )
                net(32, data_pins)
                net(2, flag_pins)
                for register in range(4):
                    net(
                        32,
                        [
                            f"{instance}.reg{register}_out",
                            f"{instance}.src_R{register}",
                        ],
                    )

        return {
            "schema": FABRIC_SCHEMA,
            "meta": {
                "generator": "OpenEdgeCGRA.OpenEdgeDesign/1",
                "name": "openedgecgra",
                "context_count": self.context_count,
                "data_width": 32,
            },
            "types": {type_id: self._pe_spec.to_wire()},
            "instances": instances,
            "nets": sorted(nets, key=lambda item: tuple(item["pins"])),
            "attrs": {
                "context_count": self.context_count,
                "data_width": 32,
                "num_rows": self.parameters.num_rows,
                "num_columns": self.parameters.num_columns,
                "max_columns": self.parameters.max_columns,
                "context_memory_depth": self.parameters.context_memory_depth,
                "kernel_memory_depth": self.parameters.kernel_memory_depth,
                "kernel_id": self.kernel_id,
                "kernel_column_mask": sum(1 << column for column in self.kernel_columns),
                "kernel_start_address": self.kernel_start_address,
                "pointer_increment": self.pointer_increment,
                "mapping_time_unit": "completed_pc_epoch",
                "native_rtl_package": "hw/rtl/cgra_pkg.sv.tpl",
                "native_rtl_decoder": "hw/rtl/datapath.sv",
            },
            "transport": {
                "io_ports": {
                    f"pe.{column}.{row}": ["column_pointer_pair", index]
                    for index, column in enumerate(self.kernel_columns)
                    for row in range(self.parameters.num_rows)
                }
            },
            "grid": {
                "rows": self.parameters.num_rows,
                "cols": self.parameters.num_columns,
                "topology": "Torus",
            },
        }

    def fabric_document(self):
        return json.loads(json.dumps(self._document))

    def write_fabric(self, path: Union[str, Path]):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(self._document, stream, indent=2, sort_keys=True)
            stream.write("\n")
        return path

    @staticmethod
    def _mapping_package(mapping):
        if isinstance(mapping, MappingPackage):
            return mapping
        if isinstance(mapping, (str, Path)):
            return MappingPackage.read(mapping)
        if isinstance(mapping, Mapping):
            return MappingPackage.from_dict(dict(mapping))
        raise TypeError("mapping must be MappingPackage, dict, or JSON path")

    @staticmethod
    def _claim(claims, key, value, source):
        previous = claims.get(key)
        if previous is not None and previous != value:
            raise FabricError(f"{source}: conflicting writes to native field {key}")
        claims[key] = value

    def lower_mapping(self, mapping):
        mapping = self._mapping_package(mapping)
        if mapping.fabric != self.fingerprint:
            raise FabricError(
                f"mapping fabric {mapping.fabric} does not match OpenEdgeDesign "
                f"{self.fingerprint}"
            )
        if mapping.contexts != self.context_count:
            raise FabricError(
                f"mapping declares {mapping.contexts} contexts; design has "
                f"{self.context_count}"
            )

        active_instances = {
            f"pe.{column}.{row}": (column, row)
            for column in self.kernel_columns
            for row in range(self.parameters.num_rows)
        }
        claims = {}
        operation_claims = {}
        memories = []
        multiplications = []
        control_flow = []
        exit_pcs = set()
        io_operations = set()
        max_pc = -1

        for decision in mapping.decisions:
            location = active_instances.get(decision.instance)
            if location is None:
                raise FabricError(
                    f"mapping decision names unknown instance {decision.instance}"
                )
            column, row = location
            template = self._templates.get(decision.template)
            action = self._actions.get(decision.template)
            if template is None or action is None:
                raise FabricError(
                    f"instance {decision.instance} has no template {decision.template}"
                )
            expected_binds = {bind.name for bind in template.binds} | {
                bind for _, bind in template.immediates
            }
            if set(decision.binds) != expected_binds:
                raise FabricError(
                    f"{decision.instance}.{decision.template} requires binds "
                    f"{sorted(expected_binds)}, got {sorted(decision.binds)}"
                )
            pc = decision.time - 1 if action.kind == "register" else decision.time
            if not 0 <= pc < self.context_count:
                raise FabricError(
                    f"{decision.instance}.{decision.template} cannot encode PC {pc}"
                )
            max_pc = max(max_pc, pc)
            row_key = (column, row, pc)
            word_claims = claims.setdefault(row_key, {})
            source = (
                f"node {decision.node} via {decision.instance}.{decision.template} "
                f"at PC {pc}"
            )

            if action.kind == "field":
                self._claim(word_claims, action.field, action.value, source)
                continue
            if action.kind == "register":
                self._claim(word_claims, "register", action.value, source)
                continue

            previous_operation = operation_claims.get(row_key)
            if previous_operation is not None:
                raise FabricError(
                    f"{source}: multiple operations for row {row} at PC {pc} "
                    f"({previous_operation} and {decision.template})"
                )
            operation_claims[row_key] = decision.template
            self._claim(word_claims, "operation", action.operation, source)
            if action.field is not None:
                self._claim(word_claims, action.field, action.value, source)
            if action.bind is not None:
                semantic = decision.binds[action.bind]
                try:
                    Instruction(operation=action.operation, immediate=semantic)
                except FabricError as error:
                    raise FabricError(f"{source}: {error}") from error
                self._claim(word_claims, "immediate", semantic, source)
            if action.kind == "constant":
                self._claim(word_claims, "mux_b", "ZERO", source)
            if action.memory is not None:
                kind = "read" if action.memory.endswith("read") else "write"
                memories.append((pc, column, row, kind))
                if action.memory.startswith("direct"):
                    self._claim(
                        word_claims, "immediate", self.pointer_increment, source
                    )
            if action.operation in ("SMUL", "FXPMUL"):
                multiplications.append((pc, column, row))
            if action.io_direction is not None:
                key = (
                    decision.node,
                    decision.instance,
                    decision.time,
                    action.io_direction,
                )
                if key in io_operations:
                    raise FabricError(f"{source}: duplicate native I/O decision")
                io_operations.add(key)
            if action.control is not None:
                if action.control == "exit":
                    exit_pcs.add(pc)
                elif action.control == "jump_indirect":
                    control_flow.append((pc, -1, action.control))
                else:
                    target = decision.binds[action.bind]
                    if not 0 <= target < self.context_count:
                        raise FabricError(
                            f"{source}: branch target {target} is outside IMEM"
                        )
                    control_flow.append((pc, target, action.control))

        if max_pc < 0:
            raise FabricError("mapping contains no native decisions")
        program_length = max_pc + 1
        for pc, target, _ in control_flow:
            if target >= program_length:
                raise FabricError(
                    f"control decision at PC {pc} targets unpopulated PC {target}"
                )
        branches_by_pc = {}
        for edge in control_flow:
            branches_by_pc.setdefault(edge[0], []).append(edge)
        for pc, edges in branches_by_pc.items():
            if len(edges) > 1:
                raise FabricError(
                    f"PC {pc} has multiple branch requests; RTL accepts exactly one"
                )

        recurrent = any(
            target <= pc for pc, target, _ in control_flow if target >= 0
        )
        indirect = any(target < 0 for _, target, _ in control_flow)
        if not exit_pcs and not recurrent and not indirect:
            raise FabricError(
                "native program needs an explicit EXIT or recurrent branch; "
                "OpenEdgeDesign never appends hidden control flow"
            )
        if control_flow and exit_pcs:
            termination = "control_flow"
        elif control_flow:
            termination = "branch"
        else:
            termination = "exit"

        available_io = set(io_operations)
        for entry in mapping.io:
            if entry.instance not in active_instances:
                raise FabricError(
                    f"I/O node {entry.node} names unknown PE {entry.instance}"
                )
            key = (entry.node, entry.instance, entry.time, entry.direction)
            if key not in available_io:
                raise FabricError(
                    f"I/O node {entry.node} has no matching native "
                    f"{entry.direction} decision on {entry.instance}"
                )
            available_io.remove(key)
        if available_io:
            raise FabricError(
                "native direct I/O decisions lack exact mapping.io entries: "
                f"{sorted(available_io)}"
            )


        nop = encode_instruction(Instruction.from_fixture(NOP_INSTRUCTION))
        imem = [
            [nop] * self.parameters.context_memory_depth
            for _ in range(self.parameters.num_rows)
        ]
        for ordinal, column in enumerate(self.kernel_columns):
            base = self.kernel_start_address + ordinal * program_length
            if base + program_length > self.parameters.context_memory_depth:
                raise FabricError("kernel blocks exceed context memory depth")
            for row in range(self.parameters.num_rows):
                for pc in range(program_length):
                    word = _Word()
                    for field, value in claims.get((column, row, pc), {}).items():
                        word = replace(word, **{field: value})
                    imem[row][base + pc] = encode_instruction(word.instruction())

        kernel_word = encode_kernel_word(
            self.parameters,
            columns=self.kernel_columns,
            start_address=self.kernel_start_address,
            instruction_count=program_length,
        )
        kmem = [0] * self.parameters.kernel_memory_depth
        kmem[self.kernel_id] = kernel_word

        timing = []
        for pc in range(program_length):
            pc_memories = tuple(
                sorted(
                    (column, row, kind)
                    for memory_pc, column, row, kind in memories
                    if memory_pc == pc
                )
            )
            pc_mults = tuple(
                sorted(
                    (column, row)
                    for mult_pc, column, row in multiplications
                    if mult_pc == pc
                )
            )
            column_cycles = []
            for column in self.kernel_columns:
                kinds = [kind for col, _, kind in pc_memories if col == column]
                memory_cycles = sum(
                    2 + kinds.count(kind)
                    for kind in ("read", "write")
                    if kind in kinds
                )
                multiplication_cycles = (
                    3 if any(col == column for col, _ in pc_mults) else 1
                )
                column_cycles.append(
                    max(1, memory_cycles, multiplication_cycles)
                )
            timing.append(
                InstructionTiming(
                    pc,
                    max(column_cycles),
                    pc_mults,
                    pc_memories,
                    bool(pc_memories),
                )
            )

        column_mask = sum(1 << column for column in self.kernel_columns)
        kernel = KernelMetadata(
            self.kernel_id,
            self.kernel_columns,
            column_mask,
            self.kernel_start_address,
            program_length,
            kernel_word,
        )
        return NativeProgram(
            self.fingerprint,
            self.parameters.template_values(),
            mapping.ii,
            tuple(tuple(row) for row in imem),
            tuple(kmem),
            kernel,
            tuple(
                NativeDecision(
                    decision.node,
                    decision.instance,
                    decision.template,
                    decision.time,
                    tuple(sorted(decision.binds.items())),
                )
                for decision in mapping.decisions
            ),
            tuple(timing),
            tuple(sorted(control_flow)),
            termination,
            mapping.io,
            dict(mapping.provenance),
        )
