# SPDX-License-Identifier: GPL-2.0-or-later
"""Runs one driver written by an AI, in a process of its own.

This process never touches hardware. It can't open files or connections or start programs; all it can do
is ask ArcGlow, through a pipe, to send something to the one device that was picked. See aidriver.py.
"""
import ast
import builtins
import json
import math
import re
import resource
import struct
import sys

MODULES = {"math": math, "struct": struct}
BUILTINS = ("abs all any bool bytearray bytes chr dict divmod enumerate filter float frozenset hex int isinstance iter len "
            "list map max min next ord pow range repr reversed round set slice sorted str sum tuple zip True False None "
            "Exception ArithmeticError AssertionError IndexError KeyError LookupError OSError OverflowError RuntimeError "
            "StopIteration TypeError ValueError ZeroDivisionError __build_class__").split()
HIDDEN = re.compile(r"_|(gi|cr|ag|tb|f|co|func)_|(format|format_map|mro)$")       # ways out of a restricted program
MAX_CODE = 200_000


def check(code):
    """Raises ValueError when the driver uses anything it doesn't need for its work."""
    if len(code) > MAX_CODE:
        raise ValueError("the driver is too long")
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
        raise ValueError(f"not valid Python: {e}") from None
    for node in ast.walk(tree):
        where = f"line {getattr(node, 'lineno', '?')}: "
        if isinstance(node, ast.ImportFrom) or isinstance(node, ast.Import) and any(a.name not in MODULES for a in node.names):
            raise ValueError(where + "only 'import math' and 'import struct' are allowed")
        if isinstance(node, ast.Attribute) and HIDDEN.match(node.attr):
            raise ValueError(where + f".{node.attr} is not allowed")
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise ValueError(where + f"{node.id} is not allowed")
        if isinstance(node, (ast.AsyncFunctionDef, ast.Await, ast.AsyncFor, ast.AsyncWith)):
            raise ValueError(where + "async code is not allowed")
        if isinstance(node, ast.Match):                      # its patterns can read hidden attributes
            raise ValueError(where + "match is not allowed, use if")
    defined = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    missing = {"start", "show", "stop"} - defined
    if missing:
        raise ValueError("missing function: " + ", ".join(sorted(missing)))


def importer(name, *_args, **_kw):
    if name not in MODULES:
        raise ImportError(f"{name} is not available")
    return MODULES[name]


def lock():
    limits = [(resource.RLIMIT_AS, 512 << 20), (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_CORE, 0),
              (resource.RLIMIT_NPROC, 0), (resource.RLIMIT_NOFILE, 0)]     # the last one: no new files or connections
    for what, value in limits:
        resource.setrlimit(what, (value, value))


class Pipe:
    def __init__(self):
        self.i, self.o = sys.stdin.buffer, sys.stdout.buffer

    def send(self, **message):
        self.o.write(json.dumps(message).encode() + b"\n")
        self.o.flush()

    def receive(self):
        line = self.i.readline()
        if not line:
            raise SystemExit
        return json.loads(line)


class Io:
    """What a driver gets to reach its device."""
    __slots__ = ("write", "send_feature", "get_feature", "read", "sleep")

    def __init__(self, pipe):
        def ask(op, **args):
            pipe.send(op=op, **args)
            reply = pipe.receive()
            if "error" in reply:
                raise OSError(reply["error"])
            return bytes.fromhex(reply.get("data", ""))
        self.write = lambda data: ask("write", data=bytes(data).hex()) and None
        self.send_feature = lambda data: ask("send_feature", data=bytes(data).hex()) and None
        self.get_feature = lambda report_id, size: ask("get_feature", report=int(report_id), size=int(size))
        self.read = lambda size=64, timeout=0.2: ask("read", size=int(size), timeout=float(timeout))
        self.sleep = lambda seconds: ask("sleep", seconds=float(seconds)) and None


def describe(error):
    line, tb = None, error.__traceback__
    while tb:
        if tb.tb_frame.f_code.co_filename == "driver":
            line = tb.tb_lineno
        tb = tb.tb_next
    return f"{type(error).__name__}: {error}" + (f" (line {line})" if line else "")


def main():
    pipe = Pipe()
    code = pipe.receive()["code"]
    scope = {"__builtins__": {**{n: getattr(builtins, n) for n in BUILTINS}, "__import__": importer}, "__name__": "driver"}
    io = Io(pipe)
    lock()
    try:
        check(code)
        exec(compile(code, "driver", "exec"), scope)
        about = {k: scope.get(k) for k in ("ZONES", "INTERFACE", "FPS", "REFRESH")}
        json.dumps(about)
        pipe.send(done=about)
    except Exception as e:
        pipe.send(failed=describe(e))
        return
    while True:
        job = pipe.receive()
        try:
            if job["call"] == "show":
                raw = {z: bytes.fromhex(h) for z, h in job["colors"].items()}
                scope["show"](io, {z: [tuple(b[i:i + 3]) for i in range(0, len(b), 3)] for z, b in raw.items()})
            else:
                scope[job["call"]](io)
            pipe.send(done=None)
        except Exception as e:
            pipe.send(failed=describe(e))


if __name__ == "__main__":
    main()
