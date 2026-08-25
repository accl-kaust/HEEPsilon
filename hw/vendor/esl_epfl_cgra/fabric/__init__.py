"""OpenEdgeCGRA-owned Grail fabric and native lowering boundary."""

from .abi import (
    Instruction,
    OpenEdgeParameters,
    assert_rtl_conformance,
    encode_instruction,
    encode_kernel_word,
)
from .design import OpenEdgeDesign
from .mapping import MappingDecision, MappingIO, MappingPackage
from .model import FabricError
from .program import InstructionTiming, KernelMetadata, NativeDecision, NativeProgram

__all__ = (
    "FabricError",
    "Instruction",
    "InstructionTiming",
    "KernelMetadata",
    "MappingDecision",
    "MappingIO",
    "MappingPackage",
    "NativeDecision",
    "NativeProgram",
    "OpenEdgeDesign",
    "OpenEdgeParameters",
    "assert_rtl_conformance",
    "encode_instruction",
    "encode_kernel_word",
)
