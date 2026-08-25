#!/usr/bin/env python3

# Copyright EPFL contributors.
# Licensed under the Apache License, Version 2.0, see LICENSE for details.
# SPDX-License-Identifier: Apache-2.0

"""Generate OpenEdge programs and hand native images to HEEPsilon firmware."""

import argparse
import importlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

import hjson


_WORD = re.compile(r"0x[0-9a-f]+")
_ENDPOINT = re.compile(r"pe\.(\d+)\.(\d+)")


class ArtifactError(ValueError):
    """An OpenEdge native artifact cannot be handed to HEEPsilon unchanged."""


@dataclass(frozen=True)
class CgraConfiguration:
    num_rows: int
    num_columns: int
    max_columns: int
    instructions_per_pe: int
    context_memory_depth: int
    kernel_memory_depth: int


@dataclass(frozen=True)
class GeneratedArtifacts:
    fabric_path: Optional[Path] = None
    native_paths: Tuple[Path, ...] = ()
    firmware_header: Optional[Path] = None


def _positive_integer(value, name):
    try:
        result = int(value)
    except (TypeError, ValueError) as error:
        raise ArtifactError(f"{name} must be a positive integer") from error
    if isinstance(value, bool) or value != result or result < 1:
        raise ArtifactError(f"{name} must be a positive integer")
    return result


def load_cgra_configuration(path):
    path = Path(path)
    with path.open("r", encoding="utf-8") as stream:
        document = hjson.loads(stream.read(), use_decimal=True)
    try:
        cgra = document["cgra"]
    except (KeyError, TypeError) as error:
        raise ArtifactError(f"{path}: missing cgra configuration") from error

    rows = _positive_integer(cgra.get("num_rows"), "cgra.num_rows")
    columns = _positive_integer(cgra.get("num_columns"), "cgra.num_columns")
    instructions = _positive_integer(
        cgra.get("rcs_num_instr"), "cgra.rcs_num_instr"
    )
    max_columns_value = cgra.get("max_columns")
    max_columns = (
        columns
        if max_columns_value == "default"
        else _positive_integer(max_columns_value, "cgra.max_columns")
    )
    context_depth_value = cgra.get("cmem_bk_depth")
    context_depth = (
        max_columns * instructions
        if context_depth_value == "default"
        else _positive_integer(context_depth_value, "cgra.cmem_bk_depth")
    )
    kernel_depth = _positive_integer(cgra.get("kmem_depth"), "cgra.kmem_depth")
    return CgraConfiguration(
        rows,
        columns,
        max_columns,
        instructions,
        context_depth,
        kernel_depth,
    )


def _load_openedge(openedge_root):
    root = Path(openedge_root).resolve()
    package = root / "fabric/__init__.py"
    if not package.is_file():
        raise ArtifactError(f"OpenEdge bridge not found at {package}")

    loaded = sys.modules.get("fabric")
    if loaded is not None:
        loaded_path = Path(loaded.__file__).resolve()
        if root not in loaded_path.parents:
            raise ArtifactError(
                f"fabric is already imported from {loaded_path}, not {root}"
            )
        return loaded

    sys.path.insert(0, str(root))
    try:
        loaded = importlib.import_module("fabric")
    finally:
        sys.path.pop(0)
    loaded_path = Path(loaded.__file__).resolve()
    if root not in loaded_path.parents:
        raise ArtifactError(f"loaded fabric from {loaded_path}, not {root}")
    return loaded


def _read_words(path):
    path = Path(path)
    words = []
    with path.open("r", encoding="ascii") as stream:
        for line_number, line in enumerate(stream, 1):
            token = line.rstrip("\n")
            if _WORD.fullmatch(token) is None:
                raise ArtifactError(
                    f"{path}:{line_number}: expected one lowercase hexadecimal word"
                )
            value = int(token, 16)
            if value > 0xFFFFFFFF:
                raise ArtifactError(f"{path}:{line_number}: word exceeds 32 bits")
            words.append(value)
    return tuple(words)


def _manifest_integer(container, name):
    value = container.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ArtifactError(f"manifest {name} must be an integer")
    return value


