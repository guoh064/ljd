import unittest
import warnings
from types import SimpleNamespace
from unittest.mock import patch

from ljd.ast import builder, mutator, nodes


class StrippedExitTests(unittest.TestCase):
    @patch.object(builder, "_WARP_INSTRUCTIONS", set())
    def test_instruction_edits_preserve_optional_line_info(self):
        for initial in ([], [0, 23, 42]):
            lines = initial.copy()
            state = SimpleNamespace(debuginfo=SimpleNamespace(addr_to_line_map=lines, variable_info=[]))
            instructions = [SimpleNamespace(opcode=-1) for _ in range(3)]
            added = SimpleNamespace(opcode=-1)
            builder._insert_instruction(state, instructions, 2, added)
            self.assertEqual(lines, [0, 23, 23, 42] if initial else [])
            self.assertIs(builder._remove_instruction(state, instructions, 2), added)
            self.assertEqual(lines, initial)

    def test_shared_empty_return_keeps_other_exit_edge(self):
        visitor = mutator.SimpleLoopWarpSwapper()
        visitor.visit_function_definition(None)
        blocks = [nodes.Block() for _ in range(3)]
        first, second, exit_block = blocks
        exit_block.contents.append(nodes.Return())
        for i, block in enumerate((first, second)):
            block.warp = nodes.UnconditionalWarp()
            block.warp.type = nodes.UnconditionalWarp.T_JUMP
            block.warp.target = exit_block
            visitor._fix_uclo_return(blocks, i)
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            visitor.leave_function_definition(None)
        self.assertIsInstance(first.contents[0], nodes.Return)
        self.assertIs(second.warp.target, exit_block)
        self.assertEqual(second.warp.type, nodes.UnconditionalWarp.T_JUMP)
        self.assertFalse(second.contents)
