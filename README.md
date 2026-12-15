LuaJIT Raw-Bytecode Decompiler (LJD)
===

Based on [Dr-MTN/luajit-decompiler](https://github.com/Dr-MTN/luajit-decompiler)

__WARNING!__ This code is not finished or tested! There is not even
the slightest warranty that the resulting code is even close to the original.
Use the decompiled code at your own risk.

__SECOND WARNING!__ This is all a huge prototype. The "release" version
should be written in Lua itself, because it's cool to
decompile the decompiler — a great test too!


Requirements:
---

Python __3.7+__ from Python.org


How To Use:
---

Use helper functions in `tools.py`, e.g. `set_luajit_version`, `process_bytes`, `process_file`, `process_folder`.

Typical usage:
```python
from ljd.tools import set_luajit_version, process_file

# default version is 21, for LuaJIT-2.0.1
# set version to 20 for LuaJIT-2.0.0
set_luajit_version(20)

process_file('byte-code-path.lj', 'output-path.lua')
```


Why some temporary assignments are retained
---

LuaJIT can keep a value in one register across several basic blocks.
In stripped bytecode, LJD may identify the first read in the defining
block and record later reads only as candidate references. The old
inlining pass skipped those later reads when counting uses. It could
then move the expression into the first condition and delete the
assignment, leaving a later branch to read an unrelated or unset value.
The resulting Lua still compiled.

For example, in `commissioninfomediator.lua` the client stores the result
of `getName()` in register 2 before calling `getBody()`. Both comparisons
read register 2. Keeping the assignment preserves the call order and the
value used by the second branch.

```diff
+slot2 = slot1:getName()
 slot3 = slot1:getBody()
-if slot1:getName() == PlayerProxy.UPDATED then
+if slot2 == PlayerProxy.UPDATED then
     slot0.viewComponent:OnPlayerUpdate(slot3)
 elseif slot2 == GAME.HARVEST_RES_DONE then
```

In [slotworks.py](ljd/ast/slotworks.py), a single-destination assignment
with a local use is retained when a successor read has that assignment
as its only candidate. The decision survives later passes over the
defining block alone. Loop variable definitions do not count as reads.
The recheck also filters candidates without deleting entries during
iteration, so consecutive unrelated slots cannot slip through and
change a conditional expression.

This fix covers a specific pattern. References with multiple possible
definitions and multi-result assignments still need separate analysis.
Output may differ from earlier dumps even when both versions compile.
Run `python -m unittest test_slotworks` for the regression tests.


Licence:
---
Use [GPL licence](LICENSE).

Notification from [Dr-MTN/luajit-decompiler](https://github.com/Dr-MTN/luajit-decompiler):

> The original LJD (and Aussiemon's modifications) are distributed under the MIT licence, and a
> copy of this is included as `LICENSE-upstream`. However, all changes made by myself
> (Campbell "ZNixian" Suter) are licenced under the GNU General Public Licence, version 3 or any later
> version of your choice (a copy of which is available in the `LICENSE` file supplied with the source code).
> 
> I've chosen this license due to certain dynamics of the videogame modding scene for which these changes
> were made. If you have a use for this outside of games, and need a less restrictive licence, please let me know
> and I'll most likely be fine to relicence the project either to MIT or (preferrably) LGPL.
> 
> Also note that while this licence did not appear as my first modification to this project, I did not
> distribute the source before making this change, and never offered those changes under the original licence
> (even if the licence file supplied in those revisions was the original one).

Recovering captured variables in stripped functions
---

The client strips local variable names but keeps each closure's binding
descriptors. A child can capture a register in its parent or inherit one
of the parent's own upvalues. The same upvalue number can refer to
different values at different nesting levels.

In `activitymallopcommand.lua`, the request callback uses the activity
proxy and ID again after the initial lookup. Counting only explicit
register reads allowed the optimizer to inline both into the lookup.
The callback still contained `uv0:getActivityById(uv1)`. Those undeclared
names compiled as globals. The completion and settlement handlers also
wrote the new level through an upvalue, so the subsequent comparison
could miss a level change.

[The closure pass](ljd/ast/closures.py) protects captured definitions
before temporary elimination. After control flow is reconstructed, it
binds reads and writes to the same lexical variable. A synthesized name
such as `slot4_1` means register 4 in the function at nesting depth 1.
Another suffix distinguishes a later capture after the register closes.
These names describe bytecode locations. Original source names are lost.

The expression pass also carries use information across short-circuit
merges. In the shop branch of `activityoperationcommand.lua`, the
quantity `arg2 or 1` is needed for both resource costs and capacity
checks. Inlining it only at the first use left a stale register read.

Run `python -m unittest test_closures test_slotworks` to check the
binding and inlining rules. Stripped control flow can still make local
lifetimes ambiguous, particularly around jumps and reused registers.
A successful syntax check alone cannot establish runtime equivalence.

A callback can also run a second instance of itself before the first
one finishes. The two calls must not share ordinary temporary variables.
For example, the mall callback keeps the previous level in a register
while a nested command updates the new one. Surviving temporary writes
in functions with captures are declared local to each invocation.

When reducing branches, preserve assignments that feed later blocks.
For example, the record-breaking path in `rpsgamelayer.lua` both saves
the new score and sends it to the result screen. Inlining the score
only into the save call leaves the screen showing the previous record.
Likewise, a table field computed by a branch in `storehousescene.lua`
must wait until the branch has selected the default or custom filter.
Moving that store into an earlier constructor can read an uninitialized
register. Multiple return values also need their original assignment
when a later table index depends on another result of the same call.

### Evaluation order and shared defaults

A single use does not always make inlining safe. In the island scene
context, the getter reads a flag, resets it to true, then returns its
old value. Keep the read before the write. Calls made before an
`and` or `or` test must also run when the right operand is skipped.

When a register holds the result of `condition and value or fallback`,
both failed tests reach the same fallback. Reconstruct the shared
branch before simplifying the individual tests. This preserves the
vertical direction in the Ryza minigame and the challenge page effect
in the world boss scene. A later conditional override must also keep
the initial default on paths that skip the override.

A loop increment may also feed a local break condition. Inlining
`i = i + step` into that condition alone leaves the cursor unchanged
on the next iteration. In `utf8.count`, a match before the end of
the string would then repeat indefinitely.
