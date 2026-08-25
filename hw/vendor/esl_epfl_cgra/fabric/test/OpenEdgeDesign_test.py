import json
from pathlib import Path

import pytest

from fabric import FabricError, MappingPackage, OpenEdgeDesign
from fabric.abi import (
    Instruction,
    OpenEdgeParameters,
    assert_rtl_conformance,
    encode_instruction,
    encode_kernel_word,
)
from fabric.model import Template

ROOT = Path(__file__).resolve().parents[2]

_LEGACY_MUX = [
    "ZERO", "SELF", "RCL", "RCR", "RCT", "RCB", "R0", "R1", "R2", "R3", "IMM"
]
_LEGACY_ALU = [
    "NOP", "SADD", "SSUB", "SMUL", "FXPMUL", "SLL", "SRL", "SRA",
    "LAND", "LOR", "LXOR", "LNAND", "LNOR", "LNXOR", "BSFA", "BZFA",
    "BEQ", "BNE", "BLT", "BGE", "JUMP", "LWD", "SWD", "LWI", "SWI", "EXIT",
]
_LEGACY_FLAG = ["SELF", "RCL", "RCR", "RCT", "RCB"]


def _legacy_word(fields):
    mux_a, mux_b, operation, destination, flag, immediate = fields
    mux_a = "ZERO" if mux_a == "-" else mux_a
    mux_b = "ZERO" if mux_b == "-" else mux_b
    operation = "NOP" if operation == "-" else operation
    flag = "SELF" if flag == "-" else flag
    immediate = 0 if immediate == "-" else int(immediate)
    register = 0 if destination == "-" else int(destination[1:])
    write_enable = destination != "-"
    return (
        (_LEGACY_MUX.index(mux_a) << 28)
        | (_LEGACY_MUX.index(mux_b) << 24)
        | (_LEGACY_ALU.index(operation) << 19)
        | (register << 17)
        | (int(write_enable) << 16)
        | (_LEGACY_FLAG.index(flag) << 13)
        | (immediate & 0x1FFF)
    )


def _fixture_words(path):
    parameters = OpenEdgeParameters()
    nop = ["ZERO", "ZERO", "NOP", "-", "SELF", "0"]
    def kernel_word(column_count, start_address, instruction_count):
        word = encode_kernel_word(
            parameters,
            columns=range(column_count),
            start_address=start_address,
            instruction_count=instruction_count,
        )
        return format(word, "b").zfill(parameters.kmem_width)

    namespace = {
        "CGRA_N_COL": parameters.num_columns,
        "CGRA_N_ROW": parameters.num_rows,
        "CGRA_CMEM_BK_DEPTH": parameters.context_memory_depth,
        "CGRA_CMEM_BK_DEPTH_LOG2": parameters.context_memory_address_width,
        "RCS_NUM_CREG": parameters.instructions_per_pe,
        "RCS_NUM_CREG_LOG2": parameters.instruction_address_width,
        "get_bin": lambda value, width=0: format(value, "b").zfill(width),
        "kernel_word": kernel_word,
        "ker_conf_words": ["0" * parameters.kmem_width] * parameters.kernel_memory_depth,
        "ker_next_id": 1,
        "ker_start_add": 0,
        "rcs_nop_instr": nop,
        "rcs_instructions": [
            [nop for _ in range(parameters.context_memory_depth)]
            for _ in range(parameters.num_rows)
        ],
    }
    exec(compile(path.read_text(), str(path), "exec"), namespace)
    used = namespace["ker_start_add"]
    return [
        fields
        for row in namespace["rcs_instructions"]
        for fields in row[:used]
    ]


def _mapping(design, decisions, *, ii=2, io=()):
    return {
        "schema": "cgra-mapping/1",
        "fabric": design.fingerprint,
        "ii": ii,
        "contexts": design.context_count,
        "decisions": list(decisions),
        "io": list(io),
        "provenance": {"generator": "Grail.emit_mapping/1", "dfg": "focused"},
    }


def test_native_encoder_is_differentially_exact_for_handwritten_fixtures():
    assert_rtl_conformance(ROOT / "hw/rtl/cgra_pkg.sv.tpl")
    fixtures = (
        ROOT / "util/instructions_fft_bitrev.py",
        ROOT / "util/instructions_fft_cplx.py",
        ROOT / "util/instructions_fft_cplx_forever.py",
    )
    words = [fields for fixture in fixtures for fields in _fixture_words(fixture)]
    assert words
    for fields in words:
        assert encode_instruction(Instruction.from_fixture(fields)) == _legacy_word(fields)


