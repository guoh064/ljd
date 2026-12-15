"""Recover lexical references from stripped LuaJIT FNEW descriptors."""
from ljd.ast import nodes, traverse

LOCAL = 0x8000
IMMUTABLE = 0x4000
INDEX = 0x3fff


def _short_circuit_arm(info, writers):
    # In "condition and x or fallback", the shared fallback block is
    # reached from both tests. Keep the merged result, but allow x to
    # become the second test or the expression pass loses the else arm.
    if len(writers) != 2 or len(info.references) != 2:
        return False
    ref = info.references[1]
    branch = next((n for n in reversed(ref.path) if isinstance(n, nodes.ConditionalWarp)), None)
    if (not branch or not isinstance(branch.condition, nodes.UnaryOperator)
            or branch.condition.type != nodes.UnaryOperator.T_NOT):
        return False
    if branch.condition.operand is not ref.identifier:
        return False
    fallback = branch.true_target
    return (fallback.warpins_count > 1 and len(fallback.contents) == 1
            and isinstance(fallback.warp, nodes.UnconditionalWarp)
            and fallback.warp.target is branch.false_target
            and any(other.assignment is fallback.contents[0] for other in writers))


def protect(state, child, reaching):
    parent = state.function
    pc = child._creation_pc
    for ref in child._upvalues or ():
        if not ref & LOCAL:
            continue
        slot = ref & INDEX
        # The body of a loop is visited before its back edge is known.
        # Keep the preceding definition when no predecessor is available.
        writers = reaching(slot)
        if not writers and slot in state.last_write:
            writers = [state.last_write[slot]]
        start = next((addr + 1 for addr, base in reversed(parent._closes)
                      if addr < pc and base <= slot), 0)
        for info in writers or ():
            assignment = info.assignment
            if isinstance(assignment, nodes.Assignment) and not _short_circuit_arm(info, writers):
                assignment._captured = True
                info.references[0].identifier._captured = True
                start = min(start, getattr(assignment, '_addr', 0))
        end = next((addr for addr, base in parent._closes if addr >= pc and base <= slot),
                   parent._instructions_count)
        if slot < len(parent.arguments.contents):
            start, end = 0, parent._instructions_count
        # Recursive functions capture their own destination in FNEW. Later
        # writes can also be observed through a mutable shared upvalue.
        state.open_captures[slot] = pc if ref & IMMUTABLE else end
        ranges = parent._bindings.setdefault(slot, [])
        if ranges and ranges[-1][1] >= start:
            start = min(start, ranges.pop()[0])
        ranges.append((start, end))


class _Scope:
    def __init__(self, function, depth, parent):
        self.function = function
        self.depth = depth
        self.upvalues = []
        self.declarations = {}
        self.blocks = []
        self.loop_names = {}
        self.loop_bindings = {}
        self.locations = {}
        self.temporaries = set()
        self.parameters = {arg.slot for arg in function.arguments.contents
                           if isinstance(arg, nodes.Identifier)}
        if parent:
            for ref in function._upvalues or ():
                if ref & LOCAL:
                    name = parent.resolve(ref & INDEX, function._creation_pc)
                else:
                    name = parent.upvalues[ref] if ref < len(parent.upvalues) else None
                self.upvalues.append(name)

    def resolve(self, slot, pc, *, declare=True):
        for block in reversed(self.blocks):
            if (block, slot) in self.loop_bindings:
                return self.loop_bindings[block, slot]
        for index, (start, end) in enumerate(self.function._bindings.get(slot, ())):
            if start <= pc <= end:
                name = f'slot{slot}_{self.depth}'
                if index:
                    name += f'_{index}'
                if not declare or self.loop_names.get(name) in self.blocks:
                    return name
                if not (start == 0 and slot in self.parameters):
                    # A declaration must enclose both the assignment and all
                    # capturing functions. Keep loop locals inside the loop.
                    common = self.declarations.setdefault(name, self.blocks.copy())
                    while common and common[-1] not in self.blocks:
                        common.pop()
                return name


class _Binder(traverse.Visitor):
    def __init__(self):
        self.stack = []

    def visit_function_definition(self, node):
        parent = self.stack[-1] if self.stack else None
        self.stack.append(_Scope(node, len(self.stack), parent))

    def leave_function_definition(self, node):
        scope = self.stack.pop()
        # A callback can re-enter this function while the caller still
        # needs an ordinary temporary, such as the pre-upgrade level.
        # Keep surviving writes private to each invocation.
        if scope.temporaries:
            node.statements._capture_names = [
                f'slot{slot}' for slot in sorted(scope.temporaries)]
        for name, blocks in scope.declarations.items():
            block = blocks[-1] if blocks else node.statements
            if not hasattr(block, '_capture_names'):
                block._capture_names = []
            block._capture_names.append(name)

    def leave_assignment(self, node):
        scope = self.stack[-1]
        # An ordering barrier can create a temporary even in a function
        # without captures. Keep the saved value private to this invocation.
        if not (scope.upvalues or scope.function._bindings or getattr(node, '_used_in_successor', False)):
            return
        for dst in node.destinations.contents:
            if (isinstance(dst, nodes.Identifier) and dst.type == dst.T_SLOT
                    and dst.slot >= 0 and dst.slot not in scope.parameters):
                scope.temporaries.add(dst.slot)

    def visit_statements_list(self, node):
        self.stack[-1].blocks.append(node)

    def leave_statements_list(self, node):
        self.stack[-1].blocks.pop()

    def _loop_index(self, node, body):
        scope = self.stack[-1]
        pc = getattr(node, '_addr', 0)
        # The numeric loop's register is defined at FORL, immediately
        # after UCLO. Its lexical declaration is the for header.
        name = (scope.resolve(node.slot, pc - 1, declare=False)
                or scope.resolve(node.slot, pc, declare=False))
        if name:
            scope.loop_names[name] = body
            scope.loop_bindings[body, node.slot] = name
            node.type = node.T_LOCAL
            node.name = name

    def visit_numeric_for(self, node):
        self._loop_index(node.variable, node.statements)

    def visit_iterator_for(self, node):
        for variable in node.identifiers.contents:
            self._loop_index(variable, node.statements)

    def visit_identifier(self, node):
        scope = self.stack[-1]
        if node.type == node.T_UPVALUE and node.slot < len(scope.upvalues):
            node.name = scope.upvalues[node.slot]
        elif node.type == node.T_SLOT:
            pc = getattr(node, '_addr', 0)
            # A UCLO on an early return does not end the lifetime on
            # the continuing path. Prefer the known reaching definition.
            ids = getattr(node, '_ids', ()) if node.id == -1 else (node.id,)
            if len(ids) == 1:
                pc = scope.locations.setdefault((node.slot, ids[0]), pc)
            elif ids:
                sources = {scope.locations.get((node.slot, i)) for i in ids}
                if None not in sources:
                    for start, end in scope.function._bindings.get(node.slot, ()):
                        if start <= min(sources) and max(sources) <= end:
                            pc = min(sources)
                            break
            name = scope.resolve(node.slot, pc)
            if name:
                node.name = name
                node.type = node.T_LOCAL


def bind(ast):
    traverse.traverse(_Binder(), ast)
