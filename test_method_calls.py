import io
import unittest

from ljd.ast import nodes, slotworks
from ljd.lua import writer


def slot(index):
    identifier = nodes.Identifier()
    identifier.type = nodes.Identifier.T_SLOT
    identifier.slot = index
    return identifier


def string(value):
    constant = nodes.Constant()
    constant.type = nodes.Constant.T_STRING
    constant.value = value
    return constant


def render(key, *arguments):
    call = nodes.FunctionCall()
    call.function = nodes.GetItem()
    call.function.table = slot(0)
    call.function.key = key
    call.arguments.contents.extend(arguments)
    root = nodes.FunctionDefinition()
    root.statements.contents.append(call)
    slotworks.simplify_ast(root)
    output = io.StringIO()
    writer.write(output, root)
    return output.getvalue().strip()


class MethodCallTests(unittest.TestCase):
    def test_dynamic_lookup_keeps_explicit_receiver(self):
        self.assertEqual(render(slot(1), slot(0)), "slot0[slot1](slot0)")
        self.assertEqual(render(slot(1), slot(0), slot(2), nodes.Vararg()),
                         "slot0[slot1](slot0, slot2, ...)")

    def test_only_matching_literal_method_uses_colon(self):
        self.assertEqual(render(string("Run"), slot(0), slot(2)), "slot0:Run(slot2)")
        self.assertEqual(render(string("Run"), slot(1)), "slot0.Run(slot1)")
        self.assertEqual(render(string("Run")), "slot0.Run()")

    def test_invalid_method_names_keep_bracket_syntax(self):
        for key in ("end", "a-b", "1st"):
            with self.subTest(key=key):
                self.assertEqual(render(string(key), slot(0), nodes.Vararg()),
                                 f'slot0["{key}"](slot0, ...)')
