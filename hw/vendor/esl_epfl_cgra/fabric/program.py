"""Exact OpenEdgeCGRA IMEM/KMEM image and deployment metadata."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Mapping, Tuple


@dataclass(frozen=True)
class KernelMetadata:
    kernel_id: int
    columns: Tuple[int, ...]
    column_mask: int
    start_address: int
    instruction_count: int
    word: int
    requires_base_columns_free: bool = True


@dataclass(frozen=True)
class InstructionTiming:
    pc: int
    minimum_cycles: int
    multiplication_rows: Tuple[Tuple[int, int], ...] = ()
    memory_requests: Tuple[Tuple[int, int, str], ...] = ()
    external_wait_states: bool = False

    @property
    def memory_rows(self):
        return tuple(row for _, row, _ in self.memory_requests)


@dataclass(frozen=True)
class NativeDecision:
    node: str
    instance: str
    template: str
    time: int
    binds: Tuple[Tuple[str, int], ...] = ()


@dataclass(frozen=True)
class NativeProgram:
    fabric: str
    parameters: Mapping[str, int]
    ii: int
    imem_words: Tuple[Tuple[int, ...], ...]
    kmem_words: Tuple[int, ...]
    kernel: KernelMetadata
    decisions: Tuple[NativeDecision, ...]
    timing: Tuple[InstructionTiming, ...]
    control_flow: Tuple[Tuple[int, int, str], ...]
    termination: str
    io: Tuple[object, ...]
    provenance: Mapping[str, str]

    def manifest(self):
        return {
            "schema": "openedge-native-program/1",
            "fabric": self.fabric,
            "parameters": dict(self.parameters),
            "ii": self.ii,
            "kernel": asdict(self.kernel),
            "decisions": [
                {
                    "node": entry.node,
                    "instance": entry.instance,
                    "template": entry.template,
                    "time": entry.time,
                    "binds": {name: str(value) for name, value in entry.binds},
                }
                for entry in self.decisions
            ],
            "timing": [asdict(entry) for entry in self.timing],
            "control_flow": [
                {"pc": pc, "target": target, "kind": kind}
                for pc, target, kind in self.control_flow
            ],
            "termination": self.termination,
            "io": [
                {
                    "node": entry.node,
                    "instance": entry.instance,
                    "time": entry.time,
                    "direction": entry.direction,
                }
                for entry in self.io
            ],
            "provenance": dict(self.provenance),
            "layout": {
                "imem": "row banks concatenated; one kernel block per base column in ascending order",
                "kmem": "one word per kernel id",
                "word_format": "Python hex integer, one word per line",
            },
        }

    @staticmethod
    def _write_words(path, words):
        with path.open("w", encoding="ascii", newline="\n") as stream:
            for word in words:
                stream.write(hex(word))
                stream.write("\n")

    def write_bitstreams(self, output_directory):
        """Write files consumed by HEEPsilon's existing context-memory loader."""
        output = Path(output_directory)
        output.mkdir(parents=True, exist_ok=True)
        imem_path = output / "cgra_imem.bit"
        kmem_path = output / "cgra_kmem.bit"
        manifest_path = output / "openedge_manifest.json"
        self._write_words(
            imem_path,
            (word for row in self.imem_words for word in row),
        )
        self._write_words(kmem_path, self.kmem_words)
        with manifest_path.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(self.manifest(), stream, indent=2, sort_keys=True)
            stream.write("\n")
        return imem_path, kmem_path, manifest_path
