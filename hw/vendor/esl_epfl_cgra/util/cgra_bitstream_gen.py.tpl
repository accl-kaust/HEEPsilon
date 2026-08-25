#!/usr/bin/env python3

# Copyright EPFL contributors.
# Licensed under the Apache License, Version 2.0, see LICENSE for details.
# SPDX-License-Identifier: Apache-2.0

import os
import sys
from pathlib import Path

import log2file as logfunc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fabric.abi import (
    Instruction,
    INSTRUCTION_WIDTH,
    OpenEdgeParameters,
    assert_rtl_conformance,
    encode_instruction,
    encode_kernel_word,
)

######################################################################

def get_bin(x, n=0):
    """
    Get the binary representation of x.

    Parameters
    ----------
    x : int
    n : int
        Minimum number of digits. If x needs less digits in binary, the rest
        is filled with zeros.

    Returns
    -------
    str
    """
    return format(x, 'b').zfill(n)


<%text>
##########################################################################
#   _____ _____ _____              _____ ____  _   _ ______ _____ _____  #
#  / ____/ ____|  __ \    /\      / ____/ __ \| \ | |  ____|_   _/ ____| #
# | |   | |  __| |__) |  /  \    | |   | |  | |  \| | |__    | || |  __  #
# | |   | | |_ |  _  /  / /\ \   | |   | |  | | . ` |  __|   | || | |_ | #
# | |___| |__| | | \ \ / ____ \  | |___| |__| | |\  | |     _| || |__| | #
#  \_____\_____|_|  \_/_/    \_\  \_____\____/|_| \_|_|    |_____\_____| #
#                                                                        #
##########################################################################
</%text>\

PARAMETERS = OpenEdgeParameters(
    num_rows=${cgra_num_rows},
    num_columns=${cgra_num_columns},
    max_columns=${cgra_max_columns},
    instructions_per_pe=${cgra_rcs_num_instr},
    context_memory_depth=${cgra_cmem_bk_depth},
    kernel_memory_depth=${cgra_kmem_depth},
)
assert_rtl_conformance(Path(__file__).resolve().parents[1] / "hw/rtl/cgra_pkg.sv.tpl")

CGRA_N_COL = PARAMETERS.num_columns
CGRA_N_ROW = PARAMETERS.num_rows
CGRA_MAX_COL = PARAMETERS.max_columns
RCS_NUM_CREG = PARAMETERS.instructions_per_pe
RCS_NUM_CREG_LOG2 = PARAMETERS.instruction_address_width
CGRA_CMEM_BK_DEPTH = PARAMETERS.context_memory_depth
CGRA_CMEM_BK_DEPTH_LOG2 = PARAMETERS.context_memory_address_width
CGRA_KMEM_DEPTH = PARAMETERS.kernel_memory_depth
CGRA_KMEM_WIDTH = PARAMETERS.kmem_width

def kernel_word(column_count, start_address, instruction_count):
    word = encode_kernel_word(
        PARAMETERS,
        columns=range(column_count),
        start_address=start_address,
        instruction_count=instruction_count,
    )
    return get_bin(word, CGRA_KMEM_WIDTH)

<%text>
#################################################################
#  _____   _____  _____    _____ ____  _   _ _____ _____ _____  #
# |  __ \ / ____|/ ____|  / ____/ __ \| \ | |  ___|_   _/ ____| #
# | |__) | |    | (___   | |   | |  | |  \| | |__   | || |  __  #
# |  _  /| |     \___ \  | |   | |  | | . ` |  __|  | || | |_ | #
# | | \ \| |____ ____) | | |___| |__| | |\  | |    _| || |__| | #
# |_|  \_\\_____|_____/   \_____\____/|_| \_|_|   |_____\_____| #
#                                                               #
#################################################################
</%text>\

CGRA_CMEM_WIDTH = INSTRUCTION_WIDTH


rcs_nop_instr = ['ZERO', 'ZERO', 'NOP', '-', 'SELF', '0']

