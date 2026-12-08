from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import websockets

from .auth import User
from .config import settings
from .db import Supabase
from .logic import assignment, resolve_assignment_context, user_can_access_assignment
from .patient import build_patient_instructions

log = logging.getLogger("vera.realtime")
SAFE_CALL_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
SAFE_API_KEY = re.compile(r"^[A-Za-z0-9_-]{1,1024}$")
COLLECTED_TYPES = {
    "conversation.item.added", "conversation.item.created", "conversation.item.done",
    "input_audio_buffer.committed", "response.output_item.added", "response.output_item.done",
    "response.content_part.added", "response.content_part.done",
    "response.output_audio_transcript.delta", "response.output_audio_transcript.done",
    "response.output_text.delta", "response.output_text.done",
    "conversation.item.input_audio_transcription.delta",
    "conversation.item.input_audio_transcription.completed",
    "conversation.item.input_audio_transcription.failed", "response.created", "response.done",
    "conversation.item.truncated", "conversation.item.deleted",
}


class RealtimeError(Exception):
    def __init__(self, status: int, message: str, session_id: str = ""):
        super().__init__(message)
        self.status = status
        self.session_id = session_id


class CollectorLeaseLost(Exception):
    pass


class OpenAICallError(RealtimeError):
    def __init__(self, message: str, rejected: bool = False, call_id: str = ""):
        super().__init__(502, message)
        self.rejected = rejected
        self.call_id = call_id


def _required_text(value: Any, key: str, maximum: int = 262144) -> str:
    if not isinstance(value, dict) or not isinstance(value.get(key), str):
        raise RealtimeError(502, "Invalid collector event field")
    result = value[key]
    if not result or len(result.encode()) > maximum:
        raise RealtimeError(502, "Collector event field exceeds limit")
    return result


def _copy_text(source: dict[str, Any], target: dict[str, Any], key: str,
               maximum: int, nullable: bool = False):
    if key not in source:
        return
    value = source[key]
    if nullable and value is None:
        target[key] = None
    elif not isinstance(value, str) or len(value.encode()) > maximum:
        raise RealtimeError(502, "Invalid or oversized collector text")
    else:
        target[key] = value


def _copy_number(source: dict[str, Any], target: dict[str, Any], key: str):
    if key not in source:
        return
    value = source[key]
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0 or value > 1e12):
        raise RealtimeError(502, "Invalid usage counter")
    target[key] = value


def _project_usage(source: Any):
    if not isinstance(source, dict):
        raise RealtimeError(502, "Invalid usage object")
    output: dict[str, Any] = {}
    _copy_text(source, output, "type", 32)
    for key in ("total_tokens", "input_tokens", "output_tokens", "seconds"):
        _copy_number(source, output, key)
    for key in ("input_token_details", "output_token_details"):
        details = source.get(key)
        if details is None:
            continue
        if not isinstance(details, dict):
            raise RealtimeError(502, "Invalid usage details")
        filtered: dict[str, Any] = {}
        for counter in ("text_tokens", "audio_tokens", "image_tokens", "cached_tokens", "reasoning_tokens"):
            _copy_number(details, filtered, counter)
        cached = details.get("cached_tokens_details")
        if cached is not None:
            if not isinstance(cached, dict):
                raise RealtimeError(502, "Invalid cached usage")
            counters: dict[str, Any] = {}
            for counter in ("text_tokens", "audio_tokens", "image_tokens"):
                _copy_number(cached, counters, counter)
            filtered["cached_tokens_details"] = counters
        output[key] = filtered
    return output


def _project_part(source: Any):
    if not isinstance(source, dict):
        raise RealtimeError(502, "Invalid content part")
    output = {"type": _required_text(source, "type", 64)}
    for key in ("text", "transcript"):
        if source.get(key) is not None:
            _copy_text(source, output, key, 262144)
    # Deliberately omit audio payloads and all unneeded fields.
    return output


def _project_item(source: Any):
    if not isinstance(source, dict):
        raise RealtimeError(502, "Invalid conversation item")
    result = {"id": _required_text(source, "id", 256)}
    for key in ("type", "role", "status"):
        _copy_text(source, result, key, 64)
    content = source.get("content")
    if content is not None:
        if not isinstance(content, list) or len(content) > 64:
            raise RealtimeError(502, "Invalid item content")
        result["content"] = [_project_part(part) for part in content]
    return result