def _validate_manifest(manifest, imem_words, kmem_words):
    if manifest.get("schema") != "openedge-native-program/1":
        raise ArtifactError("expected openedge-native-program/1 manifest")
    parameters = manifest.get("parameters")
    kernel = manifest.get("kernel")
    io_entries = manifest.get("io")
    if not isinstance(parameters, dict):
        raise ArtifactError("manifest parameters must be an object")
    if not isinstance(kernel, dict):
        raise ArtifactError("manifest kernel must be an object")
    if not isinstance(io_entries, list):
        raise ArtifactError("manifest io must be an array")

    rows = _manifest_integer(parameters, "cgra_num_rows")
    columns_total = _manifest_integer(parameters, "cgra_num_columns")
    max_columns = _manifest_integer(parameters, "cgra_max_columns")
    instructions_per_pe = _manifest_integer(
        parameters, "cgra_rcs_num_instr"
    )
    context_depth = _manifest_integer(parameters, "cgra_cmem_bk_depth")
    kernel_depth = _manifest_integer(parameters, "cgra_kmem_depth")
    if min(
        rows,
        columns_total,
        max_columns,
        instructions_per_pe,
        context_depth,
        kernel_depth,
    ) < 1:
        raise ArtifactError("manifest parameters must be positive")
    if max_columns > columns_total:
        raise ArtifactError("manifest maximum columns exceed physical columns")
    expected_imem = rows * context_depth
    if len(imem_words) != expected_imem:
        raise ArtifactError(
            f"expected {expected_imem} IMEM words, found {len(imem_words)}"
        )
    if len(kmem_words) != kernel_depth:
        raise ArtifactError(
            f"expected {kernel_depth} KMEM words, found {len(kmem_words)}"
        )

    kernel_id = _manifest_integer(kernel, "kernel_id")
    column_mask = _manifest_integer(kernel, "column_mask")
    kernel_word = _manifest_integer(kernel, "word")
    columns = kernel.get("columns")
    if not isinstance(columns, list) or not columns:
        raise ArtifactError("manifest kernel columns must be a nonempty array")
    if any(
        isinstance(column, bool) or not isinstance(column, int)
        for column in columns
    ):
        raise ArtifactError("manifest kernel columns must be integers")
    if columns != sorted(set(columns)):
        raise ArtifactError("manifest kernel columns must be strictly ascending")
    if columns[0] < 0 or columns[-1] >= columns_total:
        raise ArtifactError("manifest kernel column is outside the generated CGRA")
    if len(columns) > max_columns:
        raise ArtifactError("manifest kernel uses more than the maximum columns")
    if column_mask != sum(1 << column for column in columns):
        raise ArtifactError("manifest kernel column mask does not match columns")
    if not 1 <= kernel_id < len(kmem_words):
        raise ArtifactError("manifest kernel id is outside nonzero KMEM entries")
    if not 0 <= kernel_word <= 0xFFFFFFFF:
        raise ArtifactError("manifest kernel word exceeds 32 bits")
    if kmem_words[kernel_id] != kernel_word:
        raise ArtifactError("native KMEM does not contain the manifest kernel word")
    if kernel.get("requires_base_columns_free") is not True:
        raise ArtifactError("OpenEdge kernel must require its base columns to be free")

    active_columns = set(columns)
    for index, entry in enumerate(io_entries):
        if not isinstance(entry, dict):
            raise ArtifactError(f"manifest io[{index}] must be an object")
        node = entry.get("node")
        instance = entry.get("instance")
        direction = entry.get("direction")
        time = entry.get("time")
        match = _ENDPOINT.fullmatch(instance) if isinstance(instance, str) else None
        if not isinstance(node, str) or not node:
            raise ArtifactError(f"manifest io[{index}] has no stable node id")
        if match is None:
            raise ArtifactError(f"manifest io[{index}] has invalid physical endpoint")
        column, row = (int(value) for value in match.groups())
        if column not in active_columns or not 0 <= row < rows:
            raise ArtifactError(f"manifest io[{index}] endpoint is outside the kernel")
        if direction not in ("input", "output"):
            raise ArtifactError(f"manifest io[{index}] has invalid direction")
        if isinstance(time, bool) or not isinstance(time, int) or time < 0:
            raise ArtifactError(f"manifest io[{index}] has invalid mapping time")

    return kernel_id, tuple(columns), column_mask, parameters


def _format_words(words):
    lines = []
    for offset in range(0, len(words), 8):
        chunk = ", ".join(f"0x{word:x}u" for word in words[offset : offset + 8])
        lines.append(f"  {chunk},")
    return "\n".join(lines)


def write_firmware_header(imem_path, kmem_path, manifest_path, output_path):
    imem_path = Path(imem_path)
    kmem_path = Path(kmem_path)
    manifest_path = Path(manifest_path)
    if (
        imem_path.name,
        kmem_path.name,
        manifest_path.name,
    ) != ("cgra_imem.bit", "cgra_kmem.bit", "openedge_manifest.json"):
        raise ArtifactError("OpenEdge native artifact names do not match the bridge API")

    imem_words = _read_words(imem_path)
    kmem_words = _read_words(kmem_path)
    with manifest_path.open("r", encoding="utf-8") as stream:
        manifest = json.load(stream)
    kernel_id, columns, column_mask, parameters = _validate_manifest(
        manifest, imem_words, kmem_words
    )

    column_values = ", ".join(str(column) for column in columns)
    content = f"""#ifndef _CGRA_BITSTREAM_H_
#define _CGRA_BITSTREAM_H_

#include <stdint.h>

#include \"cgra.h\"

#define CGRA_PROGRAM_KERNEL_ID {kernel_id}
#define CGRA_PROGRAM_KERNEL_COLUMN_MASK 0x{column_mask:x}u
#define CGRA_PROGRAM_KERNEL_COLUMN_COUNT {len(columns)}

#if CGRA_N_ROWS != {parameters["cgra_num_rows"]}
#error Generated OpenEdge IMEM row count does not match this CGRA
#endif
#if CGRA_N_COLS != {parameters["cgra_num_columns"]}
#error Generated OpenEdge column count does not match this CGRA
#endif
#if CGRA_MAX_COLS != {parameters["cgra_max_columns"]}
#error Generated OpenEdge maximum columns do not match this CGRA
#endif
#if CGRA_RCS_NUM_CREG != {parameters["cgra_rcs_num_instr"]}
#error Generated OpenEdge instruction slots do not match this CGRA
#endif
#if CGRA_CMEM_TOT_DEPTH != {len(imem_words)}
#error Generated OpenEdge IMEM size does not match this CGRA
#endif
#if CGRA_KMEM_DEPTH != {len(kmem_words)}
#error Generated OpenEdge KMEM size does not match this CGRA
#endif

static const uint8_t cgra_program_kernel_columns[{len(columns)}] = {{{column_values}}};

uint32_t cgra_cmem_bitstream[CGRA_CMEM_TOT_DEPTH] = {{
{_format_words(imem_words)}
}};

uint32_t cgra_kmem_bitstream[CGRA_KMEM_DEPTH] = {{
{_format_words(kmem_words)}
}};

#endif // _CGRA_BITSTREAM_H_
"""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="ascii", newline="\n") as stream:
        stream.write(content)
    return output_path


