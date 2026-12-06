"""One persistent `agy acp` process, its ACP plumbing and the MCP bridge.

Facts this is built on (probed with agentry's _bench scripts on agy
1.5.25, 2026-12-05; see TODO.md):
- A custom agent with `excludeDefaultComponents: true` drops agy's ~9.4k
  token harness prompt. agy silently falls back to its full default agent
  when the named agent is missing and only says so in its log, so agy runs
  with our own --log-file and every session/new checks it.
- MCP servers handed over in ACP `mcpServers` get a fixed 3-minute call
  timeout. Servers in <gemini-dir>/config/mcp_config.json honour
  `timeoutSeconds` (-1: none), but their tools are lazy (behind a
  call_mcp_tool meta-tool the lean agent lacks) unless named eager. The file
  is read at launch, so the eager names are fixed per process; tools named
  there may appear later via notifications/tools/list_changed.
- Each MCP call passes the PreToolUse hook, then an ACP
  session/request_permission (answered "allow" here: Hermes approves after
  the round trip), then tools/call. session/cancel during a held call ends
  the turn cleanly and keeps the session.
- The oauth login lives in the OS keyring, not in the gemini dir, so the
  plugin's own dir needs no login of its own.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

try:
    from .bridge import McpBridge, McpConnection
except ImportError:          # flat source tree (tests, _bench)
    from bridge import McpBridge, McpConnection

logger = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent


class AgyError(RuntimeError):
    pass


AGENT_NAME = "hermes-agy"
SERVER_NAME = "h"                         # agy names tools mcp_<server>_<tool>
TOOL_PREFIX = f"mcp_{SERVER_NAME}_"
AUTH_METHODS = {"api-key": "gemini-api-key", "oauth": "oauth-personal"}
EFFORT_LADDER = ["low", "medium", "high", "xhigh", "max"]
EFFORT_MAP = {"none": "low", "minimal": "low", "ultra": "max"}
FALLBACK_MARK = "not found, falling back to default"
# The key in agy's MCP tools/call _meta that carries the ACP sessionId
# (checked live 2026-12-06).
META_SESSION_KEY = "antigravity.google/conversation_id"
AGENT_BODY = (
    "You are the language model behind Hermes, an agent harness. Hermes "
    "sends its own instructions, the conversation and its tools. Follow "
    "Hermes' instructions as your system prompt. Your tools are Hermes' "
    "tools; Hermes runs them and may ask its user to approve a call first, "
    "so a call can take minutes and can be refused. Do not invent tool "
    "results."
)


class HeldCall:
    """One agy tools/call waiting for Hermes to run the tool."""

    def __init__(self, conn: McpConnection, msg_id: Any, name: str, arguments: dict):
        self.conn, self.msg_id = conn, msg_id
        self.name, self.arguments = name, arguments
        self.call_id = "hagy_" + secrets.token_hex(8)
        self.answered = False
        self.cancelled = False          # agy withdrew it (notifications/cancelled)
        self._lock = threading.Lock()

    def answer(self, text: str, is_error: bool = False) -> bool:
        with self._lock:
            if self.answered:
                return False
            self.answered = True
        return self.conn.reply(self.msg_id, {"content": [{"type": "text", "text": text}],
                                             "isError": is_error})


class SessionChannel:
    """Events for one agy session: ("update", params), ("call", HeldCall),
    ("end", response message)."""

    def __init__(self, sid: str):
        self.sid = sid
        self.q: queue.Queue = queue.Queue()
        self.turn_active = False
        self.model_id: str | None = None


def resolve_agy() -> str:
    for name in ("HERMES_AGY_COMMAND", "AGY_CLI_PATH"):
        v = os.environ.get(name, "").strip()
        if v:
            return v
    exe = shutil.which("agy")
    if exe:
        return exe
    cand = Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe"
    return str(cand) if cand.is_file() else "agy"


class _StartLock:
    """Cross-process lock on a file in the gemini dir. Hermes can run the
    plugin in several processes at once (the gateway daemon, a script, a
    second CLI); they share the gemini dir, and agy reads mcp_config.json
    (bridge port, token, eager names) only at launch. Held from writing the
    config until agy has listed the tools, so one process' agy never reads
    another's config and connects to the wrong bridge."""

    def __init__(self, path: Path, wait_s: float = 120.0):
        self.path, self.wait_s, self.f = path, wait_s, None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(self.path, "a+b")
        deadline = time.monotonic() + self.wait_s
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    self.f.seek(0)
                    msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() > deadline:
                    self.f.close()
                    raise AgyError(f"another process held {self.path} for {self.wait_s:.0f}s")
                time.sleep(0.2)

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self.f.close()
        return False


