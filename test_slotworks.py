import unittest
import warnings
from unittest.mock import patch

from ljd.ast import nodes, slotworks
from test_method_calls import slot


def assignment_info(value, use_path, multiple=True):
    info = slotworks.SlotInfo(42)
    info.assignment = nodes.Assignment()
    info.assignment.expressions.contents.append(value)
    dest = slot(0)
    info.assignment.destinations.contents.append(dest)
    if multiple:
        info.assignment.destinations.contents.append(slot(1))
    for path in ([info.assignment, info.assignment.destinations, dest], use_path):
        ref = slotworks.SlotReference()
        ref.identifier = path[-1]
        ref.identifier.id = info.slot_id
        ref.path = path
        info.references.append(ref)
    return info


def collect(info, simple_only):
    data = slotworks.RefsProcessData([info], [], [], [], [], [])
    with warnings.catch_warnings():
        warnings.simplefilter('error')
        slotworks._fill_refs(data, simple_only=simple_only)
    return data


class SlotRecheckTests(unittest.TestCase):
    def test_multiple_definite_reads_leave_candidates_intact(self):
        use = nodes.Assignment()
        use.destinations.contents.append(slot(2))
        info = assignment_info(nodes.FunctionCall(), [use, use.expressions, slot(0)])
        info.references.append(info.references[1])
        ref = slotworks.SlotReference()
        ref.identifier = slot(0)
        ref.identifier._ids = [42]
        info.references.append(ref)
        for _ in range(2):
            self.assertEqual(collect(info, False).massive, [])
            self.assertEqual(ref.identifier._ids, [42])
            self.assertEqual(len(info.references), 4)

    def test_recheck_does_not_consume_iterator_candidates_again(self):
        warp = nodes.IteratorWarp()
        info = assignment_info(nodes.FunctionCall(), [warp, warp.controls, slot(0)])
        first = collect(info, False)
        self.assertEqual(len(first.iterators), 1)

        # The same register has been reused by another loop.
        ref = slotworks.SlotReference()
        ref.identifier = slot(0)
        ref.identifier._ids = [99]
        info.references.append(ref)
        second = collect(info, True)
        self.assertEqual(second.iterators, [])
        self.assertEqual(len(info.references), 3)
        self.assertEqual(ref.identifier._ids, [99])

    def test_recheck_keeps_independent_nil_substitutions(self):
        nil = nodes.Primitive()
        nil.type = nil.T_NIL
        call = nodes.FunctionCall()
        info = assignment_info(nil, [call, call.arguments, slot(0)])
        self.assertEqual(len(collect(info, True).simple), 1)

    def test_recheck_filters_adjacent_unrelated_slots(self):
        block = nodes.Block()
        slots = [slotworks.SlotInfo(i) for i in range(3)]
        ref = slotworks.SlotReference()
        ref.path = [block]
        slots[2].references = [ref, ref]

        def revisit(node, dirty_callback):
            dirty_callback(node)

        with patch.object(slotworks, "simplify_ast", revisit), \
                patch.object(slotworks, "_cleanup_invalid_nodes"), \
                patch.object(slotworks, "_collect_slots", return_value=(slots, [])), \
                patch.object(slotworks, "_fill_refs") as fill:
            slotworks._recheck_unsafe_cases(block, [slots[2]], False)
        self.assertEqual(fill.call_args.args[0].slots, [slots[2]])

    def test_table_key_is_not_constructor_receiver(self):
        for receiver in (False, True):
            with self.subTest(receiver=receiver):
                write = nodes.Assignment()
                item = nodes.GetItem()
                item.table, item.key = slot(1), slot(0)
                write.destinations.contents.append(item)
                use = item.table if receiver else item.key
                info = assignment_info(nodes.TableConstructor(),
                                       [write, write.destinations, item, use], multiple=False)
                data = collect(info, False)
                self.assertEqual(bool(data.tables), receiver)
                self.assertEqual(bool(data.simple), not receiver)


