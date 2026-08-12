#!/usr/bin/env python3
"""Patch pyilt/evaluation.py to fix GPU device placement."""
import os, sys

BASE = "/run/media/amd/2493748E7D182707/Dingyq/NH_ILT_2"
fpath = os.path.join(BASE, "pyilt", "evaluation.py")

with open(fpath, 'r') as f:
    code = f.read()
original = code

# Fix Basic.run(): move target to mask's device before litho sim
old = ('    mask, target = _prepare(mask, target, self._thresh, scale)\n'
       '        with torch.no_grad():\n'
       '            printed_nom, printed_max, printed_min = self._litho(mask)')
new = ('    mask, target = _prepare(mask, target, self._thresh, scale)\n'
       '        target = target.to(mask.device)\n'
       '        with torch.no_grad():\n'
       '            printed_nom, printed_max, printed_min = self._litho(mask)')
if old in code:
    code = code.replace(old, new)
    print("Patched Basic.run()")

# Fix EPEChecker.run(): same fix
old2 = ('    def run(self, mask, target, scale=1):\n'
        '        """mask, target -> (epe_in, epe_out) violation counts."""\n'
        '        mask, target = _prepare(mask, target, self._thresh, scale)\n'
        '        with torch.no_grad():\n'
        '            printed_nom, _, _ = self._litho(mask)')
new2 = ('    def run(self, mask, target, scale=1):\n'
        '        """mask, target -> (epe_in, epe_out) violation counts."""\n'
        '        mask, target = _prepare(mask, target, self._thresh, scale)\n'
        '        target = target.to(mask.device)\n'
        '        with torch.no_grad():\n'
        '            printed_nom, _, _ = self._litho(mask)')
if old2 in code:
    code = code.replace(old2, new2)
    print("Patched EPEChecker.run()")

if code != original:
    with open(fpath, 'w') as f:
        f.write(code)
    print("Patch applied successfully.")
else:
    print("No changes needed (already patched or pattern not matched).")
