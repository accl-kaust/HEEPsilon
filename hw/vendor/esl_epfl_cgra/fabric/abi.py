"""Authoritative OpenEdgeCGRA instruction and kernel-memory ABI."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, Sequence

from .model import FabricError

DATA_WIDTH = 32
INSTRUCTION_WIDTH = 32
IMMEDIATE_WIDTH = 13
REGISTER_COUNT = 4

MUX_SOURCES = {
    "ZERO": 0,
    "SELF": 1,
    "RCL": 2,
    "RCR": 3,
    "RCT": 4,
    "RCB": 5,
    "R0": 6,
    "R1": 7,
    "R2": 8,
    "R3": 9,
    "IMM": 10,
}
FLAG_SOURCES = {"SELF": 0, "RCL": 1, "RCR": 2, "RCT": 3, "RCB": 4}
ALU_OPERATIONS = {
    "NOP": 0,
    "SADD": 1,
    "SSUB": 2,
    "SMUL": 3,
    "FXPMUL": 4,
    "SLL": 5,
    "SRL": 6,
    "SRA": 7,
    "LAND": 8,
    "LOR": 9,
    "LXOR": 10,
    "LNAND": 11,
    "LNOR": 12,
    "LNXOR": 13,
    "BSFA": 14,
    "BZFA": 15,
    "BEQ": 16,
    "BNE": 17,
    "BLT": 18,
    "BGE": 19,
    "JUMP": 20,
    "LWD": 21,
    "SWD": 22,
    "LWI": 23,
    "SWI": 24,
    "EXIT": 25,
}
CONTROL_TARGET_OPERATIONS = frozenset(("BEQ", "BNE", "BLT", "BGE", "JUMP"))
NOP_INSTRUCTION = ("ZERO", "ZERO", "NOP", "-", "SELF", "0")


def clog2(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise FabricError("clog2 input must be a positive integer")
    return (value - 1).bit_length()


@dataclass(frozen=True)
class OpenEdgeParameters:
    """The values substituted into ``cgra_pkg.sv.tpl`` by HEEPsilon."""

    num_rows: int = 4
    num_columns: int = 4
    max_columns: int = 4
    instructions_per_pe: int = 32
    context_memory_depth: int = 128
    kernel_memory_depth: int = 16

    def __post_init__(self):
        for name, value in (
            ("num_rows", self.num_rows),
            ("num_columns", self.num_columns),
            ("max_columns", self.max_columns),
            ("instructions_per_pe", self.instructions_per_pe),
            ("context_memory_depth", self.context_memory_depth),
            ("kernel_memory_depth", self.kernel_memory_depth),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise FabricError(f"{name} must be a positive integer")
        if self.max_columns > self.num_columns:
            raise FabricError("max_columns exceeds num_columns")
        for name, value in (
            ("instructions_per_pe", self.instructions_per_pe),
            ("context_memory_depth", self.context_memory_depth),
            ("kernel_memory_depth", self.kernel_memory_depth),
        ):
            if value < 2:
                raise FabricError(f"{name} must be at least two for the generated RTL")
        if self.kmem_width > DATA_WIDTH:
            raise FabricError(
                f"kernel word needs {self.kmem_width} bits, exceeding the 32-bit bus"
            )

    @property
    def instruction_address_width(self):
        return clog2(self.instructions_per_pe)

    @property
    def context_memory_address_width(self):
        return clog2(self.context_memory_depth)

    @property
    def kernel_address_width(self):
        return clog2(self.kernel_memory_depth)

    @property
    def kmem_width(self):
        return (
            self.num_columns
            + self.context_memory_address_width
            + self.instruction_address_width
        )

    def template_values(self):
        """Names consumed by the existing HEEPsilon Mako generator."""
        return {
            "cgra_num_rows": self.num_rows,
            "cgra_num_columns": self.num_columns,
            "cgra_max_columns": self.max_columns,
            "cgra_rcs_num_instr": self.instructions_per_pe,
            "cgra_cmem_bk_depth": self.context_memory_depth,
            "cgra_kmem_depth": self.kernel_memory_depth,
        }


@dataclass(frozen=True)
class Instruction:
    mux_a: str = "ZERO"
    mux_b: str = "ZERO"
    operation: str = "NOP"
    register: Optional[int] = None
    flag: str = "SELF"
    immediate: int = 0

    def __post_init__(self):
        if self.mux_a not in MUX_SOURCES:
            raise FabricError(f"unknown mux A source {self.mux_a!r}")
        if self.mux_b not in MUX_SOURCES:
            raise FabricError(f"unknown mux B source {self.mux_b!r}")
        if self.operation not in ALU_OPERATIONS:
            raise FabricError(f"unknown ALU operation {self.operation!r}")
        if self.flag not in FLAG_SOURCES:
            raise FabricError(f"unknown flag source {self.flag!r}")
        if self.register is not None and (
            isinstance(self.register, bool)
            or not isinstance(self.register, int)
            or not 0 <= self.register < REGISTER_COUNT
        ):
            raise FabricError("register destination must be R0-R3 or absent")
        if isinstance(self.immediate, bool) or not isinstance(self.immediate, int):
            raise FabricError("immediate must be an integer")
        if self.operation in CONTROL_TARGET_OPERATIONS:
            if not 0 <= self.immediate < (1 << IMMEDIATE_WIDTH):
                raise FabricError(
                    f"control target {self.immediate} does not fit unsigned 13 bits"
                )
        else:
            low = -(1 << (IMMEDIATE_WIDTH - 1))
            high = (1 << (IMMEDIATE_WIDTH - 1)) - 1
            if not low <= self.immediate <= high:
                raise FabricError(
                    f"immediate {self.immediate} does not fit signed 13 bits"
                )

    @classmethod
    def from_fixture(cls, fields: Sequence[str]):
        if len(fields) != 6:
            raise FabricError("fixture instruction must have six fields")
        mux_a, mux_b, operation, destination, flag, immediate = fields
        register = None
        if destination != "-":
            if destination not in ("R0", "R1", "R2", "R3"):
                raise FabricError(f"invalid fixture destination {destination!r}")
            register = int(destination[1])
        return cls(
            "ZERO" if mux_a == "-" else mux_a,
            "ZERO" if mux_b == "-" else mux_b,
            "NOP" if operation == "-" else operation,
            register,
            "SELF" if flag == "-" else flag,
            0 if immediate == "-" else int(immediate, 10),
        )

    def to_fixture(self):
        return (
            self.mux_a,
            self.mux_b,
            self.operation,
            "-" if self.register is None else f"R{self.register}",
            self.flag,
            str(self.immediate),
        )


def encode_instruction(instruction: Instruction):
    """Pack the exact fields decoded by ``datapath.sv`` into one 32-bit word."""
    if not isinstance(instruction, Instruction):
        raise TypeError("encode_instruction requires Instruction")
    return (
        (MUX_SOURCES[instruction.mux_a] << 28)
        | (MUX_SOURCES[instruction.mux_b] << 24)
        | (ALU_OPERATIONS[instruction.operation] << 19)
        | ((0 if instruction.register is None else instruction.register) << 17)
        | (int(instruction.register is not None) << 16)
        | (FLAG_SOURCES[instruction.flag] << 13)
        | (instruction.immediate & ((1 << IMMEDIATE_WIDTH) - 1))
    )


def encode_kernel_word(
    parameters: OpenEdgeParameters,
    *,
    columns: Iterable[int],
    start_address: int,
    instruction_count: int,
):
    """Pack one KMEM word exactly as ``cgra_pkg.sv`` and the controller decode it."""
    columns = tuple(columns)
    if not columns or len(columns) > parameters.max_columns or len(set(columns)) != len(columns):
        raise FabricError("kernel columns must be unique, nonempty, and within max_columns")
    if any(isinstance(column, bool) or not isinstance(column, int) or not 0 <= column < parameters.num_columns for column in columns):
        raise FabricError("kernel column index is outside the generated array")
    if (
        isinstance(start_address, bool)
        or not isinstance(start_address, int)
        or not 0 <= start_address < parameters.context_memory_depth
    ):
        raise FabricError("kernel start address is outside context memory")
    if (
        isinstance(instruction_count, bool)
        or not isinstance(instruction_count, int)
        or not 1 <= instruction_count <= parameters.instructions_per_pe
    ):
        raise FabricError("kernel instruction count exceeds per-PE capacity")
    mask = sum(1 << column for column in columns)
    count_width = parameters.instruction_address_width
    return (
        (mask << (parameters.context_memory_address_width + count_width))
        | (start_address << count_width)
        | (instruction_count - 1)
    )


def assert_rtl_conformance(package_template: Path):
    """Assert the Python ABI table still equals the target's checked-in RTL decode."""
    package_template = Path(package_template)
    try:
        package = package_template.read_text(encoding="utf-8")
        datapath = package_template.with_name("datapath.sv").read_text(encoding="utf-8")
    except OSError as error:
        raise FabricError(f"cannot read RTL ABI sources: {error}") from error

    opcodes = {
        name: int(bits, 2)
        for name, bits in re.findall(
            r"localparam\s+CGRA_ALU_([A-Z0-9]+)\s*=\s*5'b([01]{5})", package
        )
    }
    if opcodes != ALU_OPERATIONS:
        raise FabricError(f"Python ALU table differs from cgra_pkg.sv.tpl: {opcodes}")
    required_package_facts = (
        "localparam DP_WIDTH       = 32;",
        "localparam INSTR_WIDTH    = 32;",
        "localparam RC_CONST_WIDTH  = 13;",
        "localparam KMEM_WIDTH = N_COL + RC_INSTR_N_REG_LOG2 + RCS_NUM_CREG_LOG2;",
    )
    for fact in required_package_facts:
        if fact not in package:
            raise FabricError(f"missing RTL ABI fact: {fact}")
    required_decode = (
        "mux_a_sel    = conf_rdata_i[31:28]",
        "mux_b_sel    = conf_rdata_i[27:24]",
        "alu_op       = conf_rdata_i[23:19]",
        "reg_sel      = conf_rdata_i[18:17]",
        "reg_we       = conf_rdata_i[16]",
        "mux_flag_sel = conf_rdata_i[15:13]",
        "imm_val      = conf_rdata_i[RC_CONST_WIDTH-1:0]",
    )
    for fact in required_decode:
        if fact not in datapath:
            raise FabricError(f"missing datapath ABI decode: {fact}")

    mux_source_pattern = (
        r"(own_res_i|left_res_i|right_res_i|top_res_i|bottom_res_i|"
        r"regs_rdata\[[0-3]\]|imm_sign_ext)"
    )
    expected_mux = {
        1: "own_res_i",
        2: "left_res_i",
        3: "right_res_i",
        4: "top_res_i",
        5: "bottom_res_i",
        6: "regs_rdata[0]",
        7: "regs_rdata[1]",
        8: "regs_rdata[2]",
        9: "regs_rdata[3]",
        10: "imm_sign_ext",
    }
    for mux in ("a", "b"):
        rtl_mux = {
            int(index): source
            for index, source in re.findall(
                rf"mux_{mux}_inputs\[\s*([0-9]+)\]\s*=\s*{mux_source_pattern}",
                datapath,
            )
        }
        if rtl_mux != expected_mux:
            raise FabricError(
                f"Python mux {mux.upper()} source indices differ from datapath.sv"
            )
    rtl_flags = {
        int(index): source
        for index, source in re.findall(
            r"mux_flag_inputs\[\s*([0-9]+)\]\s*=\s*"
            r"(own_flag_i|left_flag_i|right_flag_i|top_flag_i|bottom_flag_i)",
            datapath,
        )
    }
    expected_flags = {
        0: "own_flag_i",
        1: "left_flag_i",
        2: "right_flag_i",
        3: "top_flag_i",
        4: "bottom_flag_i",
    }
    if rtl_flags != expected_flags:
        raise FabricError("Python flag source indices differ from datapath.sv")
    return True