def test_parameterized_widths_and_kernel_word_follow_rtl_package():
    parameters = OpenEdgeParameters(
        num_rows=3,
        num_columns=6,
        max_columns=4,
        instructions_per_pe=16,
        context_memory_depth=128,
        kernel_memory_depth=8,
    )
    assert parameters.kmem_width == 6 + 7 + 4
    word = encode_kernel_word(parameters, columns=(1, 2), start_address=32, instruction_count=9)
    assert word == (0b000110 << 11) | (32 << 4) | 8


def test_effective_context_capacity_accounts_for_all_column_blocks():
    design = OpenEdgeDesign(
        num_rows=1,
        num_columns=2,
        max_columns=2,
        instructions_per_pe=8,
        context_memory_depth=10,
        kernel_memory_depth=2,
        kernel_id=1,
        kernel_columns=(0, 1),
        kernel_start_address=2,
    )
    assert design.context_count == 4
    document = design.fabric_document()
    assert document["meta"]["context_count"] == 4
    assert document["attrs"]["context_count"] == 4
    program = design.lower_mapping(
        _mapping(
            design,
            (
                {
                    "node": "exit.0",
                    "instance": "pe.0.0",
                    "template": "exec.EXIT",
                    "time": 3,
                },
                {
                    "node": "exit.1",
                    "instance": "pe.1.0",
                    "template": "exec.EXIT",
                    "time": 3,
                },
            ),
        )
    )
    exit_word = encode_instruction(Instruction(operation="EXIT"))
    assert program.kernel.instruction_count == 4
    assert program.imem_words[0][5] == exit_word
    assert program.imem_words[0][9] == exit_word

    with pytest.raises(FabricError, match="no complete instruction epoch"):
        OpenEdgeDesign(
            num_rows=1,
            num_columns=2,
            max_columns=2,
            instructions_per_pe=8,
            context_memory_depth=4,
            kernel_memory_depth=2,
            kernel_id=1,
            kernel_columns=(0, 1),
            kernel_start_address=3,
        )


def test_register_holds_share_the_single_native_write_port():
    design = OpenEdgeDesign(kernel_columns=(0,))
    pe = design.fabric_document()["types"]["openedge_pe"]
    resources = {resource["id"]: resource for resource in pe["resources"]}
    assert resources["register_write_port"] == {
        "id": "register_write_port",
        "kind": "internal",
        "cap": 1,
    }
    templates = {template["id"]: template for template in pe["templates"]}
    for template_id in ("reg0.hold0", "reg1.hold0"):
        assert {
            "res": "register_write_port",
            "n": 1,
            "at": 0,
        } in templates[template_id]["am"]


def test_control_targets_use_unsigned_raw_immediates():
    design = OpenEdgeDesign(
        num_rows=1,
        num_columns=1,
        max_columns=1,
        instructions_per_pe=8192,
        context_memory_depth=8192,
        kernel_memory_depth=2,
        kernel_id=1,
        kernel_columns=(0,),
    )
    mapping = _mapping(
        design,
        (
            {
                "node": "jump",
                "instance": "pe.0.0",
                "template": "exec.JUMP_IMM",
                "time": 0,
                "binds": {"target": "5000"},
            },
            {
                "node": "exit",
                "instance": "pe.0.0",
                "template": "exec.EXIT",
                "time": 5000,
            },
        ),
        ii=1,
    )
    program = design.lower_mapping(mapping)
    assert program.imem_words[0][0] == encode_instruction(
        Instruction("IMM", "ZERO", "JUMP", immediate=5000)
    )
    with pytest.raises(FabricError, match="signed 13 bits"):
        Instruction(operation="SADD", immediate=5000)


@pytest.mark.parametrize(
    ("side", "route_template", "immediate", "expected"),
    (
        ("LHS", "mux_b.SELF", -3, Instruction("IMM", "SELF", "SADD", immediate=-3)),
        ("RHS", "mux_a.SELF", 5, Instruction("SELF", "IMM", "SADD", immediate=5)),
    ),
)
def test_add_immediate_preserves_the_nonliteral_operand(
    side, route_template, immediate, expected
):
    design = OpenEdgeDesign(
        num_rows=1,
        num_columns=1,
        max_columns=1,
        instructions_per_pe=2,
        context_memory_depth=4,
        kernel_memory_depth=2,
        kernel_id=1,
        kernel_columns=(0,),
    )
    mapping = _mapping(
        design,
        (
            {
                "node": "operand",
                "instance": "pe.0.0",
                "template": route_template,
                "time": 0,
            },
            {
                "node": "add",
                "instance": "pe.0.0",
                "template": f"exec.ADD_IMM_{side}",
                "time": 0,
                "binds": {"immediate": str(immediate)},
            },
            {
                "node": "exit",
                "instance": "pe.0.0",
                "template": "exec.EXIT",
                "time": 1,
            },
        ),
    )
    program = design.lower_mapping(mapping)
    assert program.imem_words[0][0] == encode_instruction(expected)