<%text>
#####################################################################################
#  _  _______ _____     _____ ____  _   _ _____  __          ______  _____  _____   #
# | |/ /  ___|  __ \   / ____/ __ \| \ | |  ___| \ \        / / __ \|  __ \|  __ \  #
# | ' /| |__ | |__) | | |   | |  | |  \| | |__    \ \  /\  / / |  | | |__) | |  | | #
# |  < |  __||  _  /  | |   | |  | | . ` |  __|    \ \/  \/ /| |  | |  _  /| |  | | #
# | . \| |___| | \ \  | |___| |__| | |\  | |        \  /\  / | |__| | | \ \| |__| | #
# |_|\_\_____|_|  \_\  \_____\____/|_| \_|_|         \/  \/   \____/|_|  \_\_____/  #
#                                                                                   #
#####################################################################################
</%text>\

ker_null_conf = get_bin(0, CGRA_KMEM_WIDTH)

<%text>
#####################################################################################
</%text>\

rcs_imem_file = '../bitstream/cgra_imem.bit'
ker_kmem_file = '../bitstream/cgra_kmem.bit'

if not os.path.exists('../bitstream'):
    os.mkdir('../bitstream')

open(rcs_imem_file, 'w')
open(ker_kmem_file, 'w')

rcs_logger = logfunc.log2file(rcs_imem_file, CGRA_CMEM_WIDTH + 4) # + 0b<>, 
ker_logger = logfunc.log2file(ker_kmem_file, CGRA_KMEM_WIDTH)

rcs_instructions = [[rcs_nop_instr for _ in range(CGRA_CMEM_BK_DEPTH)] for _ in range (CGRA_N_ROW)]
ker_conf_words   = [ker_null_conf for _ in range(CGRA_KMEM_DEPTH)]

# First entry is always null
ker_conf_words[0] = ker_null_conf

# ================================================================================ #
# ========================> UNCOMMENT KERNEL INSTRUCTIONS <======================= #
# ================================================================================ #

# ID zero is reserved (= no kernel request)
ker_next_id    = 1
# First kernel start at adress 0
ker_start_add  = 0

# The order of the kernel in memory (and their ID) correspond to the execution order given below

# exec(open("instructions_dbl_min.py").read())
# exec(open("instructions_dbl_max.py").read())
# exec(open("instructions_max_peak.py").read())
# exec(open("instructions_min_max_circular.py").read())

exec(open("instructions_fft_bitrev.py").read())
exec(open("instructions_fft_cplx.py").read())
exec(open("instructions_fft_cplx_forever.py").read())
# exec(open("instructions_fft_splitops.py").read())

# exec(open("instructions_while_loop_100percent.py").read())
# exec(open("instructions_while_loop_75percent.py").read())
# exec(open("instructions_while_loop_50percent.py").read())

# exec(open("instructions_func_test.py").read())

# PRINT STATS
print("CGRA conf. word width  :", CGRA_KMEM_WIDTH)
print("CGRA instruction width :", CGRA_CMEM_WIDTH)
print("CGRA number of kernels :", ker_next_id-1)
print("-------------------------------------")

# Check instruction memory is large enough
if ker_start_add > CGRA_CMEM_BK_DEPTH:
    print("ERROR: TOO MANY INSTRUCTIONS FOR CGRA MEMORY")
else:
    print("INFO: {}/{} CGRA INSTRUCTIONS".format(ker_start_add, CGRA_CMEM_BK_DEPTH));

print("-------------------------------------")

for i in range(0,CGRA_KMEM_DEPTH):
    # ker_logger.log_line(ker_conf_words[i])
    ker_logger.log_line(hex(int(ker_conf_words[i],2)))
    # print(ker_conf_words[i])
    # print(hex(int(ker_conf_words[i],2)))

for i in range(0,CGRA_N_ROW):
    for instruction in rcs_instructions[i]:
        rcs_logger.log_line(hex(encode_instruction(Instruction.from_fixture(instruction))))

