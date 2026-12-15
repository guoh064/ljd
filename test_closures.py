import struct
import unittest

from ljd import tools


def proto(args, registers, instructions, refs=(), children=()):
    """Small stripped LuaJIT 2.1 prototypes. All counts fit in one byte."""
    data = bytes([int(bool(children)), args, registers, len(refs),
                  len(children), 0, len(instructions)])
    data += b''.join(struct.pack('<BBH', *op) for op in instructions)
    data += b''.join(struct.pack('<H', ref) for ref in refs)
    data += bytes(len(children))
    assert len(data) < 128
    return b''.join(children) + bytes([len(data)]) + data


def render(root):
    return tools.process_bytes(b'\x1bLJ\x02\x02' + root + b'\0')


KSHORT, UGET, USETV, FNEW, UCLO, RET1 = 41, 45, 46, 51, 50, 76


class TestClosures(unittest.TestCase):
    def test_captured_value_survives_close_and_return(self):
        child = proto(0, 1, [(UGET, 0, 0), (RET1, 0, 2)], [0xc000])
        root = proto(0, 2, [(KSHORT, 0, 7), (FNEW, 1, 0),
                            (UCLO, 0, 32768), (RET1, 0, 2)], children=[child])
        lua = render(root)
        self.assertIn('slot0_0', lua.splitlines()[0].removeprefix('local ').split(', '))
        self.assertIn('slot0_0 = 7', lua)
        self.assertEqual(lua.count('return slot0_0'), 2)

    def test_inherited_reference_and_shadowed_argument(self):
        inner = proto(1, 2, [(UGET, 1, 0), (RET1, 1, 2)], [0])
        middle = proto(1, 2, [(FNEW, 1, 0), (RET1, 1, 2)], [0xc000], [inner])
        root = proto(0, 1, [(FNEW, 0, 0), (RET1, 0, 2)], children=[middle])
        lua = render(root)
        self.assertIn('return slot0_0', lua)
        self.assertNotIn('uv0', lua)

    def test_mutable_upvalue_write(self):
        child = proto(1, 1, [(USETV, 0, 0), (RET1, 0, 2)], [0x8000])
        root = proto(0, 2, [(KSHORT, 0, 3), (FNEW, 1, 0),
                            (UCLO, 0, 32768), (RET1, 0, 2)], children=[child])
        self.assertIn('slot0_0 = slot0', render(root))

    def test_capture_is_an_extra_read_after_move(self):
        child = proto(0, 1, [(UGET, 0, 0), (RET1, 0, 2)], [0xc000])
        root = proto(0, 3, [(KSHORT, 0, 7), (18, 1, 0), (FNEW, 2, 0),
                            (UCLO, 0, 32768), (RET1, 1, 2)], children=[child])
        lua = render(root)
        self.assertIn('slot0_0 = 7', lua)
        self.assertEqual(lua.count('return slot0_0'), 2)

    def test_reusing_register_after_close_creates_another_local(self):
        child = proto(0, 1, [(UGET, 0, 0), (RET1, 0, 2)], [0xc000])
        root = proto(0, 3, [(KSHORT, 0, 7), (FNEW, 1, 1), (UCLO, 0, 32768),
                            (KSHORT, 0, 9), (FNEW, 2, 0), (UCLO, 0, 32768),
                            (RET1, 0, 2)], children=[child, child])
        lua = render(root)
        self.assertIn('slot0_0 = 7', lua)
        self.assertIn('slot0_0_1 = 9', lua)
        self.assertIn('return slot0_0\n', lua)
        self.assertIn('return slot0_0_1\n', lua)

    def test_loop_header_does_not_declare_a_later_assignment(self):
        from ljd.ast import closures, nodes
        from test_method_calls import slot
        root = nodes.FunctionDefinition()
        root._bindings = {3: [(0, 20)]}
        loop = nodes.NumericFor()
        loop.variable = slot(3)
        loop.variable._addr = 5
        assignment = nodes.Assignment()
        assignment.destinations.contents.append(slot(3))
        root.statements.contents.extend([loop, assignment])
        closures.bind(root)
        self.assertEqual(root.statements._capture_names, ['slot3_0'])
        self.assertEqual(loop.variable.name, 'slot3_0')

    def test_reentrant_callback_keeps_uncaptured_temporaries_local(self):
        from ljd.ast import closures, nodes
        from test_method_calls import slot
        root = nodes.FunctionDefinition()
        root._bindings = {3: [(0, 20)]}
        for index in (2, 3):
            assignment = nodes.Assignment()
            assignment.destinations.contents.append(slot(index))
            root.statements.contents.append(assignment)
        closures.bind(root)
        self.assertEqual(root.statements._capture_names, ['slot2', 'slot3_0'])

    def test_early_return_does_not_rename_reads_on_continuing_path(self):
        from ljd.ast import closures, nodes
        from test_method_calls import slot
        root = nodes.FunctionDefinition()
        root._bindings = {4: [(0, 20)]}
        write, read = slot(4), slot(4)
        write._addr, write.id = 4, 30
        read._addr, read._ids = 25, [30]
        assignment = nodes.Assignment()
        assignment.destinations.contents.append(write)
        ret = nodes.Return()
        ret.returns.contents.append(read)
        root.statements.contents.extend([assignment, ret])
        closures.bind(root)
        self.assertEqual(write.name, 'slot4_0')
        self.assertEqual(read.name, write.name)

    def test_return_keeps_both_reaching_definitions(self):
        # local v = lookup()
        # if v == nil then v = fallback() end
        # return v
        call, isnep, jump = 66, 11, 88
        root = proto(2, 3, [(18, 2, 0), (call, 2, 513),
                            (isnep, 2, 0), (jump, 3, 32770),
                            (18, 2, 1), (call, 2, 513), (RET1, 2, 2)])
        lua = render(root)
        self.assertIn('slot2 = slot0()', lua)
        self.assertIn('slot2 = slot1()', lua)
        self.assertIn('return slot2', lua)

    def test_loop_body_uses_header_binding_after_early_close(self):
        from ljd.ast import closures, nodes
        from test_method_calls import slot
        root = nodes.FunctionDefinition()
        root._bindings = {7: [(0, 20)]}
        loop = nodes.NumericFor()
        loop.variable = slot(7)
        loop.variable._addr = 19
        read = slot(7)
        read._addr = 25
        result = nodes.Return()
        result.returns.contents.append(read)
        loop.statements.contents.append(result)
        root.statements.contents.append(loop)
        closures.bind(root)
        self.assertEqual(read.name, 'slot7_0')
        self.assertEqual(read.name, loop.variable.name)

    def test_field_read_precedes_reset(self):
        # local old = t[k]; t[k] = 1; return old
        tgetv, tsetv = 56, 60
        lua = render(proto(2, 4, [(tgetv, 2, 256), (KSHORT, 3, 1),
                                   (tsetv, 3, 256), (RET1, 2, 2)]))
        self.assertLess(lua.index('slot2 = slot1[slot0]'), lua.index('slot1[slot0] = 1'))
        self.assertIn('return slot2', lua)

    def test_merged_default_survives_conditional_override(self):
        # local x = a or b; if x == c then x = 5 end; return x
        mov, ist, isnev, jmp = 18, 14, 5, 88
        lua = render(proto(3, 4, [(mov, 3, 0), (ist, 0, 3), (jmp, 4, 32769),
                                   (mov, 3, 1), (isnev, 3, 2), (jmp, 4, 32769),
                                   (KSHORT, 3, 5), (RET1, 3, 2)]))
        self.assertIn('slot3 = slot0 or slot1', lua)
        self.assertIn('if slot3 == slot2 then', lua)
        self.assertIn('return slot3', lua)

    def test_eager_call_stays_outside_short_circuit(self):
        # local value = f(); return condition and value
        mov, call, isf, jmp = 18, 66, 15, 88
        lua = render(proto(2, 4, [(mov, 2, 0), (call, 2, 513), (isf, 0, 1),
                                   (jmp, 3, 32769), (mov, 1, 2), (RET1, 1, 2)]))
        self.assertIn('slot2 = slot0()', lua)
        self.assertIn('return slot1 and slot2', lua)

    def test_short_circuit_fallback_with_reused_result(self):
        # Read the result twice to prevent the temporary from disappearing.
        mov, istc, ist, isf, jmp, addvv, ret = 18, 12, 14, 15, 88, 32, 74
        tail = [(addvv, 4, 771), (ret, 3, 3)]
        start = [(isf, 0, 0), (jmp, 3, 32771), (mov, 3, 1), (ist, 0, 3)]
        simple = start + [(jmp, 4, 32769), (mov, 3, 2)]
        nested = start + [(jmp, 4, 32773), (isf, 0, 2), (jmp, 3, 32770),
                          (KSHORT, 3, 5), (jmp, 4, 32769), (KSHORT, 3, 6)]
        shared = [(istc, 3, 0), (jmp, 3, 32772), (mov, 3, 1), (isf, 0, 3),
                  (jmp, 4, 32769), (mov, 3, 2)]
        for code, expected in [(simple, 'slot3 = slot3 or slot2'),
                               (nested, 'slot3 = slot3 or slot2 and 5 or 6'),
                               (shared, 'slot3 = slot0 or slot1 and slot2')]:
            with self.subTest(expected=expected):
                lua = render(proto(3, 5, code + tail))
                self.assertIn(expected, lua)
                self.assertIn('return slot3, slot3 + slot3', lua)

    def test_table_keys_evaluated_before_short_circuit(self):
        # local t = {[k] = v}; return test and t[test]
        tnew, tsetv, isfc, jmp, tgetv = 52, 60, 13, 88, 56
        lua = render(proto(3, 5, [(tnew, 3, 0), (tsetv, 1, 770),
                                   (isfc, 4, 0), (jmp, 4, 32769),
                                   (tgetv, 4, 768), (RET1, 4, 2)]))
        self.assertIn('local slot3', lua)
        self.assertLess(lua.index('[slot2] = slot1'), lua.index('return slot0 and slot3[slot0]'))

    def test_calls_precede_stores_in_original_order(self):
        # local a, b = f(), g(); t[1] = b; t[2] = a
        mov, call, tsetb, ret0 = 18, 66, 62, 75
        lua = render(proto(3, 5, [(mov, 3, 0), (call, 3, 513), (mov, 4, 1),
                                   (call, 4, 513), (tsetb, 4, 513),
                                   (tsetb, 3, 514), (ret0, 0, 1)]))
        self.assertLess(lua.index('slot3 = slot0()'), lua.index('slot2[1] = slot1()'))
        self.assertIn('slot2[2] = slot3', lua)

    def test_loop_increment_is_not_consumed_by_break_condition(self):
        # The taken branch increments i, then uses i in a break test.
        # The back edge must observe that increment on the next iteration.
        isf, jmp, loop, addvv, length, isge, mov, call = 15, 88, 85, 32, 21, 1, 18, 66
        lua = render(proto(2, 5, [
            (KSHORT, 2, 1), (isf, 0, 2), (jmp, 3, 32782), (loop, 3, 32781),
            (isf, 0, 1), (jmp, 3, 32774), (addvv, 2, 513), (length, 3, 0),
            (isge, 3, 2), (jmp, 3, 32759), (jmp, 3, 32774), (jmp, 3, 32757),
            (mov, 3, 0), (mov, 4, 2), (call, 3, 514), (mov, 2, 3),
            (jmp, 3, 32752), (RET1, 0, 2)]))
        self.assertLess(lua.index('slot2 = slot2 + slot1'), lua.index('if slot2 > #slot0'))
