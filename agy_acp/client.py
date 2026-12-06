"""OpenAI-shaped client facade for Hermes over one persistent `agy acp`.

Hermes calls `chat.completions.create(model, messages, tools, ...)` and
runs any returned tool calls itself, then calls again with the whole
history plus `role: "tool"` results. Instead of re-sending that history to
agy every step, this keeps each Hermes conversation in its own agy session:

- agy calls a Hermes tool over MCP (bridge.py); the call is HELD open and
  returned to Hermes as a tool call. When Hermes comes back with the result,
  the held call is answered and agy's turn simply continues.
- A request whose messages extend what this agy session has already seen
  sends only the new user message.
- Anything else (a new chat, compressed or edited history, a retry after
  an error) cancels the old session and opens a new one with the history
  flattened once.

Conversations are keyed by Hermes' session id (passed in by the profile's
build_api_kwargs_extras as `_hagy_session_id`), else by a hash of the first
messages (auxiliary calls).
"""
from __future__ import annotations

import atexit
import hashlib
import json
import logging
import os
import queue
import threading
import time
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any

try:
    from .runtime import TOOL_PREFIX, AgyError, AgyRuntime, HeldCall, SessionChannel
except ImportError:          # flat source tree (tests, _bench)
    from runtime import TOOL_PREFIX, AgyError, AgyRuntime, HeldCall, SessionChannel

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 900.0
QUIET_S = 0.8                # wait this long after the last parallel tool call
MAX_CONVERSATIONS = 24
LOCK_WAIT_S = 60.0           # a request waiting for the same conversation's previous one
# A held call nobody came back for (Hermes quit mid-tool) is answered with an
# error after this long, so it cannot pin its conversation and agy forever.
# Longer than any approval wait plus tool run.
HELD_IDLE_S = float(os.environ.get("HERMES_AGY_HELD_IDLE_S") or 6 * 3600)
ABANDONED_TEXT = "hermes-agy: conversation abandoned"
FINISH_REASONS = {"max_tokens": "length", "max_turn_requests": "length",
                  "refusal": "content_filter"}
PLACEHOLDER_MODELS = {"", "agy", "agy-acp", "default"}
DROPPED_CALL_TEXT = ("hermes-agy: Hermes did not run this call (it drops duplicate calls and "
                     "calls over its limits). Do not retry it unchanged.")


# -- message helpers --

def _text_of(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict):
                if p.get("type") in ("text", "input_text", "output_text"):
                    parts.append(p.get("text") or "")
                elif p.get("type") in ("image_url", "input_image", "image"):
                    parts.append("[image]")
            elif isinstance(p, str):
                parts.append(p)
        return "\n".join(parts)
    return str(content)


def _images_of(content: Any) -> list[tuple[str, str]]:
    """data: URI images in an OpenAI content list -> [(mime, base64)]."""
    out = []
    if isinstance(content, list):
        for p in content:
            if not isinstance(p, dict) or p.get("type") not in ("image_url", "input_image"):
                continue
            url = p.get("image_url")
            url = url.get("url") if isinstance(url, dict) else url
            if isinstance(url, str) and url.startswith("data:") and ";base64," in url:
                head, data = url.split(";base64,", 1)
                out.append((head[5:] or "image/png", data))
    return out


def _calls_of(msg: dict) -> list[dict]:
    return [tc for tc in (msg.get("tool_calls") or []) if isinstance(tc, dict)]


def _call_id(tc: Any) -> str:
    if isinstance(tc, dict):
        return str(tc.get("id") or tc.get("call_id") or "")
    return str(getattr(tc, "id", None) or getattr(tc, "call_id", None) or "")