def project_event(source: Any):
    if not isinstance(source, dict):
        raise RealtimeError(502, "Invalid collector event")
    if len(json.dumps(source, separators=(",", ":")).encode()) > 1024 * 1024:
        raise RealtimeError(502, "Collector event too large")
    output: dict[str, Any] = {
        "event_id": _required_text(source, "event_id", 256),
        "type": _required_text(source, "type", 128),
    }
    for key in ("item_id", "response_id"):
        _copy_text(source, output, key, 256)
    _copy_text(source, output, "previous_item_id", 256, nullable=True)
    for key in ("text", "transcript", "delta"):
        _copy_text(source, output, key, 262144)
    for key in ("content_index", "audio_end_ms"):
        _copy_number(source, output, key)
    if "item" in source:
        output["item"] = _project_item(source["item"])
    if "part" in source:
        output["part"] = _project_part(source["part"])
    if source.get("usage") is not None:
        output["usage"] = _project_usage(source["usage"])
    if "response" in source:
        response = source["response"]
        if not isinstance(response, dict):
            raise RealtimeError(502, "Invalid response object")
        filtered = {"id": _required_text(response, "id", 256)}
        _copy_text(response, filtered, "status", 64)
        _copy_text(response, filtered, "conversation_id", 256, nullable=True)
        if response.get("usage") is not None:
            filtered["usage"] = _project_usage(response["usage"])
        if response.get("output") is not None:
            if not isinstance(response["output"], list) or len(response["output"]) > 64:
                raise RealtimeError(502, "Invalid response output")
            filtered["output"] = [_project_item(item) for item in response["output"]]
        output["response"] = filtered
    return output


class RealtimeCollector:
    """Leased transcript collector. Database RPCs own ordering and deduplication."""

    def __init__(self, session_id: str):
        self.db = Supabase()
        self.session_id = session_id
        self.info: dict[str, Any] = {}
        self.owner = ""
        self.pending: list[dict[str, Any]] = []
        self.pending_bytes = 0
        self.gap = False
        self.dirty_gap = False
        self.stop_requested = False
        self.revoked = False
        self.safe_until = 0.0
        self.renew_at = 0.0
        self.flush_at = 0.0

    async def _rpc(self, name: str, args: dict[str, Any]):
        for attempt in range(2):
            try:
                return await self.db.rpc(name, args)
            except Exception as exc:
                if attempt:
                    raise RealtimeError(503, "Collector database unavailable") from exc
                await asyncio.sleep(0.1)

    async def claim(self):
        began = time.monotonic()
        value = await self._rpc("vera_claim_collector", {"p_session": self.session_id})
        if not isinstance(value, dict) or value.get("acquired") is not True:
            raise CollectorLeaseLost()
        self.info = value
        self.owner = _required_text(value, "owner", 36)
        self.gap = value.get("gap") is True
        self.stop_requested = value.get("stop") is True
        self.safe_until = began + 60
        self.renew_at = time.monotonic() + 15
        self.flush_at = time.monotonic() + 0.25
        return value

    async def heartbeat(self):
        began = time.monotonic()
        value = await self._rpc("vera_collector_heartbeat", {
            "p_session": self.session_id, "p_owner": self.owner,
        })
        if not isinstance(value, dict) or value.get("owned") is not True:
            self.revoked = True
            return False
        self.stop_requested = value.get("stop") is True
        self.safe_until = began + 60
        self.renew_at = time.monotonic() + 15
        return True

    async def owns(self):
        if self.revoked:
            return False
        try:
            return await self.heartbeat()
        except Exception:
            return time.monotonic() < self.safe_until

    def mark_gap(self):
        self.gap = True
        self.dirty_gap = True

    async def accept(self, raw: str):
        if len(raw.encode()) > 1024 * 1024:
            raise RealtimeError(502, "Collector event too large")
        try:
            source = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RealtimeError(502, "Invalid collector JSON") from exc
        if not isinstance(source, dict):
            raise RealtimeError(502, "Invalid collector JSON")
        def ensure_depth(item: Any, depth: int = 0):
            if depth > 32:
                raise RealtimeError(502, "Collector event too deep")
            if isinstance(item, dict):
                for child in item.values():
                    ensure_depth(child, depth + 1)
            elif isinstance(item, list):
                for child in item:
                    ensure_depth(child, depth + 1)
        ensure_depth(source)
        event_type = _required_text(source, "type", 128)
        if event_type == "error":
            self.mark_gap()
            raise RealtimeError(502, "Realtime provider reported an error")
        if event_type not in COLLECTED_TYPES:
            if event_type.startswith("conversation.item.input_audio_transcription."):
                self.mark_gap()
            return
        event = project_event(source)
        byte_count = len(json.dumps(event, separators=(",", ":")).encode())
        if byte_count > 1024 * 1024:
            raise RealtimeError(502, "Projected event too large")
        if len(self.pending) >= 16 or self.pending_bytes + byte_count > 1024 * 1024:
            await self.flush()
        self.pending.append(event)
        self.pending_bytes += byte_count
        await self.tick()

    async def flush(self):
        if not self.pending and not self.dirty_gap:
            return
        result = await self._rpc("vera_collect_events", {
            "p_session": self.session_id, "p_owner": self.owner,
            "p_gap": self.gap, "p_events": self.pending,
        })
        if result is not True:
            self.revoked = True
            raise CollectorLeaseLost()
        self.pending.clear()
        self.pending_bytes = 0
        self.dirty_gap = False
        self.flush_at = time.monotonic() + 0.25

    async def tick(self):
        now = time.monotonic()
        if now >= self.renew_at and not await self.heartbeat():
            raise CollectorLeaseLost()
        if now >= self.flush_at:
            await self.flush()

    async def finish(self, ended: bool, reason: str, gap: bool):
        result = await self._rpc("vera_finish_collection", {
            "p_session": self.session_id, "p_owner": self.owner,
            "p_status": "ended" if ended else "failed", "p_reason": reason,
            "p_gap": bool(gap or self.gap or self.pending),
        })
        if result is not True:
            raise CollectorLeaseLost()
        try:
            await self._rpc("vera_build_conversation_nodes", {"p_session": self.session_id})
        except Exception:
            log.info("Conversation tree build deferred for session %s", self.session_id)

    @staticmethod
    async def recoverable():
        return await Supabase().rpc("vera_recoverable_collectors", {})

    @staticmethod
    async def request_stop(session_id: str):
        await Supabase().rpc("vera_request_realtime_stop", {"p_session": session_id})