class CrossBlockReadTests(unittest.TestCase):
    def make_branch(self, use):
        root = nodes.FunctionDefinition()
        start, body, end = (nodes.Block() for _ in range(3))
        root.statements.contents.extend([start, body, end])
        assign = nodes.Assignment()
        assign.destinations.contents.append(slot(2))
        call = nodes.FunctionCall()
        call.function = slot(1)
        assign.expressions.contents.append(call)
        start.contents.append(assign)
        start.warp = nodes.ConditionalWarp()
        start.warp.condition = slot(2)
        start.warp.true_target = body
        start.warp.false_target = end
        body.warp = nodes.UnconditionalWarp()
        body.warp.target = end
        body.warp.type = nodes.UnconditionalWarp.T_FLOW
        end.warp = nodes.EndWarp()
        if use:
            result = nodes.Return()
            result.returns.contents.append(slot(2))
            body.contents.append(result)
        return root, start, body, assign

    def test_preserve_call_result_across_branch_and_block_recheck(self):
        root, start, body, assign = self.make_branch(True)
        slotworks.eliminate_temporary(root, identify_slots=True)
        self.assertEqual(start.contents, [assign])
        self.assertIsInstance(start.warp.condition, nodes.Identifier)
        self.assertEqual(body.contents[0].returns.contents[0].slot, 2)
        slotworks.eliminate_temporary(start, ignore_ambiguous=False)
        self.assertEqual(start.contents, [assign])

    def test_single_local_use_still_inlines(self):
        root, start, _, _ = self.make_branch(False)
        slotworks.eliminate_temporary(root, identify_slots=True)
        self.assertFalse(start.contents)
        self.assertIsInstance(start.warp.condition, nodes.FunctionCall)

    def test_reassignment_in_successor_kills_previous_value(self):
        root, start, body, _ = self.make_branch(True)
        replacement = nodes.Assignment()
        replacement.destinations.contents.append(slot(2))
        replacement.expressions.contents.append(slot(4))
        body.contents.insert(0, replacement)
        slotworks.eliminate_temporary(root, identify_slots=True)
        self.assertFalse(start.contents)
        self.assertIsInstance(start.warp.condition, nodes.FunctionCall)

    def test_loop_definitions_are_not_reads(self):
        for warp in (nodes.NumericLoopWarp(), nodes.IteratorWarp()):
            with self.subTest(loop=type(warp)):
                root, start, body, _ = self.make_branch(False)
                warp.way_out = body.warp.target
                warp.body = body
                body.warp = warp
                if isinstance(warp, nodes.NumericLoopWarp):
                    warp.index = slot(2)
                else:
                    warp.variables.contents.append(slot(2))
                slotworks.eliminate_temporary(root, identify_slots=True)
                self.assertFalse(start.contents)


class ConstructorOrderTests(unittest.TestCase):
    def test_field_must_not_move_above_its_input(self):
        for intervening in (False, True):
            block = nodes.Block()
            store = nodes.Assignment()
            field = nodes.GetItem()
            field.table = slot(0)
            field.key = nodes.Constant()
            field.key.type = field.key.T_STRING
            field.key.value = 'id'
            store.destinations.contents.append(field)
            store.expressions.contents.append(slot(1))
            path = [block, store, store.destinations, field, field.table]
            info = assignment_info(nodes.TableConstructor(), path, multiple=False)
            block.contents.append(info.assignment)
            if intervening:
                block.contents.append(nodes.Assignment())
            block.contents.append(store)
            slotworks._eliminate_into_table_constructors([(info, info.references[1])])
            self.assertEqual(slotworks._is_invalidated(store), not intervening)

    def test_listener_cannot_use_table_before_construction(self):
        from ljd.ast.helpers import has_same_table
        call = nodes.FunctionCall()
        call.function = slot(4)
        call.arguments.contents.append(slot(0))
        self.assertTrue(has_same_table(call, slot(0)))
        self.assertFalse(has_same_table(call, slot(1)))

    def test_constructor_cursor_does_not_cross_blocks(self):
        first, second = nodes.Block(), nodes.Block()
        info = assignment_info(nodes.TableConstructor(), [slot(0)], multiple=False)
        first.contents.append(info.assignment)
        stores = []
        for block, key in [(first, 'first'), (second, 'second')]:
            store = nodes.Assignment()
            field = nodes.GetItem()
            field.table = slot(0)
            field.key = nodes.Constant()
            field.key.type = field.key.T_STRING
            field.key.value = key
            store.destinations.contents.append(field)
            store.expressions.contents.append(slot(1))
            block.contents.append(store)
            ref = slotworks.SlotReference()
            ref.identifier = field.table
            ref.path = [block, store, store.destinations, field, field.table]
            stores.append((info, ref))
        slotworks._eliminate_into_table_constructors(stores)
        self.assertTrue(slotworks._is_invalidated(first.contents[-1]))
        self.assertFalse(slotworks._is_invalidated(second.contents[-1]))


class MultipleResultTests(unittest.TestCase):
    def test_index_cannot_use_sibling_result_before_assignment(self):
        store = nodes.Assignment()
        info = assignment_info(nodes.FunctionCall(), [store, store.expressions, slot(0)])
        result, sibling = info.assignment.destinations.contents
        target = nodes.GetItem()
        target.table = slot(3)
        target.key = slot(1)
        slotworks._eliminate_mass_assignments([(result, info, store, target)])
        self.assertFalse(slotworks._is_invalidated(store))
        self.assertEqual(info.assignment.destinations.contents, [result, sibling])

    def test_inlining_one_nil_preserves_other_destinations(self):
        value = nodes.Primitive()
        value.type = value.T_NIL
        use = nodes.Assignment()
        use.expressions.contents.append(slot(0))
        info = assignment_info(value, [use, use.expressions, use.expressions.contents[0]])
        other = info.assignment.destinations.contents[1]
        slotworks._eliminate_simple_cases([(info, info.references[1], value)])
        self.assertFalse(slotworks._is_invalidated(info.assignment))
        self.assertEqual(info.assignment.destinations.contents, [other])
        self.assertIs(use.expressions.contents[0], value)