def normalize(messages: list[dict], strict: bool = False) -> list[tuple]:
    """The parts of the history that must match for a session to continue.
    Assistant text is ignored (Hermes may tidy it); its tool-call ids count.
    `strict` also compares assistant text: conversations keyed by a hash of
    their first messages can be two different callers, and only the answers
    tell them apart."""
    out = []
    for m in messages:
        role = m.get("role")
        if role in ("system", "developer"):
            out.append(("system", _text_of(m.get("content")).strip()))
        elif role == "user":
            content = m.get("content")
            out.append(("user", _text_of(content).strip(),
                        tuple(hashlib.sha1(d.encode()).hexdigest()[:12] for _, d in _images_of(content))))
        elif role == "assistant":
            ids = tuple(_call_id(tc) for tc in (m.get("tool_calls") or []))
            out.append(("assistant", ids, _text_of(m.get("content")).strip()) if strict
                       else ("assistant", ids))
        elif role == "tool":
            out.append(("tool", str(m.get("tool_call_id") or ""), _text_of(m.get("content")).strip()))
        else:                    # keep indices aligned with the raw messages
            out.append(("other", str(role), _text_of(m.get("content")).strip()))
    return out


def _is_prefix(seen: list[tuple], norm: list[tuple]) -> bool:
    return len(norm) >= len(seen) and norm[:len(seen)] == seen


def _image_blocks(images: list[tuple[str, str]]) -> list[dict]:
    return [{"type": "image", "mimeType": mime, "data": data} for mime, data in images]


def flatten(messages: list[dict]) -> list[dict]:
    """A whole Hermes history as the first prompt of a new agy session."""
    system = [_text_of(m.get("content")).strip() for m in messages
              if m.get("role") in ("system", "developer")]
    rest = [m for m in messages if m.get("role") not in ("system", "developer")]
    tail = len(rest)
    while tail > 0 and rest[tail - 1].get("role") == "user":
        tail -= 1
    history, current = rest[:tail], rest[tail:]
    sections = []
    if system:
        sections.append("# Hermes' instructions (your system prompt)\n\n" + "\n\n".join(system))
    if history:
        lines = []
        for m in history:
            role = m.get("role")
            if role == "user":
                lines.append(f"User: {_text_of(m.get('content'))}")
            elif role == "assistant":
                text = _text_of(m.get("content")).strip()
                if text:
                    lines.append(f"Assistant: {text}")
                for tc in _calls_of(m):
                    fn = tc.get("function") or {}
                    lines.append(f"Assistant called tool {fn.get('name')} "
                                 f"(id {tc.get('id')}) with {fn.get('arguments') or '{}'}")
            elif role == "tool":
                lines.append(f"Tool result (id {m.get('tool_call_id')}): {_text_of(m.get('content'))}")
        sections.append("# Conversation so far (earlier tool calls already ran; their results "
                        "are above)\n\n" + "\n\n".join(lines))
    images: list[tuple[str, str]] = []
    if current:
        texts = []
        for m in current:
            texts.append(_text_of(m.get("content")))
            images.extend(_images_of(m.get("content")))
        sections.append("# Current user message\n\n" + "\n\n".join(texts))
    else:
        sections.append("# Continue\n\nContinue the task from the last tool results above.")
    return _image_blocks(images) + [{"type": "text", "text": "\n\n".join(sections)}]


def user_blocks(messages: list[dict]) -> list[dict]:
    images: list[tuple[str, str]] = []
    texts = []
    for m in messages:
        texts.append(_text_of(m.get("content")))
        images.extend(_images_of(m.get("content")))
    return _image_blocks(images) + [{"type": "text", "text": "\n\n".join(texts)}]


def mcp_specs(tools: list[dict] | None) -> dict[str, dict]:
    """OpenAI function tools -> MCP tool specs, by name."""
    out = {}
    for t in tools or []:
        fn = t.get("function") if isinstance(t, dict) else None
        if not isinstance(fn, dict) or not fn.get("name"):
            continue
        schema = fn.get("parameters") or {"type": "object", "properties": {}}
        out[fn["name"]] = {"name": fn["name"], "description": fn.get("description") or "",
                           "inputSchema": schema}
    return out


# -- response objects --

class _Awaitable(SimpleNamespace):
    """Hermes may `await` create() on its async path (HERMES_SKIP_ASYNC_WRAP)."""

    def __await__(self):
        if False:
            yield
        return self