def generate_openedge_program(
    *,
    config_path,
    openedge_root,
    kernel_id,
    kernel_columns,
    kernel_start_address,
    pointer_increment,
    fabric_path=None,
    mapping_path=None,
    output_directory=None,
    firmware_header=None,
):
    if (mapping_path is None) != (output_directory is None):
        raise ArtifactError("mapping and output directory must be supplied together")
    if (mapping_path is None) != (firmware_header is None):
        raise ArtifactError("mapping and firmware header must be supplied together")
    if fabric_path is None and mapping_path is None:
        raise ArtifactError("request fabric emission, mapping lowering, or both")

    configuration = load_cgra_configuration(config_path)
    openedge = _load_openedge(openedge_root)
    design = openedge.OpenEdgeDesign(
        num_rows=configuration.num_rows,
        num_columns=configuration.num_columns,
        max_columns=configuration.max_columns,
        instructions_per_pe=configuration.instructions_per_pe,
        context_memory_depth=configuration.context_memory_depth,
        kernel_memory_depth=configuration.kernel_memory_depth,
        kernel_id=kernel_id,
        kernel_columns=tuple(kernel_columns),
        kernel_start_address=kernel_start_address,
        pointer_increment=pointer_increment,
    )

    emitted_fabric = None
    if fabric_path is not None:
        emitted_fabric = design.write_fabric(fabric_path)

    native_paths = ()
    emitted_header = None
    if mapping_path is not None:
        program = design.lower_mapping(mapping_path)
        native_paths = tuple(program.write_bitstreams(output_directory))
        emitted_header = write_firmware_header(
            native_paths[0], native_paths[1], native_paths[2], firmware_header
        )

    return GeneratedArtifacts(emitted_fabric, native_paths, emitted_header)


def _columns(value):
    try:
        columns = tuple(int(item.strip(), 10) for item in value.split(","))
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "kernel columns must be comma-separated integers"
        ) from error
    if not columns:
        raise argparse.ArgumentTypeError("at least one kernel column is required")
    return columns


def _parser():
    parser = argparse.ArgumentParser(
        description="Generate Grail/OpenEdge programs for HEEPsilon"
    )
    parser.add_argument("--cfg", type=Path, required=True)
    parser.add_argument("--openedge-root", type=Path, required=True)
    parser.add_argument("--kernel-id", type=int, default=1)
    parser.add_argument("--kernel-columns", type=_columns, default=(0,))
    parser.add_argument("--kernel-start-address", type=int, default=0)
    parser.add_argument("--pointer-increment", type=int, default=4)
    parser.add_argument("--fabric-out", type=Path)
    parser.add_argument("--mapping", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--firmware-header", type=Path)
    return parser


def main(argv=None):
    parser = _parser()
    arguments = parser.parse_args(argv)
    try:
        artifacts = generate_openedge_program(
            config_path=arguments.cfg,
            openedge_root=arguments.openedge_root,
            kernel_id=arguments.kernel_id,
            kernel_columns=arguments.kernel_columns,
            kernel_start_address=arguments.kernel_start_address,
            pointer_increment=arguments.pointer_increment,
            fabric_path=arguments.fabric_out,
            mapping_path=arguments.mapping,
            output_directory=arguments.output_dir,
            firmware_header=arguments.firmware_header,
        )
    except (ArtifactError, ImportError, OSError, ValueError) as error:
        parser.error(str(error))

    result = {}
    if artifacts.fabric_path is not None:
        result["fabric"] = str(artifacts.fabric_path)
    if artifacts.native_paths:
        result["native"] = {
            "imem": str(artifacts.native_paths[0]),
            "kmem": str(artifacts.native_paths[1]),
            "manifest": str(artifacts.native_paths[2]),
            "firmware_header": str(artifacts.firmware_header),
        }
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
