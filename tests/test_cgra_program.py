import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import hjson

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "util"))

import cgra_program


class OpenEdgeProgramTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary_directory.name)
        self.config = self.directory / "heepsilon_cfg.hjson"
        self.config.write_text(
            """
            {
              cgra: {
                num_columns: 2
                num_rows: 2
                max_columns: default
                rcs_num_instr: 8
                cmem_bk_depth: 32
                kmem_depth: 4
              }
            }
            """,
            encoding="utf-8",
        )

    def tearDown(self):
        self.temporary_directory.cleanup()

    @staticmethod
    def _openedge_module():
        vendor_root = ROOT / "hw/vendor/esl_epfl_cgra"
        sys.path.insert(0, str(vendor_root))
        try:
            import fabric
        finally:
            sys.path.pop(0)
        return fabric

    def _mapping(self, design, *, fabric=None):
        return {
            "schema": "cgra-mapping/1",
            "fabric": design.fingerprint if fabric is None else fabric,
            "ii": 2,
            "contexts": 8,
            "decisions": [
                {
                    "node": "input.row0",
                    "instance": "pe.0.0",
                    "template": "exec.INPUT",
                    "time": 0,
                },
                {
                    "node": "input.row1",
                    "instance": "pe.0.1",
                    "template": "exec.INPUT",
                    "time": 0,
                },
                {
                    "node": "exit.row0",
                    "instance": "pe.0.0",
                    "template": "exec.EXIT",
                    "time": 1,
                },
                {
                    "node": "exit.row1",
                    "instance": "pe.0.1",
                    "template": "exec.EXIT",
                    "time": 1,
                },
            ],
            "io": [
                {
                    "node": "input.row0",
                    "instance": "pe.0.0",
                    "time": 0,
                    "direction": "input",
                },
                {
                    "node": "input.row1",
                    "instance": "pe.0.1",
                    "time": 0,
                    "direction": "input",
                },
            ],
            "provenance": {
                "generator": "Grail.emit_mapping/1",
                "dfg": "heepsilon-focused-test",
            },
        }

    def test_dependency_lock_selects_the_vendored_openedge_bridge(self):
        vendor = hjson.loads(
            (ROOT / "hw/vendor/eslepfl_cgra.vendor.hjson").read_text(
                encoding="utf-8"
            )
        )
        lock = hjson.loads(
            (ROOT / "hw/vendor/eslepfl_cgra.lock.hjson").read_text(
                encoding="utf-8"
            )
        )

        self.assertEqual(
            vendor["upstream"]["url"],
            "https://github.com/accl-kaust/OpenEdgeCGRA.git",
        )
        self.assertRegex(vendor["upstream"]["rev"], r"^[0-9a-f]{40}$")
        self.assertEqual(vendor["upstream"], lock["upstream"])
        self.assertTrue(
            (ROOT / "hw/vendor/esl_epfl_cgra/fabric/__init__.py").is_file()
        )

    def test_bridge_outputs_feed_exact_firmware_arrays_and_manifest(self):
        fabric = self._openedge_module()
        design = fabric.OpenEdgeDesign(
            num_rows=2,
            num_columns=2,
            max_columns=2,
            instructions_per_pe=8,
            context_memory_depth=32,
            kernel_memory_depth=4,
            kernel_id=1,
            kernel_columns=(0, 1),
        )
        mapping = self.directory / "mapping.json"
        mapping.write_text(json.dumps(self._mapping(design)), encoding="utf-8")
        output = self.directory / "native"
        header = self.directory / "cgra_bitstream.h"
        fabric_path = self.directory / "fabric.json"

        artifacts = cgra_program.generate_openedge_program(
            config_path=self.config,
            openedge_root=ROOT / "hw/vendor/esl_epfl_cgra",
            kernel_id=1,
            kernel_columns=(0, 1),
            kernel_start_address=0,
            pointer_increment=4,
            fabric_path=fabric_path,
            mapping_path=mapping,
            output_directory=output,
            firmware_header=header,
        )

        self.assertEqual(
            tuple(path.name for path in artifacts.native_paths),
            ("cgra_imem.bit", "cgra_kmem.bit", "openedge_manifest.json"),
        )
        self.assertEqual(
            (output / "cgra_imem.bit").read_text(encoding="ascii").splitlines(),
            (["0xa80004", "0xc80000"] + ["0x0"] * 30) * 2,
        )
        self.assertEqual(
            (output / "cgra_kmem.bit").read_text(encoding="ascii").splitlines(),
            ["0x0", "0x301", "0x0", "0x0"],
        )
        manifest = json.loads(
            (output / "openedge_manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["kernel"]["columns"], [0, 1])
        self.assertEqual(manifest["kernel"]["column_mask"], 3)
        self.assertEqual(
            [(entry["node"], entry["instance"]) for entry in manifest["io"]],
            [("input.row0", "pe.0.0"), ("input.row1", "pe.0.1")],
        )
        firmware = header.read_text(encoding="ascii")
        self.assertIn("#define CGRA_PROGRAM_KERNEL_ID 1", firmware)
        self.assertIn("#define CGRA_PROGRAM_KERNEL_COLUMN_MASK 0x3u", firmware)
        self.assertIn("cgra_program_kernel_columns[2] = {0, 1}", firmware)
        firmware_arrays = firmware.split("uint32_t cgra_cmem_bitstream", 1)[1]
        self.assertEqual(
            re.findall(r"0x[0-9a-f]+u", firmware_arrays),
            ["0xa80004u", "0xc80000u"]
            + ["0x0u"] * 30
            + ["0xa80004u", "0xc80000u"]
            + ["0x0u"] * 30
            + ["0x0u", "0x301u", "0x0u", "0x0u"],
        )
        compiler = shutil.which("cc")
        if compiler is None:
            self.skipTest("host C compiler is unavailable")
        include = self.directory / "firmware-include"
        include.mkdir()
        source = self.directory / "firmware_header_check.c"
        source.write_text(
            f'#include "{header}"\nint main(void) {{ return 0; }}\n',
            encoding="ascii",
        )

        def compile_header(max_columns, instructions_per_pe):
            (include / "cgra.h").write_text(
                f"""
#include <stdint.h>
#define CGRA_N_ROWS 2
#define CGRA_N_COLS 2
#define CGRA_MAX_COLS {max_columns}
#define CGRA_CMEM_TOT_DEPTH 64
#define CGRA_KMEM_DEPTH 4
#define CGRA_RCS_NUM_CREG {instructions_per_pe}
""",
                encoding="ascii",
            )
            return subprocess.run(
                [
                    compiler,
                    "-std=c11",
                    "-fsyntax-only",
                    f"-I{include}",
                    str(source),
                ],
                check=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )

        matching = compile_header(2, 8)
        self.assertEqual(matching.returncode, 0, matching.stdout)
        wrong_max_columns = compile_header(1, 8)
        self.assertNotEqual(wrong_max_columns.returncode, 0)
        wrong_instruction_slots = compile_header(2, 4)
        self.assertNotEqual(wrong_instruction_slots.returncode, 0)


    def test_unsorted_kernel_columns_are_not_reordered(self):
        with self.assertRaisesRegex(Exception, "strictly ascending"):
            cgra_program.generate_openedge_program(
                config_path=self.config,
                openedge_root=ROOT / "hw/vendor/esl_epfl_cgra",
                kernel_id=1,
                kernel_columns=(1, 0),
                kernel_start_address=0,
                pointer_increment=4,
                fabric_path=self.directory / "fabric.json",
            )

    def test_lowering_failure_propagates_without_partial_handoff(self):
        fabric = self._openedge_module()
        design = fabric.OpenEdgeDesign(
            num_rows=2,
            num_columns=2,
            max_columns=2,
            instructions_per_pe=8,
            context_memory_depth=32,
            kernel_memory_depth=4,
            kernel_id=1,
            kernel_columns=(0,),
        )
        mapping = self.directory / "bad-mapping.json"
        mapping.write_text(
            json.dumps(self._mapping(design, fabric="sha256:" + "0" * 64)),
            encoding="utf-8",
        )
        output = self.directory / "native"
        header = self.directory / "cgra_bitstream.h"

        with self.assertRaisesRegex(Exception, "does not match OpenEdgeDesign"):
            cgra_program.generate_openedge_program(
                config_path=self.config,
                openedge_root=ROOT / "hw/vendor/esl_epfl_cgra",
                kernel_id=1,
                kernel_columns=(0,),
                kernel_start_address=0,
                pointer_increment=4,
                mapping_path=mapping,
                output_directory=output,
                firmware_header=header,
            )

        self.assertFalse(header.exists())

    def test_handoff_rejects_truncated_firmware_arrays(self):
        output = self.directory / "native"
        output.mkdir()
        imem = output / "cgra_imem.bit"
        kmem = output / "cgra_kmem.bit"
        manifest = output / "openedge_manifest.json"
        imem.write_text("0x0\n", encoding="ascii")
        kmem.write_text("0x0\n0x301\n0x0\n0x0\n", encoding="ascii")
        manifest.write_text(
            json.dumps(
                {
                    "schema": "openedge-native-program/1",
                    "parameters": {
                        "cgra_num_rows": 2,
                        "cgra_num_columns": 2,
                        "cgra_max_columns": 2,
                        "cgra_rcs_num_instr": 8,
                        "cgra_cmem_bk_depth": 32,
                        "cgra_kmem_depth": 4,
                    },
                    "kernel": {
                        "kernel_id": 1,
                        "columns": [0, 1],
                        "column_mask": 3,
                        "start_address": 0,
                        "instruction_count": 2,
                        "word": 0x301,
                        "requires_base_columns_free": True,
                    },
                    "io": [],
                }
            ),
            encoding="utf-8",
        )
        header = self.directory / "cgra_bitstream.h"

        with self.assertRaisesRegex(cgra_program.ArtifactError, "64 IMEM words"):
            cgra_program.write_firmware_header(imem, kmem, manifest, header)

        self.assertFalse(header.exists())

    def test_runtime_launch_waits_for_the_manifest_base_columns(self):
        compiler = shutil.which("cc")
        if compiler is None:
            self.skipTest("host C compiler is unavailable")
        include = self.directory / "include"
        include.mkdir()
        (include / "heepsilon.h").write_text("", encoding="ascii")
        (include / "core_v_mini_mcu.h").write_text("", encoding="ascii")
        (include / "cgra_regs.h").write_text(
            """
#define CGRA_KERNEL_ID_REG_OFFSET 0
#define CGRA_COL_STATUS_REG_OFFSET 4
#define CGRA_PTR_IN_COL_0_REG_OFFSET 8
#define CGRA_PTR_OUT_COL_0_REG_OFFSET 12
#define CGRA_PERF_CNT_ENABLE_REG_OFFSET 16
#define CGRA_PERF_CNT_RESET_REG_OFFSET 20
#define CGRA_PERF_CNT_TOTAL_KERNELS_REG_OFFSET 24
#define CGRA_PERF_CNT_COL_0_ACTIVE_CYCLES_REG_OFFSET 28
#define CGRA_PERF_CNT_COL_0_STALL_CYCLES_REG_OFFSET 32
""",
            encoding="ascii",
        )
        (include / "cgra.h").write_text(
            """
#ifndef TEST_CGRA_H
#define TEST_CGRA_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#define CGRA_N_ROWS 2
#define CGRA_CMEM_BK_DEPTH 4
#define CGRA_CMEM_BK_DEPTH_LOG2 2
#define CGRA_KMEM_DEPTH 4
#define CGRA_START_ADDRESS 0
typedef struct { uintptr_t base; } mmio_region_t;
typedef struct cgra { mmio_region_t base_addr; } cgra_t;
uint32_t mmio_region_read32(mmio_region_t region, ptrdiff_t offset);
void mmio_region_write32(mmio_region_t region, ptrdiff_t offset, uint32_t value);
uint32_t cgra_get_status(const cgra_t *cgra);
void cgra_wait_ready(const cgra_t *cgra);
void cgra_prepare_read_ptrs(
    const cgra_t *cgra, uintptr_t physical_read_ptr_base,
    size_t physical_read_ptr_stride, const uint8_t physical_columns[],
    uint8_t column_count);
void cgra_launch_kernel(
    const cgra_t *cgra, uint32_t kernel_id, uint32_t base_column_mask);
#endif
""",
            encoding="ascii",
        )
        harness = self.directory / "driver_harness.c"
        harness.write_text(
            """
#include <stddef.h>
#include <stdint.h>
#include "cgra.h"
#include "cgra_regs.h"

static unsigned kernel_reads;
static unsigned status_reads;
static uint32_t launched_kernel;
static unsigned pointer_writes;
static ptrdiff_t pointer_offsets[2];
static uint32_t pointer_values[2];
static unsigned ready_reads_before_pointers;

uint32_t mmio_region_read32(mmio_region_t region, ptrdiff_t offset) {
  (void)region;
  if (offset == CGRA_KERNEL_ID_REG_OFFSET) {
    return kernel_reads++ == 0 ? 7 : 0;
  }
  if (offset == CGRA_COL_STATUS_REG_OFFSET) {
    return status_reads++ == 0 ? 1 : 2;
  }
  return 0;
}

void mmio_region_write32(
    mmio_region_t region, ptrdiff_t offset, uint32_t value) {
  (void)region;
  if (offset == CGRA_KERNEL_ID_REG_OFFSET) {
    launched_kernel = value;
    return;
  }
  if (pointer_writes < 2) {
    if (pointer_writes == 0) {
      ready_reads_before_pointers = kernel_reads;
    }
    pointer_offsets[pointer_writes] = offset;
    pointer_values[pointer_writes++] = value;
  }
}

int main(void) {
  cgra_t cgra = {{0}};
  const uint8_t physical_columns[2] = {2, 3};
  cgra_prepare_read_ptrs(&cgra, 0x1000, 0x20, physical_columns, 2);
  cgra_launch_kernel(&cgra, 3, 1);
  return pointer_writes == 2
      && pointer_offsets[0] == CGRA_PTR_IN_COL_0_REG_OFFSET
      && pointer_offsets[1] == CGRA_PTR_IN_COL_0_REG_OFFSET + 0x8
      && pointer_values[0] == 0x1040
      && pointer_values[1] == 0x1060
      && ready_reads_before_pointers == 2
      && kernel_reads == 3 && status_reads == 2 && launched_kernel == 3
      ? 0 : 1;
}
""",
            encoding="ascii",
        )
        executable = self.directory / "driver_harness"
        subprocess.run(
            [
                compiler,
                "-std=c11",
                f"-I{include}",
                str(ROOT / "sw/external/drivers/cgra/cgra.c"),
                str(harness),
                "-o",
                str(executable),
            ],
            check=True,
        )
        subprocess.run([str(executable)], check=True)

    def test_existing_verilator_application_path_selects_openedge_handoff(self):
        mapping = self.directory / "mapping.json"
        mapping.write_text("{}", encoding="utf-8")
        handoff = subprocess.run(
            [
                "make",
                "-n",
                "cgra-program",
                "PROJECT=cgra_func_test",
                "CGRA_PROGRAM_GENERATOR=openedge",
                f"CGRA_MAPPING={mapping}",
                "CGRA_KERNEL_COLUMNS=0,1,2,3",
            ],
            cwd=ROOT,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        simulation = subprocess.run(
            [
                "make",
                "-n",
                "run-verilator",
                "MAKE=true",
                "PROJECT=cgra_func_test",
                "CGRA_PROGRAM_GENERATOR=openedge",
                f"CGRA_MAPPING={mapping}",
                "CGRA_KERNEL_COLUMNS=0,1,2,3",
            ],
            cwd=ROOT,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

        self.assertEqual(handoff.returncode, 0, handoff.stdout)
        self.assertIn("util/cgra_program.py", handoff.stdout)
        self.assertIn(
            "sw/applications/cgra_func_test/cgra_bitstream.h", handoff.stdout
        )
        self.assertEqual(simulation.returncode, 0, simulation.stdout)
        self.assertIn("true app PROJECT=cgra_func_test", simulation.stdout)
        self.assertIn("+firmware=../../../sw/build/main.hex", simulation.stdout)


if __name__ == "__main__":
    unittest.main()