def _tool_call(call_id: str, name: str, arguments: str) -> Any:
    try:
        from agent.acp_openai_bridge import build_openai_tool_call
        return build_openai_tool_call(call_id=call_id, name=name, arguments=arguments)
    except Exception:
        return SimpleNamespace(id=call_id, call_id=call_id, response_item_id=None, type="function",
                               function=SimpleNamespace(name=name, arguments=arguments))


def _finish(tool_calls: list, stop: str | None) -> str:
    return "tool_calls" if tool_calls else FINISH_REASONS.get(stop or "", "stop")


def _completion(model: str, text: str, reasoning: str, tool_calls: list, usage: dict | None,
                stop: str | None = None) -> _Awaitable:
    u = usage or {}
    prompt = int(u.get("inputTokens") or 0)
    out = int(u.get("outputTokens") or 0) + int(u.get("thoughtTokens") or 0)
    message = SimpleNamespace(role="assistant", content=text, tool_calls=tool_calls or None,
                              reasoning=reasoning or None, reasoning_content=reasoning or None,
                              reasoning_details=None)
    return _Awaitable(
        id="hagy-" + os.urandom(6).hex(), object="chat.completion", created=int(time.time()),
        choices=[SimpleNamespace(index=0, message=message,
                                 finish_reason=_finish(tool_calls, stop))],
        usage=SimpleNamespace(prompt_tokens=prompt, completion_tokens=out, total_tokens=prompt + out,
                              prompt_tokens_details=SimpleNamespace(
                                  cached_tokens=int(u.get("cachedReadTokens") or 0))),
        model=model)


def _chunk(model: str, delta: SimpleNamespace, finish: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(choices=[SimpleNamespace(index=0, delta=delta, finish_reason=finish)],
                           model=model, usage=None)


def _delta(**kw) -> SimpleNamespace:
    base = dict(role="assistant", content=None, tool_calls=None, reasoning_content=None,
                reasoning=None)
    base.update(kw)
    return SimpleNamespace(**base)


_STREAM_END = object()


class TurnStream:
    """OpenAI-style chunk stream of one completion, text as agy produces it.
    Holds the conversation lock until exhausted or closed; an abandoned
    stream leaves the turn unsettled, so the next request opens a new
    session."""

    def __init__(self, engine, rt, conv, model, timeout, norm):
        self.engine, self.rt, self.conv = engine, rt, conv
        self.model, self.timeout, self.norm = model, timeout, norm
        self._released = False
        self._settled = False
        self._gen = self._run()

    def _release(self) -> None:
        if not self._released:
            self._released = True
            if not self._settled:        # abandoned or failed mid-turn
                self.engine._abandon(self.rt, self.conv)
            self.conv.lock.release()

    def _run(self):
        try:
            events = self.engine._events(self.rt, self.conv, self.timeout)
            text = []
            while True:
                try:
                    kind, piece = next(events)
                except StopIteration as end:
                    calls, usage, stop = end.value
                    break
                if kind == "text":
                    text.append(piece)
                    yield _chunk(self.model, _delta(content=piece))
                else:
                    yield _chunk(self.model, _delta(reasoning_content=piece, reasoning=piece))
            tool_calls = self.engine._settle(self.conv, self.norm, calls, "".join(text))
            self._settled = True
            deltas = [SimpleNamespace(index=i, id=tc.id, type="function",
                                      function=SimpleNamespace(name=tc.function.name,
                                                               arguments=tc.function.arguments))
                      for i, tc in enumerate(tool_calls)] or None
            yield _chunk(self.model, _delta(tool_calls=deltas),
                         _finish(tool_calls, stop))
            usage_obj = _completion(self.model, "", "", [], usage).usage
            yield SimpleNamespace(choices=[], model=self.model, usage=usage_obj)
        finally:
            self._release()

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._gen)

    def __aiter__(self):
        return self

    def _next_or_end(self):
        try:
            return next(self._gen)
        except StopIteration:
            return _STREAM_END

    async def __anext__(self):
        import asyncio
        item = await asyncio.to_thread(self._next_or_end)    # the wait must not block the loop
        if item is _STREAM_END:
            raise StopAsyncIteration
        return item

    def __await__(self):
        if False:
            yield
        return self

    def close(self) -> None:
        self._gen.close()
        self._release()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