def test_fabric_declares_explicit_bind_sources_and_uniform_route_cost():
    design = OpenEdgeDesign(kernel_columns=(0,))
    pe = design.fabric_document()["types"]["openedge_pe"]
    templates = {template["id"]: template for template in pe["templates"]}
    assert templates["exec.CONST"]["binds"] == [
        {"name": "immediate", "source": "node_literal"}
    ]
    assert templates["exec.JUMP_IMM"]["binds"] == [
        {
            "name": "target",
            "source": "node_parameter",
            "parameter": "target",
        }
    ]
    assert {
        template["hop_weight"]
        for template in pe["templates"]
        if template["role"] == "route"
    } == {1}
    assert templates["exec.CONST"]["outs"] == [["data_out", 1], ["flag_out", 1]]
    assert templates["exec.SELECT"]["ins"][0] == ["alu_flag", 0]
    assert design.fabric_document()["transport"]["io_ports"] == {
        f"pe.0.{row}": ["column_pointer_pair", 0] for row in range(4)
    }

def test_result_aliases_are_explicit_on_the_wire():
    design = OpenEdgeDesign(kernel_columns=(0,))
    templates = {
        template["id"]: template
        for template in design.fabric_document()["types"]["openedge_pe"]["templates"]
    }
    for template_id in (
        "exec.ADD",
        "exec.ADD_IMM_LHS",
        "exec.CONST",
        "exec.SELECT",
        "exec.INPUT",
        "exec.LOAD",
    ):
        assert templates[template_id]["coupledOutputs"] == [
            ["data_out", "flag_out"]
        ]
    for template_id in (
        "exec.OUTPUT",
        "exec.STORE",
        "exec.JUMP_IMM",
        "exec.EXIT",
        "route.SELF",
        "route_flag.SELF",
        "reg0.hold0",
    ):
        assert "coupledOutputs" not in templates[template_id]


def test_coupled_output_groups_are_schema_checked():
    common = {
        "id": "exec.TEST",
        "role": "exec",
        "operation": "TEST",
        "outputs": (("data", 1), ("flag", 1), ("other", 1)),
    }
    assert Template(
        **common, coupled_outputs=(("data", "flag"),)
    ).to_wire()["coupledOutputs"] == [["data", "flag"]]
    with pytest.raises(FabricError, match="at least two"):
        Template(**common, coupled_outputs=(("data",),))
    with pytest.raises(FabricError, match="declared outputs"):
        Template(**common, coupled_outputs=(("data", "missing"),))
    with pytest.raises(FabricError, match="equal access time"):
        Template(
            **dict(common, outputs=(("data", 1), ("flag", 2))),
            coupled_outputs=(("data", "flag"),),
        )
    with pytest.raises(FabricError, match="disjoint"):
        Template(
            **common,
            coupled_outputs=(("data", "flag"), ("flag", "other")),
        )


def test_one_producer_fans_out_to_data_and_select_flag_planes():
    design = OpenEdgeDesign(
        num_rows=2,
        num_columns=1,
        max_columns=1,
        instructions_per_pe=4,
        context_memory_depth=16,
        kernel_memory_depth=4,
        kernel_id=1,
        kernel_columns=(0,),
    )
    mapping = _mapping(
        design,
        (
            {
                "node": "producer",
                "instance": "pe.0.0",
                "template": "exec.CONST",
                "time": 0,
                "binds": {"immediate": "7"},
            },
            {"node": "producer", "instance": "pe.0.0", "template": "mux_a.SELF", "time": 1},
            {"node": "zero", "instance": "pe.0.0", "template": "mux_b.ZERO", "time": 1},
            {"node": "data", "instance": "pe.0.0", "template": "exec.ADD", "time": 1},
            {"node": "producer", "instance": "pe.0.1", "template": "mux_flag.RCT", "time": 1},
            {"node": "false", "instance": "pe.0.1", "template": "mux_a.ZERO", "time": 1},
            {"node": "true", "instance": "pe.0.1", "template": "mux_b.ZERO", "time": 1},
            {"node": "select", "instance": "pe.0.1", "template": "exec.SELECT", "time": 1},
            {"node": "exit.0", "instance": "pe.0.0", "template": "exec.EXIT", "time": 2},
            {"node": "exit.1", "instance": "pe.0.1", "template": "exec.EXIT", "time": 2},
        ),
    )
    program = design.lower_mapping(mapping)
    assert program.imem_words[0][1] == encode_instruction(
        Instruction("SELF", "ZERO", "SADD")
    )
    assert program.imem_words[1][1] == encode_instruction(
        Instruction("ZERO", "ZERO", "BZFA", flag="RCT")
    )
    assert sum(decision.node == "producer" for decision in program.decisions) == 3