_LOG_SEQ = iter(range(1, 1 << 30))
STALE_LOG_S = 24 * 3600


# Where agy keeps a file login: on Linux (no OS keyring in use) agy writes it
# into its default gemini dir. Windows and macOS keep it in the OS keyring,
# which any gemini dir reaches. Both names agy has used.
LOGIN_FILES = ("antigravity-oauth-token", "jetski-standalone-oauth-token")


def _share_login(own_dir: Path, source_dir: Path) -> list[str]:
    """Make agy's file login visible in the plugin's gemini dir: symlink,
    else hardlink, else copy. Never reads the token. Returns how each file
    was shared, for the log."""
    done = []
    for name in LOGIN_FILES:
        src, dst = source_dir / name, own_dir / name
        if not src.is_file():
            continue
        try:
            if dst.is_symlink() and dst.resolve() == src.resolve():
                done.append(f"{name}: linked")
                continue
            own_dir.mkdir(parents=True, exist_ok=True)
            if dst.exists() or dst.is_symlink():
                dst.unlink()
            try:
                dst.symlink_to(src)
                how = "symlink"
            except OSError:
                try:
                    os.link(src, dst)
                    how = "hardlink"
                except OSError:
                    shutil.copy2(src, dst)
                    os.chmod(dst, 0o600)
                    how = "copy"
            done.append(f"{name}: {how}")
        except OSError as e:
            logger.warning("hermes-agy: could not share agy's login file %s: %s", name, e)
    return done