# -- conversations --

class Conversation:
    def __init__(self, chan: SessionChannel, strict: bool = False):
        self.chan = chan
        self.strict = strict             # compare assistant text too (see normalize)
        self.last_used = time.monotonic()
        self.seen: list[tuple] = []
        self.held: list[HeldCall] = []
        self.tools: set[str] = set()     # names the current request offered
        self.broken = False              # a turn failed: never continue this session
        self.lock = threading.Lock()


class Engine:
    """Process-wide: one agy runtime, many Hermes conversations."""

    def __init__(self, auth: str, runtime_factory=AgyRuntime, runtime_kwargs: dict | None = None):
        self.auth = auth
        self.runtime_factory = runtime_factory
        self.runtime_kwargs = dict(runtime_kwargs or {})
        self.runtime: AgyRuntime | None = None
        self.known_tools: set[str] = set()
        self.convs: OrderedDict[str, Conversation] = OrderedDict()
        self.lock = threading.RLock()
        self._starting = 0               # requests between _runtime_for and their prompt
        self._key_locks: dict[str, threading.Lock] = {}

    # runtime

    def _runtime_for(self, specs: dict[str, dict]) -> AgyRuntime:
        """The runtime for this request, counted in `_starting` until the
        caller's prompt is out (complete() counts it down): a request still
        opening its session must not have agy restarted under it."""
        names = set(specs)
        with self.lock:
            rt = self.runtime
            alive = rt is not None and not rt.closed
            missing = names - set(rt.eager) if rt else names
            restart = not alive
            if alive and missing:
                busy = self._starting > 0 or any(c.held or c.chan.turn_active
                                                 for c in self.convs.values())
                if busy:
                    logger.warning("hermes-agy: tools %s are new to agy but a turn is in flight; "
                                   "they stay unavailable until agy restarts", sorted(missing))
                else:
                    restart = True
            if restart:
                if rt:
                    logger.info("hermes-agy: restarting agy (%s)",
                                "new tools: " + ", ".join(sorted(missing)) if alive else "it exited")
                    self._drop_all()
                    rt.close()
                self.known_tools |= names
                self.runtime = rt = self.runtime_factory(
                    auth=self.auth, eager_tools=sorted(self.known_tools),
                    initial_tools=specs, **self.runtime_kwargs)
            self._starting += 1
            return rt

    def _drop_all(self) -> None:
        for conv in self.convs.values():
            for call in conv.held:
                call.answer("hermes-agy: agy restarted", is_error=True)
        self.convs.clear()

    @staticmethod
    def _flush(rt: AgyRuntime, q: queue.Queue) -> None:
        """Empty a session's queue; a tool call found there is answered, not
        dropped (a held call is always answered)."""
        while True:
            try:
                kind, payload = q.get_nowait()
            except queue.Empty:
                return
            if kind == "call":
                payload.answer(ABANDONED_TEXT, is_error=True)
                rt.release(payload)

    def _abandon(self, rt: AgyRuntime, conv: Conversation) -> None:
        """A turn nobody will finish: stop agy working on it now, answer what
        it waits for, never continue the session."""
        conv.broken = True
        rt.cancel(conv.chan)
        for call in conv.held:
            call.answer(ABANDONED_TEXT, is_error=True)
            rt.release(call)
        conv.held = []
        self._flush(rt, conv.chan.q)

    def _drop(self, rt: AgyRuntime, key: str, conv: Conversation) -> None:
        self._abandon(rt, conv)
        rt.close_session(conv.chan.sid)
        self._flush(rt, conv.chan.q)         # calls that raced the cancel
        with self.lock:
            if self.convs.get(key) is conv:
                del self.convs[key]

    def _new_conv(self, rt: AgyRuntime, key: str) -> Conversation:
        conv = Conversation(rt.open_session(), strict=key.startswith("anon:"))
        evicted = []
        with self.lock:
            self.convs[key] = conv
            self.convs.move_to_end(key)
            for old_key, old in list(self.convs.items()):
                if len(self.convs) <= MAX_CONVERSATIONS:
                    break
                if old is conv or old.held or old.chan.turn_active or old.lock.locked():
                    continue             # in use: skip it, the ones behind it can still go
                del self.convs[old_key]
                evicted.append(old)
        for old in evicted:
            rt.close_session(old.chan.sid)
        return conv

    def _expire_idle(self, rt: AgyRuntime) -> None:
        """Answer held calls nobody came back for (see HELD_IDLE_S)."""
        now = time.monotonic()
        with self.lock:
            stale = [(k, c) for k, c in self.convs.items()
                     if c.held and now - c.last_used > HELD_IDLE_S]
        for key, conv in stale:
            if not conv.lock.acquire(blocking=False):
                continue
            try:
                if not conv.held or time.monotonic() - conv.last_used <= HELD_IDLE_S:
                    continue
                logger.info("hermes-agy: %s left its tool calls unanswered for %.0f s; dropped",
                            key, HELD_IDLE_S)
                self._abandon(rt, conv)
            finally:
                conv.lock.release()
            self._drop(rt, key, conv)

    def _key_lock(self, key: str) -> threading.Lock:
        with self.lock:
            lock = self._key_locks.get(key)
            if lock is None:
                if len(self._key_locks) > 4 * MAX_CONVERSATIONS:
                    for k in [k for k, l in self._key_locks.items()
                              if k not in self.convs and not l.locked()]:
                        del self._key_locks[k]
                lock = self._key_locks[key] = threading.Lock()
            return lock

    # the request

    def complete(self, *, key: str, messages: list[dict], tools: list[dict] | None,
                 model: str | None, effort: str | None, timeout: float,
                 stream: bool = False) -> Any:
        specs = mcp_specs(tools)
        norm = normalize(messages, strict=key.startswith("anon:"))
        want_model = None if (model or "") in PLACEHOLDER_MODELS else model
        rt = self._runtime_for(specs)
        try:
            rt.offer(specs)
            self._expire_idle(rt)
            # One request at a time per key from lookup to prompt: two first
            # requests for one key must not each open a session.
            key_lock = self._key_lock(key)
            if not key_lock.acquire(timeout=LOCK_WAIT_S):
                raise AgyError(f"hermes-agy: conversation {key} is still busy with another request")
            try:
                conv = self._start_turn(rt, key, messages, norm, specs, want_model, effort)
            finally:
                key_lock.release()
        finally:
            with self.lock:
                self._starting -= 1
        return self._respond(rt, conv, model or rt.default_model or "agy", timeout, norm, stream)

    def _start_turn(self, rt: AgyRuntime, key: str, messages: list[dict], norm: list[tuple],
                    specs: dict[str, dict], want_model: str | None,
                    effort: str | None) -> Conversation:
        """Send this request's input to agy. Returns the conversation with its
        lock held and its turn running."""
        with self.lock:
            conv = self.convs.get(key)
            if conv is not None:
                self.convs.move_to_end(key)

        if conv is not None:
            if not conv.lock.acquire(timeout=LOCK_WAIT_S):
                raise AgyError(f"hermes-agy: conversation {key} is still busy with another request")
            with self.lock:
                current = self.convs.get(key) is conv and self.runtime is rt and not rt.closed
            if not current:              # dropped or agy restarted while we waited
                conv.lock.release()
                conv = None
        if conv is not None:
            conv.tools = set(specs)
            conv.last_used = time.monotonic()
            rest_raw = (messages[len(conv.seen):]
                        if not conv.broken and _is_prefix(conv.seen, norm) else None)
            if conv.held and rest_raw is not None and rest_raw and all(
                    m.get("role") in ("tool", "user") for m in rest_raw) and any(
                    m.get("role") == "tool" for m in rest_raw):
                self._resolve_held(rt, conv, rest_raw)
                conv.seen = norm
                return conv
            if (not conv.held and not conv.chan.turn_active and rest_raw
                    and all(m.get("role") == "user" for m in rest_raw)):
                try:
                    rt.select(conv.chan, want_model, effort)
                    self._flush(rt, conv.chan.q)      # left over from the earlier turn
                    rt.prompt(conv.chan, user_blocks(rest_raw))
                except Exception:
                    conv.lock.release()
                    raise
                return conv
            conv.lock.release()
            logger.info("hermes-agy: history diverged for %s; new agy session", key)
            self._drop(rt, key, conv)

        conv = self._new_conv(rt, key)
        conv.lock.acquire()
        conv.tools = set(specs)
        try:
            rt.select(conv.chan, want_model, effort)
            rt.prompt(conv.chan, flatten(messages))
        except Exception:
            conv.lock.release()
            self._drop(rt, key, conv)
            raise
        return conv

    def _resolve_held(self, rt: AgyRuntime, conv: Conversation, rest_raw: list[dict]) -> None:
        results = {str(m.get("tool_call_id")): _text_of(m.get("content"))
                   for m in rest_raw if m.get("role") == "tool"}
        steer = [_text_of(m.get("content")) for m in rest_raw if m.get("role") == "user"]
        answered = [i for i, call in enumerate(conv.held) if call.call_id in results]
        carrier = answered[-1] if answered else len(conv.held) - 1
        for i, call in enumerate(conv.held):
            is_error = call.call_id not in results
            text = DROPPED_CALL_TEXT if is_error else results[call.call_id]
            if steer and i == carrier:
                text += "\n\n[The user added, while the tool ran:]\n" + "\n\n".join(steer)
            call.answer(text, is_error=is_error)
            rt.release(call)
        conv.held = []

    def _respond(self, rt, conv, model, timeout, norm, stream):
        """Caller holds conv.lock; whoever consumes the turn releases it."""
        if stream:
            return TurnStream(self, rt, conv, model, timeout, norm)
        ok = False
        try:
            text, reasoning = [], []
            events = self._events(rt, conv, timeout)
            while True:
                try:
                    kind, piece = next(events)
                except StopIteration as end:
                    calls, usage, stop = end.value
                    break
                (text if kind == "text" else reasoning).append(piece)
            tool_calls = self._settle(conv, norm, calls, "".join(text))
            ok = True
            return _completion(model, "".join(text), "".join(reasoning), tool_calls, usage, stop)
        finally:
            if not ok:
                self._abandon(rt, conv)
            conv.lock.release()

    @staticmethod
    def _settle(conv, norm, calls, text: str = "") -> list:
        conv.held = calls
        conv.last_used = time.monotonic()
        ids = tuple(c.call_id for c in calls)
        conv.seen = norm + [("assistant", ids, text.strip()) if conv.strict else ("assistant", ids)]
        return [_tool_call(c.call_id, c.name, json.dumps(c.arguments, ensure_ascii=False))
                for c in calls]

    def _events(self, rt: AgyRuntime, conv: Conversation, timeout: float):
        """Yields ("text" | "reasoning", piece); returns (held calls, usage,
        agy's stopReason). Calls it collected are answered if it does not get
        to return them (timeout, agy error, a stream closed half way)."""
        calls: list[HeldCall] = []
        try:
            return (yield from self._collect(rt, conv, timeout, calls))
        except BaseException:
            for call in calls:
                call.answer(ABANDONED_TEXT, is_error=True)
                rt.release(call)
            raise

    def _collect(self, rt: AgyRuntime, conv: Conversation, timeout: float, calls: list):
        q = conv.chan.q
        announced, failed = set(), set()
        deadline = time.monotonic() + timeout
        last_call = 0.0
        arrived = 0
        while True:
            now = time.monotonic()
            if calls and arrived >= len(announced - failed) and now - last_call >= QUIET_S:
                return calls, None, None
            if now >= deadline:
                rt.cancel(conv.chan)
                raise AgyError(f"agy produced no answer within {timeout:.0f}s")
            wait = min(deadline - now, QUIET_S if calls else 1.0)
            try:
                kind, payload = q.get(timeout=max(wait, 0.05))
            except queue.Empty:
                continue
            if kind == "call":
                if payload.cancelled:       # agy withdrew it before Hermes saw it
                    payload.answer("hermes-agy: cancelled", is_error=True)
                    arrived += 1
                    continue
                if payload.name not in conv.tools:
                    # agy lists every tool any request offered; this one did not.
                    payload.answer(f"hermes-agy: tool {payload.name} is not available in this "
                                   "conversation", is_error=True)
                    rt.release(payload)
                    arrived += 1
                    continue
                arrived += 1
                calls.append(payload)
                last_call = time.monotonic()
            elif kind == "update":
                upd = payload.get("update") or {}
                su = upd.get("sessionUpdate")
                content = upd.get("content") or {}
                if su == "agent_message_chunk" and content.get("type") == "text":
                    if content.get("text"):
                        yield "text", content["text"]
                elif su == "agent_thought_chunk" and content.get("type") == "text":
                    if content.get("text"):
                        yield "reasoning", content["text"]
                elif su == "tool_call" and (upd.get("name") or "").startswith(TOOL_PREFIX):
                    announced.add(upd.get("toolCallId"))
                elif su == "tool_call_update" and upd.get("status") == "failed":
                    failed.add(upd.get("toolCallId"))
            elif kind == "end":
                for call in calls:          # cannot happen while agy waits on them
                    call.answer("hermes-agy: turn ended", is_error=True)
                    rt.release(call)
                del calls[:]
                if "error" in payload:
                    err = payload["error"]
                    raise AgyError(f"agy: {err.get('message', err) if isinstance(err, dict) else err}")
                result = payload.get("result") or {}
                stop = result.get("stopReason")
                if stop == "cancelled":
                    raise AgyError("agy: the turn was cancelled")
                return [], result.get("usage") or {}, stop

    def close(self) -> None:
        with self.lock:
            if self.runtime:
                self._drop_all()
                self.runtime.close()
                self.runtime = None