def test_select_predicate_can_cross_two_flag_torus_hops():
    design = OpenEdgeDesign(
        num_rows=3,
        num_columns=1,
        max_columns=1,
        instructions_per_pe=4,
        context_memory_depth=16,
        kernel_memory_depth=4,
        kernel_id=1,
        kernel_columns=(0,),
    )
    mapping = _mapping(
        design,
        (
            {
                "node": "producer",
                "instance": "pe.0.0",
                "template": "exec.CONST",
                "time": 0,
                "binds": {"immediate": "-5"},
            },
            {
                "node": "producer",
                "instance": "pe.0.1",
                "template": "route_flag.RCT",
                "time": 1,
            },
            {
                "node": "producer",
                "instance": "pe.0.2",
                "template": "mux_flag.RCT",
                "time": 2,
            },
            {"node": "false", "instance": "pe.0.2", "template": "mux_a.ZERO", "time": 2},
            {"node": "true", "instance": "pe.0.2", "template": "mux_b.ZERO", "time": 2},
            {"node": "select", "instance": "pe.0.2", "template": "exec.SELECT", "time": 2},
            {"node": "exit.0", "instance": "pe.0.0", "template": "exec.EXIT", "time": 3},
            {"node": "exit.1", "instance": "pe.0.1", "template": "exec.EXIT", "time": 3},
            {"node": "exit.2", "instance": "pe.0.2", "template": "exec.EXIT", "time": 3},
        ),
    )
    program = design.lower_mapping(mapping)
    assert program.imem_words[1][1] == encode_instruction(
        Instruction("RCT", "ZERO", "SADD")
    )
    assert program.imem_words[2][2] == encode_instruction(
        Instruction("ZERO", "ZERO", "BZFA", flag="RCT")
    )


def test_straight_line_mapping_lowers_to_exact_imem_and_kmem(tmp_path):
    design = OpenEdgeDesign(
        num_rows=2,
        num_columns=2,
        max_columns=2,
        instructions_per_pe=8,
        context_memory_depth=32,
        kernel_memory_depth=4,
        kernel_id=1,
        kernel_columns=(0,),
    )
    mapping = _mapping(
        design,
        (
            {"node": "zero.a", "instance": "pe.0.0", "template": "mux_a.ZERO", "time": 0},
            {"node": "zero.b", "instance": "pe.0.0", "template": "mux_b.ZERO", "time": 0},
            {"node": "sum", "instance": "pe.0.0", "template": "exec.ADD", "time": 0},
            {"node": "exit.0", "instance": "pe.0.0", "template": "exec.EXIT", "time": 1},
            {"node": "exit.1", "instance": "pe.0.1", "template": "exec.EXIT", "time": 1},
        ),
    )
    program = design.lower_mapping(mapping)
    assert program.imem_words[0][0] == encode_instruction(
        Instruction("ZERO", "ZERO", "SADD")
    )
    assert program.imem_words[0][1] == encode_instruction(Instruction(operation="EXIT"))
    assert program.imem_words[1][1] == encode_instruction(Instruction(operation="EXIT"))
    assert program.kernel.instruction_count == 2
    assert program.kmem_words[1] == encode_kernel_word(
        design.parameters, columns=(0,), start_address=0, instruction_count=2
    )
    assert program.termination == "exit"
    imem_path, kmem_path, manifest_path = program.write_bitstreams(tmp_path)
    assert imem_path.name == "cgra_imem.bit"
    assert kmem_path.name == "cgra_kmem.bit"
    assert len(imem_path.read_text().splitlines()) == 2 * 32
    assert len(kmem_path.read_text().splitlines()) == 4
    manifest = json.loads(manifest_path.read_text())
    assert manifest["fabric"] == design.fingerprint
    assert {decision["node"] for decision in manifest["decisions"]} == {
        "zero.a",
        "zero.b",
        "sum",
        "exit.0",
        "exit.1",
    }


