"""Strict reader for Grail's generic ``cgra-mapping/1`` package."""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Tuple, Union

from .model import FabricError

MAPPING_SCHEMA = "cgra-mapping/1"
_FINGERPRINT = re.compile(r"^sha256:[0-9a-f]{64}$")
_DECIMAL = re.compile(r"^-?(0|[1-9][0-9]*)$")


def _integer(value, where, minimum=0):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise FabricError(f"{where} must be an integer >= {minimum}")
    return value


def _string(value, where):
    if not isinstance(value, str) or not value:
        raise FabricError(f"{where} must be a nonempty string")
    return value


def _bind(value, where):
    if (
        not isinstance(value, str)
        or value == "-0"
        or _DECIMAL.fullmatch(value) is None
    ):
        raise FabricError(f"{where} must be a canonical decimal string")
    return int(value, 10)


@dataclass(frozen=True)
class MappingDecision:
    node: str
    instance: str
    template: str
    time: int
    binds: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class MappingIO:
    node: str
    instance: str
    time: int
    direction: str


@dataclass(frozen=True)
class MappingPackage:
    fabric: str
    ii: int
    contexts: int
    decisions: Tuple[MappingDecision, ...]
    io: Tuple[MappingIO, ...]
    provenance: Mapping[str, Any]

    @classmethod
    def from_dict(cls, document):
        if not isinstance(document, dict):
            raise FabricError("mapping package must be an object")
        expected = {
            "schema", "fabric", "ii", "contexts", "decisions", "io", "provenance"
        }
        if set(document) != expected:
            raise FabricError(
                f"mapping package keys must be exactly {sorted(expected)}, "
                f"got {sorted(document)}"
            )
        if document["schema"] != MAPPING_SCHEMA:
            raise FabricError(f"unsupported mapping schema {document['schema']!r}")
        fabric = _string(document["fabric"], "fabric")
        if _FINGERPRINT.fullmatch(fabric) is None:
            raise FabricError("fabric must be a lowercase sha256 fingerprint")
        ii = _integer(document["ii"], "ii", 1)
        contexts = _integer(document["contexts"], "contexts", 1)
        if ii > contexts:
            raise FabricError(f"ii {ii} exceeds declared context capacity {contexts}")

        raw_decisions = document["decisions"]
        if not isinstance(raw_decisions, list):
            raise FabricError("decisions must be an array")
        decisions = []
        seen = set()
        for index, raw in enumerate(raw_decisions):
            where = f"decisions[{index}]"
            if not isinstance(raw, dict):
                raise FabricError(f"{where} must be an object")
            base_keys = {"node", "instance", "template", "time"}
            if set(raw) not in (base_keys, base_keys | {"binds"}):
                raise FabricError(f"{where} has unsupported or missing fields")
            raw_binds = raw.get("binds", {})
            if not isinstance(raw_binds, dict):
                raise FabricError(f"{where}.binds must be an object")
            binds = {
                _string(name, f"{where}.binds key"): _bind(
                    value, f"{where}.binds.{name}"
                )
                for name, value in raw_binds.items()
            }
            decision = MappingDecision(
                _string(raw["node"], f"{where}.node"),
                _string(raw["instance"], f"{where}.instance"),
                _string(raw["template"], f"{where}.template"),
                _integer(raw["time"], f"{where}.time"),
                binds,
            )
            identity = (
                decision.instance,
                decision.template,
                decision.time,
            )
            if identity in seen:
                raise FabricError(f"{where} duplicates a committed decision")
            seen.add(identity)
            decisions.append(decision)

        raw_io = document["io"]
        if not isinstance(raw_io, list):
            raise FabricError("io must be an array")
        io = []
        seen_io = set()
        for index, raw in enumerate(raw_io):
            where = f"io[{index}]"
            if (
                not isinstance(raw, dict)
                or set(raw) != {"node", "instance", "time", "direction"}
                or raw.get("direction") not in ("input", "output")
            ):
                raise FabricError(f"{where} must be an input/output object")
            entry = MappingIO(
                _string(raw["node"], f"{where}.node"),
                _string(raw["instance"], f"{where}.instance"),
                _integer(raw["time"], f"{where}.time"),
                raw["direction"],
            )
            if entry in seen_io:
                raise FabricError(f"{where} duplicates an I/O placement")
            seen_io.add(entry)
            io.append(entry)

        provenance = document["provenance"]
        if not isinstance(provenance, dict) or set(provenance) != {"generator", "dfg"}:
            raise FabricError("provenance must contain exactly generator and dfg")
        _string(provenance["generator"], "provenance.generator")
        _string(provenance["dfg"], "provenance.dfg")
        if provenance["generator"] != "Grail.emit_mapping/1":
            raise FabricError("provenance.generator must be Grail.emit_mapping/1")
        return cls(fabric, ii, contexts, tuple(decisions), tuple(io), provenance)

    @classmethod
    def read(cls, source: Union[str, Path]):
        try:
            with Path(source).open(encoding="utf-8") as stream:
                document = json.load(stream)
        except (OSError, json.JSONDecodeError) as error:
            raise FabricError(f"cannot read mapping package {source}: {error}") from error
        return cls.from_dict(document)
