"""Command-line boundary from generated OpenEdgeCGRA RTL through Grail mapping."""

import argparse
import json
from pathlib import Path

from .design import OpenEdgeDesign
from .model import FabricError


def _columns(value):
    try:
        columns = tuple(int(item, 10) for item in value.split(","))
    except ValueError as error:
        raise argparse.ArgumentTypeError("columns must be comma-separated integers") from error
    if not columns:
        raise argparse.ArgumentTypeError("at least one kernel column is required")
    return columns


def _parser():
    parser = argparse.ArgumentParser(
        description="Emit cgra-fabric/1 and lower cgra-mapping/1 to OpenEdge bitstreams"
    )
    parser.add_argument("--rows", type=int, default=4)
    parser.add_argument("--columns", type=int, default=4)
    parser.add_argument("--max-columns", type=int, default=4)
    parser.add_argument("--instructions-per-pe", type=int, default=32)
    parser.add_argument("--context-memory-depth", type=int, default=128)
    parser.add_argument("--kernel-memory-depth", type=int, default=16)
    parser.add_argument("--kernel-id", type=int, default=1)
    parser.add_argument("--kernel-columns", type=_columns, default=(0,))
    parser.add_argument("--kernel-start-address", type=int, default=0)
    parser.add_argument("--pointer-increment", type=int, default=4)
    parser.add_argument("--rtl-package", type=Path)
    parser.add_argument("--fabric-out", type=Path)
    parser.add_argument("--mapping", type=Path)
    parser.add_argument("--output-dir", type=Path)
    return parser


def main(argv=None):
    parser = _parser()
    arguments = parser.parse_args(argv)
    if arguments.fabric_out is None and arguments.mapping is None:
        parser.error("request --fabric-out, --mapping, or both")
    if (arguments.mapping is None) != (arguments.output_dir is None):
        parser.error("--mapping and --output-dir must be supplied together")

    try:
        design = OpenEdgeDesign(
            arguments.rows,
            arguments.columns,
            arguments.max_columns,
            arguments.instructions_per_pe,
            arguments.context_memory_depth,
            arguments.kernel_memory_depth,
            kernel_id=arguments.kernel_id,
            kernel_columns=arguments.kernel_columns,
            kernel_start_address=arguments.kernel_start_address,
            pointer_increment=arguments.pointer_increment,
            rtl_package=arguments.rtl_package,
        )
        result = {"fabric": design.fingerprint}
        if arguments.fabric_out is not None:
            result["fabric_path"] = str(design.write_fabric(arguments.fabric_out))
        if arguments.mapping is not None:
            program = design.lower_mapping(arguments.mapping)
            imem_path, kmem_path, manifest_path = program.write_bitstreams(
                arguments.output_dir
            )
            result["native"] = {
                "imem": str(imem_path),
                "kmem": str(kmem_path),
                "manifest": str(manifest_path),
            }
    except (FabricError, OSError, ValueError) as error:
        parser.error(str(error))

    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