@dataclass
class RunningSession:
    session_id: str
    assignment_id: int
    student_id: str
    request_key: str
    offer: str = ""
    answer: str = ""
    call_id: str = ""
    conversation_id: str = ""
    deadline: float = 0
    collector: RealtimeCollector | None = None
    websocket: Any = None
    task: asyncio.Task | None = None
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    shutdown: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)


class RealtimeEngine:
    """Maintains OpenAI Realtime calls using the browser's existing SDP API."""

    def __init__(self):
        self.config = settings()
        self.running: dict[str, RunningSession] = {}
        self.lock = asyncio.Lock()
        self.recovery_task: asyncio.Task | None = None
        self.stopping = False

    async def start_background(self):
        self.recovery_task = asyncio.create_task(self._recover_loop())

    async def shutdown(self):
        self.stopping = True
        if self.recovery_task:
            self.recovery_task.cancel()
            await asyncio.gather(self.recovery_task, return_exceptions=True)
        async with self.lock:
            sessions = list(self.running.values())
            for live in sessions:
                live.shutdown = True
                live.stop_event.set()
        await asyncio.gather(*(live.task for live in sessions if live.task), return_exceptions=True)

    def _validate_provider_config(self):
        if not self.config.openai_api_key or not self.config.openai_realtime_model:
            raise RealtimeError(503, "Configure OPENAI_API_KEY and OPENAI_REALTIME_MODEL")
        if not SAFE_API_KEY.fullmatch(self.config.openai_api_key):
            raise RealtimeError(503, "OpenAI key is missing or invalid")

    async def _db_request(self, method: str, path: str, body: Any = None):
        try:
            return await Supabase().request(method, path, body)
        except Exception as exc:
            raise RealtimeError(503, "Session database unavailable") from exc

    async def _session_row(self, user: User, session_id: str):
        rows = await self._db_request(
            "GET", f"realtime_sessions?id=eq.{session_id}&select=id,assignment_id,student_id,call_id,status,deadline_at"
        )
        if not isinstance(rows, list) or not rows:
            raise RealtimeError(404, "Session not found")
        row = rows[0]
        record = await assignment(Supabase(), row["assignment_id"])
        if not record or record.get("student_id") != row.get("student_id"):
            raise RealtimeError(404, "Session not found")
        if not user_can_access_assignment(user, record):
            raise RealtimeError(403, "Not your session")
        return row, record

    @staticmethod
    def public(row: dict[str, Any]):
        return {"sessionId": row["id"], "status": row["status"], "deadlineAt": row["deadline_at"]}

    async def _change(self, session_id: str, call_id: str, action: str, reason: str | None = None):
        value = await self._db_request("POST", "rpc/vera_change_realtime_setup", {
            "p_id": session_id, "p_call": call_id or None, "p_action": action, "p_reason": reason,
        })
        if value is not True:
            raise RealtimeError(409, "Session state changed during setup")

    async def _create_openai_call(self, offer: str, configuration: dict[str, Any]):
        self._validate_provider_config()
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=5), trust_env=False, follow_redirects=False) as client:
                response = await client.post(
                    "https://api.openai.com/v1/realtime/calls",
                    headers={"Authorization": f"Bearer {self.config.openai_api_key}"},
                    files={
                        "sdp": (None, offer, "application/sdp"),
                        "session": (None, json.dumps(configuration), "application/json"),
                    },
                )
        except httpx.HTTPError as exc:
            raise OpenAICallError("OpenAI call setup failed") from exc
        location = response.headers.get("location", "")
        call_id = ""
        for prefix in ("https://api.openai.com/v1/realtime/calls/", "/v1/realtime/calls/"):
            if location.startswith(prefix):
                candidate = location[len(prefix):]
                if SAFE_CALL_ID.fullmatch(candidate):
                    call_id = candidate
                    break
        answer = response.text
        if response.status_code < 200 or response.status_code >= 300:
            rejected = 400 <= response.status_code < 500 and response.status_code != 408
            raise OpenAICallError("OpenAI call setup failed", rejected=rejected, call_id=call_id)
        if not call_id or not answer.startswith("v=0") or len(answer.encode()) > 65536:
            raise OpenAICallError("OpenAI call setup failed", call_id=call_id)
        return call_id, answer

    async def _hangup(self, call_id: str):
        if not SAFE_CALL_ID.fullmatch(call_id):
            return False
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=5), trust_env=False, follow_redirects=False) as client:
                response = await client.post(
                    f"https://api.openai.com/v1/realtime/calls/{call_id}/hangup",
                    headers={"Authorization": f"Bearer {self.config.openai_api_key}"},
                )
            return 200 <= response.status_code < 300 or response.status_code == 404
        except httpx.HTTPError:
            return False

    async def _connect_sideband(self, live: RunningSession, instructions: str):
        if not SAFE_CALL_ID.fullmatch(live.call_id):
            raise RealtimeError(502, "Invalid Realtime call ID")
        try:
            ws = await websockets.connect(
                f"wss://api.openai.com/v1/realtime?call_id={live.call_id}",
                additional_headers={"Authorization": f"Bearer {self.config.openai_api_key}"},
                open_timeout=5, close_timeout=2, max_size=1024 * 1024,
                ping_interval=20, ping_timeout=20, proxy=None,
            )
        except Exception as exc:
            raise RealtimeError(502, "Realtime monitoring connection failed") from exc
        live.websocket = ws
        update = {
            "event_id": "setup_" + live.session_id,
            "type": "session.update",
            "session": {"type": "realtime", "instructions": instructions},
        }
        await ws.send(json.dumps(update))
        until = time.monotonic() + 10
        while time.monotonic() < until:
            if live.collector:
                await live.collector.tick()
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=0.02)
            except asyncio.TimeoutError:
                continue
            except Exception as exc:
                raise RealtimeError(502, "Realtime monitoring disconnected") from exc
            if isinstance(raw, bytes):
                raise RealtimeError(502, "Unexpected monitoring data")
            try:
                event = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise RealtimeError(502, "Invalid Realtime event") from exc
            event_type = event.get("type") if isinstance(event, dict) else None
            if live.collector:
                await live.collector.accept(raw)
            if event_type == "session.updated":
                session = event.get("session")
                if not isinstance(session, dict) or session.get("instructions") != instructions:
                    raise RealtimeError(502, "Monitoring acknowledgement mismatch")
                if live.collector:
                    await live.collector.flush()
                return
        raise RealtimeError(502, "Monitoring update was not acknowledged")

    async def start(self, user: User, assignment_id: int, request_key: str,
                    offer: str, conversation_id: str = "", from_node_id: str = ""):
        if self.stopping:
            raise RealtimeError(503, "Server is stopping")
        if user.role != "student":
            raise RealtimeError(403, "Students only")
        db = Supabase()
        record = await assignment(db, assignment_id)
        if not record:
            raise RealtimeError(404, "Assignment not found")
        if record.get("student_id") != user.id:
            raise RealtimeError(403, "Not your assignment")
        if record.get("archived_at") is not None:
            raise RealtimeError(409, "Assignment is archived")

        cache_key = user.id + ":" + request_key
        async with self.lock:
            existing = self.running.get(cache_key)
            if existing:
                if not existing.answer:
                    raise RealtimeError(409, "Recovered call has no cached SDP; end it before starting again", existing.session_id)
                if existing.assignment_id != assignment_id or existing.offer != offer:
                    raise RealtimeError(409, "Request key was reused with different input")
                row, _ = await self._session_row(user, existing.session_id)
                if row["status"] != "active" or time.time() >= existing.deadline:
                    raise RealtimeError(409, "Session is no longer active")
                result = self.public(row)
                result.update({"sdp": existing.answer, "conversationId": existing.conversation_id})
                return 200, result
            if len(self.running) >= 5:
                raise RealtimeError(429, "This server is at session capacity")

        self._validate_provider_config()
        record, persona, scenario = await resolve_assignment_context(db, user, assignment_id)
        instructions = build_patient_instructions(record, persona, scenario)
        if conversation_id:
            history = await self._db_request("POST", "rpc/vera_conversation_history", {
                "p_conversation": conversation_id,
                "p_from_node": from_node_id or None,
                "p_student": user.id,
                "p_assignment": assignment_id,
            })
            if not isinstance(history, dict):
                raise RealtimeError(503, "Invalid conversation history response")
            if history.get("code") == "saving":
                raise RealtimeError(409, "Still saving your last call. Try again in a moment.")
            if history.get("code") != "ok":
                raise RealtimeError(404, "Conversation or line not found")
            lines = history.get("lines", [])
            if isinstance(lines, list) and lines:
                header = ("\n\n# Conversation so far\nThis conversation already started: the student paused, or went back "
                          "to an earlier point to try something different. Below is everything said so far on this path, oldest first. "
                          "Treat it as what really happened. Stay consistent with it, do not greet the student again or repeat yourself, "
                          "and continue naturally from the last line. If the last line is the student's, answer it.\n")
                omitted = "(Earlier lines left out.)\n"
                limit = 32 * 1024 - 64
                base = len(instructions["text"].encode()) + len(header.encode()) + len(omitted.encode())
                kept: list[str] = []
                used = 0
                dropped = False
                for line in reversed(lines):
                    if not isinstance(line, dict) or not isinstance(line.get("text"), str):
                        raise RealtimeError(503, "Invalid conversation history")
                    text = line["text"].replace("\n", " ").replace("\r", " ")
                    who = "Student" if line.get("sender") == "student" else "Patient"
                    entry = f"{who}: {text}\n"
                    size = len(entry.encode())
                    if base + used + size > limit:
                        dropped = True
                        break
                    used += size
                    kept.append(entry)
                added = header + (omitted if dropped else "") + "".join(reversed(kept))
                instructions["text"] += added
                instructions["scenario_snapshot"]["instructions"] = instructions["text"]

        reservation = await self._db_request("POST", "rpc/vera_reserve_realtime", {
            "p_student": user.id, "p_assignment": assignment_id, "p_request": request_key,
            "p_model": self.config.openai_realtime_model, "p_voice": "marin",
            "p_version": instructions["version"],
            "p_persona": instructions["persona_snapshot"],
            "p_scenario": instructions["scenario_snapshot"],
        })
        if not isinstance(reservation, dict):
            raise RealtimeError(503, "Invalid session reservation response")
        code = reservation.get("code")
        if code not in (200, 201):
            raise RealtimeError(int(code or 503), str(reservation.get("error", "Unable to reserve session")))
        if reservation.get("created") is not True:
            session = reservation.get("session") or {}
            raise RealtimeError(409, "Request already reserved; recover or end that session before a new attempt", str(session.get("id", "")))
        reserved = reservation.get("session")
        if not isinstance(reserved, dict):
            raise RealtimeError(503, "Invalid session reservation response")
        live = RunningSession(
            session_id=str(reserved["id"]), assignment_id=assignment_id, student_id=user.id,
            request_key=request_key, offer=offer,
            deadline=float(reservation["deadline_epoch"]),
        )
        call_attempted = False
        collector_attempted = False
        try:
            link = await self._db_request("POST", "rpc/vera_attach_conversation", {
                "p_session": live.session_id,
                "p_conversation": conversation_id or None,
                "p_from_node": from_node_id or None,
            })
            if not isinstance(link, dict) or not isinstance(link.get("conversationId"), str):
                raise RealtimeError(503, "Invalid conversation link response")
            live.conversation_id = link["conversationId"]
            config = {
                "type": "realtime", "model": self.config.openai_realtime_model,
                "instructions": instructions["text"], "output_modalities": ["audio"],
                "max_output_tokens": 1024,
                "audio": {
                    "output": {"voice": "marin"},
                    "input": {
                        "transcription": {"model": "gpt-transcribe"},
                        "turn_detection": {"type": "server_vad", "create_response": True, "interrupt_response": True},
                    },
                },
            }
            call_attempted = True
            live.call_id, live.answer = await self._create_openai_call(offer, config)
            await self._change(live.session_id, live.call_id, "bind")
            collector_attempted = True
            live.collector = RealtimeCollector(live.session_id)
            await live.collector.claim()
            await self._connect_sideband(live, instructions["text"])
            await self._change(live.session_id, live.call_id, "activate")
            async with self.lock:
                self.running[cache_key] = live
                live.task = asyncio.create_task(self._watch(live, cache_key))
            row, _ = await self._session_row(user, live.session_id)
            result = self.public(row)
            result.update({"sdp": live.answer, "conversationId": live.conversation_id})
            return 201, result
        except Exception as exc:
            log.warning("Realtime setup failed for session %s (%s)", live.session_id, type(exc).__name__)
            if isinstance(exc, OpenAICallError):
                live.call_id = exc.call_id
            can_hangup = not collector_attempted or (live.collector and await live.collector.owns())
            rejected = isinstance(exc, OpenAICallError) and exc.rejected
            released = can_hangup and (
                not call_attempted or (not live.call_id and rejected)
                or (bool(live.call_id) and await self._hangup(live.call_id))
            )
            if released:
                try:
                    if live.collector:
                        await live.collector.finish(False, "setup_failed", True)
                    else:
                        await self._change(live.session_id, live.call_id, "failed", "setup_failed")
                except Exception:
                    log.error("Realtime setup state repair needed for session %s", live.session_id)
            raise RealtimeError(502, "Session setup failed; inspect session status before retrying", live.session_id) from exc

    async def get(self, user: User, session_id: str):
        row, _ = await self._session_row(user, session_id)
        return self.public(row)

    async def end(self, user: User, session_id: str):
        row, _ = await self._session_row(user, session_id)
        if row["status"] in {"ended", "failed"}:
            return self.public(row)
        if not row.get("call_id"):
            raise RealtimeError(409, "Setup outcome is unresolved")
        await RealtimeCollector.request_stop(session_id)
        live = next((item for item in self.running.values() if item.session_id == session_id), None)
        if live:
            live.stop_event.set()
            try:
                await asyncio.wait_for(live.done.wait(), timeout=25)
            except asyncio.TimeoutError:
                raise RealtimeError(503, "Termination pending; retry ending this session")
            final, _ = await self._session_row(user, session_id)
            if final["status"] in {"ended", "failed"}:
                return self.public(final)
            raise RealtimeError(503, "Termination pending; retry ending this session")
        until = time.monotonic() + 25
        while time.monotonic() < until:
            await asyncio.sleep(0.5)
            saved, _ = await self._session_row(user, session_id)
            if saved["status"] in {"ended", "failed"}:
                return self.public(saved)
        raise RealtimeError(503, "Termination requested; retry after collector recovery")

    async def _watch(self, live: RunningSession, cache_key: str):
        reason = "monitor_lost"
        ended = False
        gap = False
        try:
            while True:
                if live.collector:
                    await live.collector.tick()
                if live.stop_event.is_set() or (live.collector and live.collector.stop_requested):
                    reason = "server_shutdown" if live.shutdown else "client_end"
                    ended = not live.shutdown
                    break
                if time.time() >= live.deadline:
                    reason = "deadline"
                    ended = True
                    break
                try:
                    raw = await asyncio.wait_for(live.websocket.recv(), timeout=0.02)
                except asyncio.TimeoutError:
                    continue
                if isinstance(raw, bytes):
                    raise RealtimeError(502, "Unexpected monitoring data")
                await live.collector.accept(raw)
        except CollectorLeaseLost:
            await self._finish_runtime(live, cache_key)
            return
        except Exception:
            gap = True
            if live.collector:
                live.collector.mark_gap()
            log.warning("Transcript collection interrupted for session %s", live.session_id)

        try:
            if live.collector:
                try:
                    await live.collector.flush()
                except CollectorLeaseLost:
                    raise
                except Exception:
                    gap = True
                if not await live.collector.owns():
                    raise CollectorLeaseLost()
            if await self._hangup(live.call_id):
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    try:
                        raw = await asyncio.wait_for(live.websocket.recv(), timeout=0.02)
                    except asyncio.TimeoutError:
                        continue
                    except Exception:
                        break
                    if isinstance(raw, str) and live.collector:
                        try:
                            await live.collector.accept(raw)
                        except CollectorLeaseLost:
                            raise
                        except Exception:
                            gap = True
                            break
                if live.collector:
                    try:
                        await live.collector.flush()
                    except CollectorLeaseLost:
                        raise
                    except Exception:
                        gap = True
                    await live.collector.finish(ended, reason, gap)
        except CollectorLeaseLost:
            log.info("Realtime collector lease changed for session %s", live.session_id)
        except Exception:
            log.warning("Realtime collection recovery needed for session %s", live.session_id)
        await self._finish_runtime(live, cache_key)

    async def _finish_runtime(self, live: RunningSession, cache_key: str):
        if live.websocket:
            try:
                await live.websocket.close()
            except Exception:
                pass
        live.done.set()
        async with self.lock:
            if self.running.get(cache_key) is live:
                self.running.pop(cache_key, None)

    async def _recover_loop(self):
        while not self.stopping:
            try:
                if self.config.openai_api_key:
                    recoverable = await RealtimeCollector.recoverable()
                    if isinstance(recoverable, list):
                        for session_id in recoverable[:5]:
                            async with self.lock:
                                if self.stopping or len(self.running) >= 5:
                                    break
                                if any(x.session_id == session_id for x in self.running.values()):
                                    continue
                            live = None
                            try:
                                collector = RealtimeCollector(session_id)
                                saved = await collector.claim()
                                live = RunningSession(
                                    session_id=session_id,
                                    assignment_id=int(saved["assignmentId"]),
                                    student_id=str(saved["studentId"]),
                                    request_key=str(saved["requestKey"]),
                                    call_id=str(saved["callId"]),
                                    conversation_id="", deadline=float(saved["deadlineEpoch"]),
                                    collector=collector,
                                )
                                collector.mark_gap()
                                cache_key = live.student_id + ":" + live.request_key
                                if time.time() >= live.deadline or collector.stop_requested:
                                    if await collector.owns() and await self._hangup(live.call_id):
                                        await collector.finish(True, "client_end" if collector.stop_requested else "deadline", True)
                                    continue
                                await self._connect_sideband(live, str(saved.get("instructions", "")))
                                if saved.get("status") == "starting":
                                    await self._change(session_id, live.call_id, "activate")
                                async with self.lock:
                                    self.running[cache_key] = live
                                    live.task = asyncio.create_task(self._watch(live, cache_key))
                            except CollectorLeaseLost:
                                pass
                            except Exception:
                                if live and live.collector and await live.collector.owns():
                                    if await self._hangup(live.call_id):
                                        try:
                                            await live.collector.finish(False, "monitor_lost", True)
                                        except Exception:
                                            pass
                                log.info("Realtime recovery deferred for session %s", session_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.info("Realtime recovery scan unavailable")
            await asyncio.sleep(5)


def validate_uuid(value: Any, field: str):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        value,
    ):
        raise RealtimeError(400, f"Missing or invalid {field}")
    return value.lower()
