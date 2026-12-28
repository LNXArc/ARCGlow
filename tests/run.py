#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Runs every test in a process of its own, several at once: python3 tests/run.py [part of a name]"""
import concurrent.futures
import os
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def names(suite):
    for t in suite:
        yield from names(t) if isinstance(t, unittest.TestSuite) else [t.id()]


def run(name):
    start = time.monotonic()
    p = subprocess.run([sys.executable, "-m", "unittest", name], cwd=HERE, capture_output=True, text=True)
    return name, p.returncode, time.monotonic() - start, p.stderr


found = [n for n in names(unittest.defaultTestLoader.discover(HERE)) if not sys.argv[1:] or sys.argv[1] in n]
bad = 0
with concurrent.futures.ThreadPoolExecutor(6) as pool:         # they mostly wait, but some check timing
    for name, code, took, text in pool.map(run, sorted(found, key=lambda n: "Whole" not in n)):
        bad += code != 0
        if code or took > 12:
            print(f"{'FAILED' if code else 'ok'} {name} ({took:.0f} s)" + (f"\n{text}" if code else ""))
print(f"{len(found) - bad} of {len(found)} tests passed")
sys.exit(bool(bad))
