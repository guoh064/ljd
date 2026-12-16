import io
import unittest

from ljd.ast import nodes, unwarper
from ljd.lua import writer
from test_method_calls import slot, string


def render(*statements):
    root = nodes.FunctionDefinition()
    root.statements.contents.extend(statements)
    output = io.StringIO()
    writer.write(output, root)
    return output.getvalue().strip()


def call(function, *args):
    node = nodes.FunctionCall()
    node.function = function
    node.arguments.contents.extend(args)
    return node


def assign(value):
    node = nodes.Assignment()
    node.destinations.contents.append(slot(0))
    node.expressions.contents.append(value)
    return node


def lookup():
    node = nodes.GetItem()
    node.table = slot(0)
    node.key = slot(1)
    return node


def global_key(name):
    node = nodes.GetItem()
    node.table = nodes.Identifier()
    node.table.type = nodes.Identifier.T_BUILTIN
    node.table.name = "_env"
    node.key = string(name)
    return node


class SyntaxTests(unittest.TestCase):
    def test_global_environment_keys(self):
        for key, expected in [
            ("story_1", "story_1"),
            ("”STORY1”", 'getfenv(1)["”STORY1”"]'),
            ("end", 'getfenv(1)["end"]'),
            ("", 'getfenv(1)[""]'),
            ('a"b\nc\nd\n', r'getfenv(1)["a\"b\nc\nd\n"]'),
        ]:
            with self.subTest(key=key):
                self.assertEqual(render(assign(global_key(key))), "slot0 = " + expected)
                store = assign(slot(1))
                store.destinations.contents[0] = global_key(key)
                self.assertEqual(render(store), expected + " = slot1")

    def test_global_function_with_reserved_key(self):
        store = assign(nodes.FunctionDefinition())
        store.destinations.contents[0] = global_key("end")
        self.assertEqual(render(store), 'getfenv(1)["end"] = function ()\nend')

    def test_separate_calls_only_after_prefix_expressions(self):
        for value, separator in [(slot(2), True), (lookup(), True), (call(slot(1)), True),
                                 (nodes.TableConstructor(), False), (string("abc"), False)]:
            with self.subTest(value=value):
                text = render(assign(value), call(nodes.FunctionDefinition()))
                self.assertEqual(text.splitlines()[0].endswith(";"), separator)
        self.assertIn("slot0();", render(call(slot(0)), call(nodes.FunctionDefinition())))

    def test_shared_nil(self):
        nil = nodes.Primitive()
        nil.type = nil.T_NIL
        self.assertEqual(render(call(slot(0), nil, nil, slot(1))), "slot0(nil, nil, slot1)")
        ret = nodes.Return()
        ret.returns.contents.extend([nil, nil])
        self.assertEqual(render(ret), "return nil, nil")

    def test_terminal_statements(self):
        self.assertTrue(render(nodes.Return(), call(slot(0))).startswith("do return end"))
        loop = nodes.While()
        loop.expression = slot(1)
        loop.statements.contents.extend([nodes.Break(), call(slot(0)), nodes.Break()])
        text = render(loop)
        self.assertIn("do break end", text)
        self.assertTrue(text.endswith("break\nend"))

    def test_long_string_boundary(self):
        for suffix, sep in [("ok", ""), ("]", "="), ("]]x]=", "==")]:
            value = "a\nb\nc\n" + suffix
            self.assertEqual(render(call(slot(0), string(value))),
                             f"slot0([{sep}[\n{value}]{sep}])")

    def test_call_operator_result(self):
        op = nodes.BinaryOperator()
        op.type = op.T_LOGICAL_OR
        op.left, op.right = slot(0), slot(1)
        self.assertEqual(render(call(op)), "(slot0 or slot1)()")

    def test_alternative_receiver_assignments_stay_separate(self):
        start, left, right, end = (nodes.Block() for _ in range(4))
        start.warp = nodes.ConditionalWarp()
        start.warp.true_target, start.warp.false_target = left, right
        for block in (left, right):
            block.warp = nodes.UnconditionalWarp()
            block.warp.target = end
        left.contents.append(assign(call(lookup(), slot(0))))
        right.contents.append(assign(lookup()))
        self.assertTrue(unwarper._branches_update_receiver(start, end, [left, right]))
        right.contents[0].expressions.contents[0].key = slot(2)
        self.assertFalse(unwarper._branches_update_receiver(start, end, [left, right]))