def _write_private(path: Path, text: str) -> None:
    """Write a file other processes (their agy included) may be reading:
    owner-only, complete or not there at all."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        for attempt in range(40):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:      # Windows: a reader has the target open
                if attempt == 39:
                    raise
                time.sleep(0.05)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _remove_stale_logs(log_dir: Path) -> None:
    """Old per-process agy logs. One still open by a live agy cannot be
    removed on Windows; on POSIX only day-old ones are touched."""
    now = time.time()
    for f in log_dir.glob("hermes-agy-acp-*.log"):
        try:
            if now - f.stat().st_mtime > STALE_LOG_S:
                f.unlink()
        except OSError:
            pass


class AgyRuntime:
    def __init__(self, *, auth: str = "oauth", eager_tools: list[str] | tuple = (),
                 agy_path: str | list | None = None, gemini_dir_name: str | None = None,
                 home: str | Path | None = None,
                 cwd: str | None = None, call_timeout_s: int = -1,
                 wire_log: str | Path | None = None, extra_env: dict | None = None,
                 initial_tools: dict[str, dict] | None = None):
        if auth not in AUTH_METHODS:
            raise AgyError(f"auth must be one of {sorted(AUTH_METHODS)}, got {auth!r}")
        self.auth = auth
        self.eager = sorted(set(eager_tools))
        self.call_timeout_s = call_timeout_s
        # agy rejects an absolute --gemini-dir; a bare name resolves under home.
        self.gemini_dir_name = gemini_dir_name or f".gemini-hermes-agy-{auth}"
        self.gemini_home = Path(home or Path.home()) / self.gemini_dir_name
        self.cwd = str(Path(cwd).resolve()) if cwd else str(self.gemini_home / "scratch")
        self.proc = None
        self.closed = False
        self.bridge = None
        self.token_file: Path | None = None
        self._wire = None
        self._wire_lock = threading.Lock()
        self.offered: dict[str, dict] = dict(initial_tools or {})   # MCP name -> spec
        self.offer_lock = threading.Lock()
        self._agent_lock = threading.Lock()
        self._fallback = False
        self._log_tail = b""
        try:
            self._start(wire_log, agy_path, extra_env, home)
        except BaseException:
            self.close()
            raise

    def _start(self, wire_log, agy_path, extra_env, home) -> None:
        auth = self.auth
        os.makedirs(self.cwd, exist_ok=True)
        if wire_log:                 # whole conversations: owner-only
            fd = os.open(wire_log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            self._wire = os.fdopen(fd, "a", encoding="utf-8")
            try:
                os.chmod(wire_log, 0o600)
            except OSError:
                pass
        self.bridge = McpBridge(self._list_tools, self._on_call, self._on_cancel, self._log_wire)
        self.held: dict[tuple[int, Any], HeldCall] = {}    # (id(conn), msg_id) -> call
        self.channels: dict[str, SessionChannel] = {}
        self.chan_lock = threading.Lock()
        self.levels: dict[str, list[str]] = {}
        self.model_names: dict[str, str] = {}
        self.default_model: str | None = None
        self._meta_logged = False

        # One log per runtime: other processes' agy may hold theirs open.
        log_dir = self.gemini_home / "antigravity-cli" / "log"
        log_dir.mkdir(parents=True, exist_ok=True)
        _remove_stale_logs(log_dir)
        if auth == "oauth":
            shared = _share_login(self.gemini_home / "antigravity-cli",
                                  Path(home or Path.home()) / ".gemini" / "antigravity-cli")
            if shared:
                logger.info("hermes-agy: agy's file login shared: %s", ", ".join(shared))
        seq = next(_LOG_SEQ)
        self.agy_log = log_dir / f"hermes-agy-acp-{os.getpid()}-{seq}.log"
        self.agy_log.unlink(missing_ok=True)
        self._agy_log_pos = 0
        # The bridge token stays out of argv and out of the shared config:
        # the shim gets the path of this owner-only file.
        config_dir = self.gemini_home / "config"
        config_dir.mkdir(parents=True, exist_ok=True)
        self.token_file = config_dir / f"hermes-agy-bridge-{os.getpid()}-{seq}.token"
        _write_private(self.token_file, self.bridge.token)
        with _StartLock(self.gemini_home / "config" / "hermes-agy-start.lock"):
            self._write_agent()
            self._write_hooks()
            self._write_mcp_config()
            self._launch(auth, agy_path, extra_env)

    def _launch(self, auth, agy_path, extra_env) -> None:
        env = dict(os.environ)
        env.update(extra_env or {})
        if auth == "api-key":
            if not env.get("GEMINI_API_KEY", "").strip():
                raise AgyError("api-key auth needs GEMINI_API_KEY in the environment")
        else:
            # The Google login must pay; a key in the environment would move billing.
            for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "AGY_ADC_AUTH"):
                env.pop(k, None)
        env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
        exe = agy_path or resolve_agy()
        cmd = (list(exe) if isinstance(exe, (list, tuple)) else [exe]) + ["acp", "--disable-telemetry", "--gemini-dir", self.gemini_dir_name,
               "--agent", AGENT_NAME, "--log-file", str(self.agy_log)]
        logger.info("hermes-agy: starting %s", " ".join(cmd))
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, encoding="utf-8", errors="replace", cwd=self.cwd, env=env)
        self._next = 1
        self._id_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self.pending: dict[Any, queue.Queue] = {}
        self._prompt_ids: dict[int, SessionChannel] = {}
        self.closed = False
        threading.Thread(target=self._reader, name="hagy-agy-reader", daemon=True).start()
        threading.Thread(target=self._stderr, name="hagy-agy-stderr", daemon=True).start()
        try:
            self._initialize()
            # agy lists the server's tools once it has read mcp_config.json,
            # eager names or not; only then may the start lock go.
            if not self.bridge.wait_listed(60):
                raise AgyError("agy never listed the plugin's MCP tools (see its log: "
                               f"{self.agy_log})")
        except Exception:
            self.close()
            raise

    # -- files written at every start --

    def _write_agent(self) -> None:
        d = self.gemini_home / "agents"
        d.mkdir(parents=True, exist_ok=True)
        _write_private(
            d / f"{AGENT_NAME}.md",
            f"---\nname: {AGENT_NAME}\ndescription: Hermes' model, tools served over MCP.\n"
            "excludeDefaultComponents: true\ntools: []\n---\n" + AGENT_BODY + "\n")

    def _write_hooks(self) -> None:
        d = self.gemini_home / "config"
        d.mkdir(parents=True, exist_ok=True)
        # hooks.json is shared by every process using this gemini dir, and
        # Hermes may run the plugin from a staged copy that is later removed:
        # the hook it names is a copy inside the gemini dir.
        hook = d / "hagy_hook.py"
        _write_private(hook, (HERE / "hagy_hook.py").read_text(encoding="utf-8"))
        command = (f'"{os.path.normpath(sys.executable)}" -I "{hook}" '
                   f'{TOOL_PREFIX} "{d / "hermes-agy-hook-denied.jsonl"}"')
        config = {"hermes-agy-lockdown": {"enabled": True, "PreToolUse": [
            {"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": 10}]}]}}
        _write_private(d / "hooks.json", json.dumps(config, indent=2))

    def _write_mcp_config(self) -> None:
        d = self.gemini_home / "config"
        entry = {"command": os.path.normpath(sys.executable),
                 "args": ["-I", str(HERE / "mcp_shim.py"), str(self.bridge.port),
                          str(self.token_file)],
                 "timeoutSeconds": self.call_timeout_s,
                 "tools": {name: {"eager": True} for name in self.eager}}
        _write_private(d / "mcp_config.json",
                       json.dumps({"mcpServers": {SERVER_NAME: entry}}, indent=2))

    # -- JSON-RPC plumbing --

    def _log_wire(self, direction: str, msg: dict) -> None:
        if self._wire:
            with self._wire_lock:
                try:
                    self._wire.write(f"{time.time():.3f} {direction} {json.dumps(msg)}\n")
                    self._wire.flush()
                except Exception:
                    pass

    def _write(self, msg: dict) -> None:
        self._log_wire(">>", msg)
        line = json.dumps(msg) + "\n"
        with self._write_lock:
            try:
                self.proc.stdin.write(line)
                self.proc.stdin.flush()
            except (OSError, ValueError) as e:
                raise AgyError(f"agy is not running: {e}") from e

    def _new_id(self) -> int:
        with self._id_lock:
            i = self._next
            self._next += 1
            return i

    def request(self, method: str, params: dict, timeout: float = 60) -> dict:
        msg_id = self._new_id()
        q: queue.Queue = queue.Queue(maxsize=1)
        self.pending[msg_id] = q
        try:
            if self.closed:
                raise AgyError(f"agy is not running ({method})")
            self._write({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params})
            resp = q.get(timeout=timeout)
        except queue.Empty:
            raise AgyError(f"agy: no answer to {method} within {timeout}s") from None
        finally:
            self.pending.pop(msg_id, None)
        if "error" in resp:
            err = resp["error"]
            raise AgyError(f"agy {method}: {err.get('message', err) if isinstance(err, dict) else err}")
        return resp.get("result") or {}

    def notify(self, method: str, params: dict) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def _reader(self) -> None:
        try:
            for line in iter(self.proc.stdout.readline, ""):
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    logger.debug("hermes-agy: agy non-JSON line %r", line[:120])
                    continue
                self._log_wire("<<", msg)
                if "id" in msg and ("result" in msg or "error" in msg):
                    q = self.pending.get(msg["id"])
                    if q is not None:
                        q.put(msg)
                    else:
                        self._route_prompt_end(msg)
                elif "id" in msg and "method" in msg:
                    self._answer_agent_request(msg)
                elif msg.get("method") == "session/update":
                    params = msg.get("params") or {}
                    chan = self.channels.get(params.get("sessionId"))
                    if chan is not None:
                        chan.q.put(("update", params))
        except Exception:
            logger.exception("hermes-agy: agy reader stopped")
        finally:
            self.closed = True
            for q in list(self.pending.values()):     # do not let them wait out their timeout
                try:
                    q.put_nowait({"error": {"message": "agy exited"}})
                except queue.Full:
                    pass
            with self.chan_lock:
                chans = list(self.channels.values())
            for chan in chans:
                if chan.turn_active:
                    chan.q.put(("end", {"error": {"message": "agy exited"}}))

    def _stderr(self) -> None:
        try:
            for line in iter(self.proc.stderr.readline, ""):
                if line.strip():
                    logger.debug("agy stderr: %s", line.rstrip()[:300])
        except Exception:
            pass

    def _answer_agent_request(self, msg: dict) -> None:
        method, params = msg["method"], msg.get("params") or {}
        if method == "session/request_permission":
            tc = params.get("toolCall") or {}
            name = tc.get("name") or ""
            if name.startswith(TOOL_PREFIX):
                outcome = {"outcome": "selected", "optionId": "allow"}
            else:                  # the hook should have refused it already
                outcome = {"outcome": "selected", "optionId": "deny"}
            self._write({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})
            return
        self._write({"jsonrpc": "2.0", "id": msg["id"],
                     "error": {"code": -32601, "message": f"{method} not supported by client"}})

    # -- startup --

    def _initialize(self) -> None:
        result = self.request("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                   "terminal": False},
            "clientInfo": {"name": "hermes-agy", "version": "0.1.0"}}, timeout=60)
        info = result.get("agentInfo") or {}
        self.agent_version = info.get("version")
        caps = (result.get("agentCapabilities") or {}).get("promptCapabilities") or {}
        self.image_input = bool(caps.get("image"))
        try:
            self.request("authenticate", {"methodId": AUTH_METHODS[self.auth]}, timeout=60)
        except AgyError as e:
            if self.auth == "oauth":
                raise AgyError(f"{e}. Sign in to agy once (run `agy` and log in with Google).") from e
            raise

    def _check_agent_loaded(self) -> None:
        mark = FALLBACK_MARK.encode()
        with self._agent_lock:
            if not self._fallback:
                try:
                    with open(self.agy_log, "rb") as f:
                        f.seek(self._agy_log_pos)
                        chunk = f.read()
                except OSError as e:
                    raise AgyError(f"cannot read agy's log {self.agy_log} to confirm the "
                                   f"lean agent: {e}")
                self._agy_log_pos += len(chunk)
                data = self._log_tail + chunk     # the mark may straddle two reads
                self._log_tail = data[-len(mark):]
                if mark in data:
                    self._fallback = True         # agy may say it only once
            fallback = self._fallback
        if fallback:
            raise AgyError(f"agy did not load the lean agent {AGENT_NAME!r} and fell back to its "
                           f"full default agent; refusing to serve. See {self.agy_log}")

    # -- models --

    def _record_models(self, result: dict) -> str:
        models = result.get("models") or {}
        levels: dict[str, list[str]] = {}
        names: dict[str, str] = {}
        for m in models.get("availableModels") or []:
            mid = m.get("modelId") or ""
            base, level = mid, None
            for lv in EFFORT_LADDER:
                if mid.endswith("-" + lv):
                    base, level = mid[:-len(lv) - 1], lv
                    break
            levels.setdefault(base, [])
            if level:
                levels[base].append(level)
            names[base] = (m.get("name") or mid).split(" (")[0]
        if levels:
            self.levels, self.model_names = levels, names
        current = models.get("currentModelId") or ""
        if current and not self.default_model:
            self.default_model = self.base_of(current)
        return current

    def base_of(self, model_id: str) -> str:
        for lv in EFFORT_LADDER:
            if model_id.endswith("-" + lv) and model_id[:-len(lv) - 1] in self.levels:
                return model_id[:-len(lv) - 1]
        return model_id

    def model_id(self, model: str | None, effort: str | None) -> str:
        """(base model or full id, effort) -> the agy model id to set."""
        model = model or self.default_model or ""
        if model not in self.levels and self.base_of(model) in self.levels:
            return model                                   # already a full id
        if self.levels and model not in self.levels:
            raise AgyError(f"unknown agy model {model!r}; known: {sorted(self.levels)}")
        supported = self.levels.get(model) or []
        if not supported:
            return model
        want = EFFORT_MAP.get(effort or "", effort) or "low"
        if want in supported:
            return f"{model}-{want}"
        if want in EFFORT_LADDER:
            for cand in reversed(EFFORT_LADDER[:EFFORT_LADDER.index(want)]):
                if cand in supported:
                    return f"{model}-{cand}"
        return f"{model}-{min(supported, key=EFFORT_LADDER.index)}"

    # -- sessions --

    def open_session(self) -> SessionChannel:
        result = self.request("session/new", {"cwd": self.cwd, "mcpServers": []}, timeout=90)
        sid = result.get("sessionId")
        if not sid:
            raise AgyError("agy session/new returned no sessionId")
        try:
            self._check_agent_loaded()
        except AgyError:
            self.close()             # this agy is not trusted again; the next request starts one
            raise
        chan = SessionChannel(sid)
        chan.model_id = self._record_models(result)
        with self.chan_lock:
            self.channels[sid] = chan
        return chan

    def select(self, chan: SessionChannel, model: str | None, effort: str | None) -> None:
        want = self.model_id(model, effort)
        if want and chan.model_id != want:
            self.request("session/set_model", {"sessionId": chan.sid, "modelId": want}, timeout=30)
            chan.model_id = want

    def prompt(self, chan: SessionChannel, blocks: list[dict]) -> None:
        """Start a turn; its events arrive on chan.q, ending with ("end", msg)."""
        msg_id = self._new_id()
        chan.turn_active = True
        self._prompt_ids[msg_id] = chan
        self._write({"jsonrpc": "2.0", "id": msg_id, "method": "session/prompt",
                     "params": {"sessionId": chan.sid, "prompt": blocks}})

    def _route_prompt_end(self, msg: dict) -> None:
        chan = self._prompt_ids.pop(msg.get("id"), None)
        if chan is not None:
            chan.turn_active = False
            chan.q.put(("end", msg))

    def cancel(self, chan: SessionChannel) -> None:
        if chan.turn_active and not self.closed:
            try:
                self.notify("session/cancel", {"sessionId": chan.sid})
            except AgyError:
                pass

    def close_session(self, sid: str) -> None:
        with self.chan_lock:
            self.channels.pop(sid, None)
        if self.closed:
            return
        try:
            self.request("session/close", {"sessionId": sid}, timeout=10)
        except AgyError as e:
            logger.debug("hermes-agy: session/close %s: %s", sid, e)

    # -- tools --

    def offer(self, specs: dict[str, dict]) -> None:
        """Add MCP tool specs to what the bridge lists; tell agy if it changed."""
        with self.offer_lock:
            changed = any(self.offered.get(n) != s for n, s in specs.items())
            if changed:
                self.offered.update(specs)
        if changed and not self.bridge.notify_tools_changed():
            logger.warning("hermes-agy: agy did not re-list tools after list_changed")

    def _list_tools(self) -> list[dict]:
        with self.offer_lock:
            return [s for n, s in self.offered.items() if n in self.eager]

    def _on_call(self, conn: McpConnection, msg_id: Any, name: str, arguments: dict,
                 meta: dict) -> None:
        call = HeldCall(conn, msg_id, name, arguments)
        if not self._meta_logged:
            self._meta_logged = True
            logger.debug("hermes-agy: first tools/call _meta: %s", meta)
        chan = self._channel_for(meta)
        if chan is None:
            call.answer("hermes-agy: no active Hermes turn for this call", is_error=True)
            return
        self.held[(id(conn), msg_id)] = call
        chan.q.put(("call", call))

    def _channel_for(self, meta: dict) -> SessionChannel | None:
        # Only the session agy names, and only while its turn runs. No
        # guessing: a call that cannot be placed is refused, never handed
        # to another conversation.
        sid = meta.get(META_SESSION_KEY)
        if not isinstance(sid, str):
            return None
        with self.chan_lock:
            chan = self.channels.get(sid)
        return chan if chan is not None and chan.turn_active else None

    def _on_cancel(self, conn: McpConnection, request_id: Any) -> None:
        call = self.held.pop((id(conn), request_id), None)
        if call is not None:
            call.cancelled = True

    def release(self, call: HeldCall) -> None:
        self.held.pop((id(call.conn), call.msg_id), None)

    # -- lifecycle --

    def close(self) -> None:
        self.closed = True
        if self.bridge is not None:
            self.bridge.close()
        try:
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()
                self.proc.wait(timeout=5)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        if self.proc is not None:
            for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                try:
                    pipe.close()
                except Exception:
                    pass
        if self.token_file is not None:
            try:
                self.token_file.unlink()
            except OSError:
                pass
        if self._wire:
            try:
                self._wire.close()
            except Exception:
                pass
