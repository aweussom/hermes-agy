"""stdio <-> TCP relay that agy starts as the "h" MCP server.

agy reads mcp_config.json only at launch, so the server entry must stay the
same while Hermes' tools change. This shim is that fixed entry: it connects
to the plugin's bridge (bridge.py) on localhost, sends the token line (read
from an owner-only file, so it is not in any process list), then
copies agy's stdin to the socket and the socket to agy's stdout, line by
line. The plugin process is the real MCP server.

stdlib only, no plugin imports: it runs under `python -I`.

Usage (from mcp_config.json): python -I mcp_shim.py <port> <token-file>
"""
import socket
import sys
import threading

sys.stdout.reconfigure(encoding="utf-8", errors="replace", newline="\n")   # no \r\n on Windows
sys.stderr.reconfigure(encoding="utf-8", errors="replace")
sys.stdin.reconfigure(encoding="utf-8", errors="replace")

port = int(sys.argv[1])
with open(sys.argv[2], encoding="utf-8") as _f:
    token = _f.read().strip()
sock = socket.create_connection(("127.0.0.1", port), timeout=10)
sock.settimeout(None)
sock.sendall((token + "\n").encode("utf-8"))
done = threading.Event()


def upstream():
    """agy -> plugin."""
    try:
        for line in sys.stdin:
            sock.sendall(line.encode("utf-8"))
    except OSError:
        pass
    finally:
        done.set()


def downstream():
    """plugin -> agy."""
    try:
        with sock.makefile("r", encoding="utf-8", errors="replace", newline="\n") as f:
            for line in f:
                sys.stdout.write(line)
                sys.stdout.flush()
    except OSError:
        pass
    finally:
        done.set()


threading.Thread(target=upstream, daemon=True).start()
threading.Thread(target=downstream, daemon=True).start()
done.wait()
try:
    sock.close()
except OSError:
    pass