def test_recurrent_branch_is_native_control_flow_without_hidden_words():
    design = OpenEdgeDesign(
        num_rows=1,
        num_columns=2,
        max_columns=1,
        instructions_per_pe=8,
        context_memory_depth=16,
        kernel_memory_depth=4,
        kernel_id=1,
        kernel_columns=(0,),
    )
    mapping = _mapping(
        design,
        ({
            "node": "loop",
            "instance": "pe.0.0",
            "template": "exec.JUMP_IMM",
            "time": 0,
            "binds": {"target": "0"},
        },),
        ii=1,
    )
    program = design.lower_mapping(mapping)
    assert program.kernel.instruction_count == 1
    assert program.imem_words[0][0] == encode_instruction(
        Instruction("IMM", "ZERO", "JUMP", immediate=0)
    )
    assert program.control_flow == ((0, 0, "jump"),)
    assert program.termination == "branch"


def test_same_column_memory_contention_declares_row_priority_and_stall():
    design = OpenEdgeDesign(
        num_rows=2,
        num_columns=1,
        max_columns=1,
        instructions_per_pe=4,
        context_memory_depth=8,
        kernel_memory_depth=4,
        kernel_id=1,
        kernel_columns=(0,),
    )
    mapping = _mapping(
        design,
        (
            {"node": "in0", "instance": "pe.0.0", "template": "exec.INPUT", "time": 0},
            {"node": "in1", "instance": "pe.0.1", "template": "exec.INPUT", "time": 0},
            {"node": "exit.0", "instance": "pe.0.0", "template": "exec.EXIT", "time": 1},
            {"node": "exit.1", "instance": "pe.0.1", "template": "exec.EXIT", "time": 1},
        ),
        io=(
            {"node": "in0", "instance": "pe.0.0", "time": 0, "direction": "input"},
            {"node": "in1", "instance": "pe.0.1", "time": 0, "direction": "input"},
        ),
    )
    program = design.lower_mapping(mapping)
    assert program.timing[0].memory_rows == (0, 1)
    assert program.timing[0].minimum_cycles == 4
    assert program.timing[0].external_wait_states is True
    assert tuple((entry.node, entry.instance) for entry in program.io) == (
        ("in0", "pe.0.0"),
        ("in1", "pe.0.1"),
    )
    swapped = json.loads(json.dumps(mapping))
    swapped["io"][0]["instance"], swapped["io"][1]["instance"] = (
        swapped["io"][1]["instance"],
        swapped["io"][0]["instance"],
    )
    with pytest.raises(FabricError, match="no matching native input decision"):
        design.lower_mapping(swapped)



def test_mapping_reader_and_fingerprint_are_strict(tmp_path):
    design = OpenEdgeDesign(kernel_columns=(0,))
    valid = _mapping(
        design,
        ({"node": "exit", "instance": "pe.0.0", "template": "exec.EXIT", "time": 0},),
        ii=1,
    )
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps(valid))
    assert MappingPackage.read(path).fabric == design.fingerprint

    malformed = dict(valid, extra=True)
    with pytest.raises(FabricError, match="keys must be exactly"):
        MappingPackage.from_dict(malformed)
    missing_node = json.loads(json.dumps(valid))
    del missing_node["decisions"][0]["node"]
    with pytest.raises(FabricError, match="unsupported or missing"):
        MappingPackage.from_dict(missing_node)
    bad_bind = json.loads(json.dumps(valid))
    bad_bind["decisions"][0]["binds"] = {"target": "0x1"}
    with pytest.raises(FabricError, match="decimal string"):
        MappingPackage.from_dict(bad_bind)
    with pytest.raises(FabricError, match="does not match"):
        design.lower_mapping(dict(valid, fabric="sha256:" + "0" * 64))


def test_unrepresentable_schedule_is_rejected():
    design = OpenEdgeDesign(
        num_rows=1,
        num_columns=1,
        max_columns=1,
        instructions_per_pe=2,
        context_memory_depth=4,
        kernel_memory_depth=2,
        kernel_id=1,
        kernel_columns=(0,),
    )
    conflict = _mapping(
        design,
        (
            {"node": "a", "instance": "pe.0.0", "template": "exec.ADD", "time": 0},
            {"node": "b", "instance": "pe.0.0", "template": "exec.SUB", "time": 0},
            {"node": "exit", "instance": "pe.0.0", "template": "exec.EXIT", "time": 1},
        ),
    )
    with pytest.raises(FabricError, match="multiple operations"):
        design.lower_mapping(conflict)

    missing_control = _mapping(
        design,
        ({"node": "a", "instance": "pe.0.0", "template": "exec.ADD", "time": 0},),
        ii=1,
    )
    with pytest.raises(FabricError, match="explicit EXIT or recurrent branch"):
        design.lower_mapping(missing_control)
