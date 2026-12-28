# SPDX-License-Identifier: GPL-2.0-or-later
"""Background service with a private JSON-lines socket."""
import json
import logging
import os
import signal
import socket
import socketserver
import threading

from . import __version__, config
from .engine import Engine

log = logging.getLogger("arcglow")


def socket_path():
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "arcglow.sock")


def handle(engine, req):
    cmd = req.get("cmd")
    if cmd == "state":
        return engine.state()
    if cmd == "live":
        return engine.live()
    if cmd == "patch":
        engine.patch(req["patch"])
    elif cmd == "preview":
        return {"jpeg": engine.screen.preview()}
    elif cmd == "identify":
        engine.identify(req["zone"], req.get("fan"))
    elif cmd == "rescan":
        engine.rescan()
    elif cmd == "save_profile":
        config.save_profile(req["name"], engine.config)
    elif cmd == "load_profile":
        engine.apply(config.load_profile(req["name"], engine.config))
    elif cmd == "delete_profile":
        config.delete_profile(req["name"])
    elif cmd == "ai_try":
        engine.ai_try(req["name"], req["code"])
    elif cmd == "ai_trial":
        return engine.ai_trial()
    elif cmd == "ai_end":
        engine.ai_end()
    elif cmd == "ai_keep":
        engine.ai_keep(req["by"])
    elif cmd == "ai_remove":
        engine.ai_remove(req["key"])
    elif cmd == "ai_code":
        return {"code": engine.ai_code(req["key"])}
    else:
        raise ValueError(f"unknown command {cmd!r}")
    return {}


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        for line in self.rfile:
            try:
                reply = {"ok": True, **handle(self.server.engine, json.loads(line))}
            except Exception as e:
                log.debug("request failed", exc_info=True)
                reply = {"ok": False, "error": str(e) or type(e).__name__}
            try:
                self.wfile.write(json.dumps(reply).encode() + b"\n")
            except OSError:
                return


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path, engine):
        self.engine = engine
        if os.path.exists(path):
            probe = socket.socket(socket.AF_UNIX)
            try:
                probe.connect(path)
            except OSError:
                os.unlink(path)          # left over from a crash
            else:
                raise SystemExit("ArcGlow is already running.")
            finally:
                probe.close()
        old = os.umask(0o177)
        try:
            super().__init__(path, _Handler)
        finally:
            os.umask(old)


class Client:
    def __init__(self, path=None, timeout=5):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(timeout)
        self.sock.connect(path or socket_path())
        self.file = self.sock.makefile("rwb")
        self.lock = threading.Lock()

    def call(self, cmd, **args):
        with self.lock:
            self.file.write(json.dumps({"cmd": cmd, **args}).encode() + b"\n")
            self.file.flush()
            line = self.file.readline()
        if not line:
            raise ConnectionError("the ArcGlow service stopped")
        reply = json.loads(line)
        if not reply.pop("ok"):
            raise ValueError(reply["error"])
        return reply

    def close(self):
        self.file.close()
        self.sock.close()


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    path = socket_path()
    engine = Engine()
    server = Server(path, engine)
    log.info("ArcGlow %s", __version__)
    engine.start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    done = threading.Event()
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: done.set())
    done.wait()
    server.shutdown()
    engine.stop()
    os.unlink(path)
