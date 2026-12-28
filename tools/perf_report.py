#!/usr/bin/env python3
"""Table of the metered auto-races (tools/perf_race.sh): the last [power] block of each run's log. usage: perf_report.py <out dir> [run ...]"""
import re, sys
from pathlib import Path
root = Path(sys.argv[1])
runs = sys.argv[2:] or sorted(p.parent.name for p in root.glob('*/session.txt'))
for run in runs:
    if not (root / run / 'session.txt').exists():
        print(f'\n{run}: no log')
        continue
    t = (root / run / 'session.txt').read_text(errors='replace')
    rows = {}
    for m in re.finditer(r'\[power\] (.+?)\s+(\d+) frames: GPU ([\d.]+) ms, CPU ([\d.]+) ms, CPU energy ([\d.]+) mJ a frame; ([\d.]+) fps', t):
        rows[m[1]] = (int(m[2]), *map(float, m.groups()[2:]))
    st = re.findall(r'\[power\] state: (.*)', t)
    heat = re.findall(r'\[heat\] (.*?), battery', t)
    print(f'\n{run}: {st[0] if st else "no data"}\n  end: {st[-1].split(", fps")[0] if st else "-"}; heat: {"; ".join(heat) or "no change"}')
    base = rows.get('normal')
    for k, r in rows.items():
        d = f'   GPU {r[1]-base[1]:+.2f} ms ({100*(r[1]/base[1]-1):+.0f} %)  CPU {r[2]-base[2]:+.2f} ms' if base and k != 'normal' and base[1] else ''
        print(f'  {k:22s} n {r[0]:5d}  GPU {r[1]:6.2f} ms  CPU {r[2]:6.2f} ms  {r[3]:6.2f} mJ  {r[4]:5.1f} fps{d}')