_engines: dict[str, Engine] = {}
_engines_lock = threading.Lock()


def get_engine(auth: str | None = None) -> Engine:
    auth = auth or os.environ.get("HERMES_AGY_AUTH", "oauth")
    with _engines_lock:
        eng = _engines.get(auth)
        if eng is None:
            kwargs = {}
            if os.environ.get("HERMES_AGY_WIRE_LOG"):
                kwargs["wire_log"] = os.environ["HERMES_AGY_WIRE_LOG"]
            eng = _engines[auth] = Engine(auth, runtime_kwargs=kwargs)
        return eng


@atexit.register
def _close_engines() -> None:
    for eng in list(_engines.values()):
        try:
            eng.close()
        except Exception:
            pass


def conversation_key(messages: list[dict], session_id: str | None) -> str:
    if session_id:
        return "hermes:" + session_id
    head = json.dumps(normalize(messages)[:2], ensure_ascii=False, default=str)
    return "anon:" + hashlib.sha1(head.encode("utf-8")).hexdigest()[:16]


class HermesAgyClient:
    """What the profile's create_client returns."""

    HERMES_SKIP_TRANSPORT_WRAP = True
    HERMES_SKIP_ASYNC_WRAP = True

    def __init__(self, *, api_key: str | None = None, base_url: str | None = None,
                 engine: Engine | None = None, **_: Any):
        self.api_key = api_key or "agy-acp"
        self.base_url = base_url or "agy-acp://local"
        self._engine = engine
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.is_closed = False

    def close(self) -> None:
        self.is_closed = True      # the engine and agy outlive any one client

    def _create(self, *, model: str | None = None, messages: list[dict] | None = None,
                tools: list[dict] | None = None, stream: bool = False, timeout: Any = None,
                reasoning_effort: str | None = None, **extra: Any) -> Any:
        messages = list(messages or [])
        engine = self._engine or get_engine()
        t = float(timeout) if isinstance(timeout, (int, float)) and timeout > 0 else DEFAULT_TIMEOUT_S
        completion = engine.complete(
            key=conversation_key(messages, extra.get("_hagy_session_id")),
            messages=messages, tools=tools, model=model,
            effort=extra.get("_hagy_effort") or reasoning_effort, timeout=t, stream=bool(stream))
        return completion
