"""The MCP server agy talks to, reached through mcp_shim.py over localhost.

agy starts the shim (from mcp_config.json); the shim connects here and
relays agy's MCP JSON-RPC. This side answers initialize/tools/list itself
and hands every tools/call to a callback that answers it later, possibly
minutes later: that is the suspended turn (see client.py).
"""
from __future__ import annotations

import json
import logging
import secrets
import socket
import threading
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)


class McpConnection:
    """One shim connection (agy may restart its server; each gets one)."""

    def __init__(self, sock: socket.socket, bridge: "McpBridge"):
        self.sock = sock
        self.bridge = bridge
        self.lock = threading.Lock()
        self.closed = False

    def send(self, msg: dict) -> bool:
        data = (json.dumps(msg) + "\n").encode("utf-8")
        with self.lock:
            if self.closed:
                return False
            try:
                self.sock.sendall(data)
                return True
            except OSError:
                self.closed = True
                return False

    def reply(self, msg_id: Any, result: dict) -> bool:
        return self.send({"jsonrpc": "2.0", "id": msg_id, "result": result})

    def error(self, msg_id: Any, code: int, message: str) -> bool:
        return self.send({"jsonrpc": "2.0", "id": msg_id,
                          "error": {"code": code, "message": message}})

    def close(self) -> None:
        with self.lock:
            self.closed = True
        _shut(self.sock)


def _shut(sock: socket.socket) -> None:
    """Close a socket another thread may be blocked on. On Linux close()
    alone does not wake a blocked accept() or recv(), and a listening
    socket then keeps listening; shutdown() does. Elsewhere shutdown() of
    a listening socket fails and close() does the waking."""
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


class McpBridge:
    """Localhost MCP server. `list_tools()` returns the MCP tool specs to
    offer; `on_call(conn, msg_id, name, arguments, meta)` must eventually
    answer through `conn.reply`; `on_cancel(conn, request_id)` hears agy's
    notifications/cancelled."""

    def __init__(self, list_tools: Callable[[], list[dict]],
                 on_call: Callable[..., None],
                 on_cancel: Callable[[McpConnection, Any], None],
                 wire_log: Callable[[str, dict], None] | None = None):
        self.list_tools = list_tools
        self.on_call = on_call
        self.on_cancel = on_cancel
        self.wire_log = wire_log or (lambda d, m: None)
        self.token = secrets.token_hex(16)
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.connections: list[McpConnection] = []
        self.conn_lock = threading.Lock()
        self.connected = threading.Event()
        self.list_cond = threading.Condition()
        self.list_count = 0           # tools/list requests answered
        self._stopped = False
        threading.Thread(target=self._accept_loop, name="hagy-bridge-accept", daemon=True).start()

    def _accept_loop(self) -> None:
        while not self._stopped:
            try:
                sock, _ = self.server.accept()
            except OSError:
                return
            if self._stopped:
                _shut(sock)
                return
            threading.Thread(target=self._serve, args=(sock,), name="hagy-bridge-conn",
                             daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        try:
            first = self._read_token(sock)
            if not secrets.compare_digest(first, self.token):
                logger.warning("hermes-agy bridge: connection with a wrong token refused")
                sock.close()
                return
            sock.settimeout(None)
        except OSError:
            sock.close()
            return
        f = sock.makefile("r", encoding="utf-8", errors="replace", newline="\n")
        conn = McpConnection(sock, self)
        with self.conn_lock:
            self.connections.append(conn)
        self.connected.set()
        try:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    logger.warning("hermes-agy bridge: non-JSON line %r", line[:120])
                    continue
                if not isinstance(msg, dict):
                    logger.warning("hermes-agy bridge: JSON that is not a message %r", line[:120])
                    continue
                self.wire_log("mcp<<", msg)
                try:
                    self._handle(conn, msg)
                except Exception:      # one bad message must not end the connection
                    logger.exception("hermes-agy bridge: handling %r failed", line[:120])
        except OSError:
            pass
        finally:
            conn.close()
            with self.conn_lock:
                if conn in self.connections:
                    self.connections.remove(conn)

    @staticmethod
    def _read_token(sock: socket.socket, limit: int = 128, wait_s: float = 10.0) -> str:
        """The first line of a new connection, before it is trusted: at most
        `limit` bytes and `wait_s` seconds in total."""
        deadline = time.monotonic() + wait_s
        buf = bytearray()
        while len(buf) <= limit:
            left = deadline - time.monotonic()
            if left <= 0:
                return ""
            sock.settimeout(left)
            b = sock.recv(1)
            if not b:
                return ""
            if b == b"\n":
                return buf.decode("ascii", "replace").strip()
            buf += b
        return ""

    def _handle(self, conn: McpConnection, msg: dict) -> None:
        method, msg_id = msg.get("method"), msg.get("id")
        params = msg.get("params") or {}
        if msg_id is None:
            if method == "notifications/cancelled":
                self.on_cancel(conn, params.get("requestId"))
            return
        if method == "initialize":
            conn.reply(msg_id, {
                "protocolVersion": params.get("protocolVersion") or "2025-06-18",
                "capabilities": {"tools": {"listChanged": True}},
                "serverInfo": {"name": "hermes-agy", "version": "0.1.0"}})
        elif method == "tools/list":
            conn.reply(msg_id, {"tools": self.list_tools()})
            with self.list_cond:
                self.list_count += 1
                self.list_cond.notify_all()
        elif method == "tools/call":
            try:
                self.on_call(conn, msg_id, params.get("name") or "",
                             params.get("arguments") or {}, params.get("_meta") or {})
            except Exception as e:     # never leave agy waiting on a crashed handler
                logger.exception("hermes-agy bridge: tools/call handler failed")
                conn.reply(msg_id, {"content": [{"type": "text", "text": f"hermes-agy: {e}"}],
                                    "isError": True})
        elif method == "ping":
            conn.reply(msg_id, {})
        else:
            conn.error(msg_id, -32601, f"method {method} not supported")

    def notify_tools_changed(self, wait_s: float = 5.0) -> bool:
        """Tell agy the list changed and wait for it to fetch the new one,
        so the next prompt already sees it. False if it did not re-list."""
        with self.conn_lock:
            conns = list(self.connections)
        with self.list_cond:
            before = self.list_count
        sent = False
        for conn in conns:
            sent |= conn.send({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        if not sent:
            return False
        with self.list_cond:
            return self.list_cond.wait_for(lambda: self.list_count > before, timeout=wait_s)

    def wait_listed(self, timeout: float) -> bool:
        """Wait for agy's first tools/list."""
        with self.list_cond:
            return self.list_cond.wait_for(lambda: self.list_count > 0, timeout=timeout)

    def close(self) -> None:
        self._stopped = True
        _shut(self.server)
        with self.conn_lock:
            conns, self.connections = list(self.connections), []
        for conn in conns:
            conn.close()
