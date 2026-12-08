from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .auth import CurrentUser
from .db import Supabase
from .realtime import RealtimeEngine, RealtimeError, validate_uuid

router = APIRouter(prefix="/api")


def failure(exc: RealtimeError):
    body: dict[str, Any] = {"error": str(exc)}
    if exc.session_id:
        body["sessionId"] = exc.session_id
    headers = {"Cache-Control": "no-store"}
    if exc.status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(status_code=exc.status, content=body, headers=headers)


def check_json_depth(value: str, maximum: int):
    depth = 0
    quoted = False
    escaped = False
    for char in value:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "{[":
            depth += 1
            if depth > maximum:
                raise RealtimeError(400, "JSON is too deeply nested")
        elif char in "}]":
            depth -= 1
            if depth < 0:
                raise RealtimeError(400, "Invalid JSON")


async def request_object(request: Request, *, max_bytes: int, max_depth: int = 16):
    raw = await request.body()
    if len(raw) > max_bytes:
        raise RealtimeError(413, "Request is too large")
    try:
        text = raw.decode("utf-8")
        check_json_depth(text, max_depth)
        value = json.loads(text)
    except RealtimeError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RealtimeError(400, "Invalid JSON") from exc
    if not isinstance(value, dict):
        raise RealtimeError(400, "Expected a JSON object")
    return value


@router.post("/realtime/session")
async def start_session(request: Request, user: CurrentUser):
    try:
        body = await request_object(request, max_bytes=128 * 1024)
        assignment_id = body.get("assignmentId")
        if isinstance(assignment_id, bool) or not isinstance(assignment_id, int) or not 1 <= assignment_id <= 2147483647:
            raise RealtimeError(400, "assignmentId must be a positive integer")
        request_key = validate_uuid(body.get("requestKey"), "requestKey")
        offer = body.get("sdp")
        if not isinstance(offer, str):
            raise RealtimeError(400, "Missing or invalid sdp")
        if len(offer.encode()) > 65536 or not offer.startswith("v=0") or "\nm=audio " not in offer or "\x00" in offer:
            raise RealtimeError(400, "Expected a bounded audio SDP offer")
        conversation_id = ""
        from_node_id = ""
        if body.get("conversationId") is not None:
            conversation_id = validate_uuid(body["conversationId"], "conversationId")
        if body.get("fromNodeId") is not None:
            if not conversation_id:
                raise RealtimeError(400, "fromNodeId needs a conversationId")
            from_node_id = validate_uuid(body["fromNodeId"], "fromNodeId")
        engine: RealtimeEngine = request.app.state.realtime
        status, result = await engine.start(user, assignment_id, request_key, offer, conversation_id, from_node_id)
        return JSONResponse(status_code=status, content=result, headers={"Cache-Control": "no-store"})
    except RealtimeError as exc:
        return failure(exc)


@router.get("/realtime/session/{session_id}")
async def get_session(session_id: str, request: Request, user: CurrentUser):
    try:
        session_id = validate_uuid(session_id, "sessionId")
        result = await request.app.state.realtime.get(user, session_id)
        return JSONResponse(status_code=200, content=result, headers={"Cache-Control": "no-store"})
    except RealtimeError as exc:
        return failure(exc)


@router.post("/realtime/session/{session_id}/end")
async def end_session(session_id: str, request: Request, user: CurrentUser):
    try:
        session_id = validate_uuid(session_id, "sessionId")
        complete = False
        raw = await request.body()
        if raw:
            body = await request_object(request, max_bytes=128 * 1024)
            complete = body.get("complete") is True
        result = await request.app.state.realtime.end(user, session_id)
        if complete and user.role == "student":
            try:
                result["completed"] = await Supabase().rpc("vera_complete_conversation", {"p_session": session_id}) is True
            except Exception:
                result["completed"] = False
        return JSONResponse(status_code=200, content=result, headers={"Cache-Control": "no-store"})
    except RealtimeError as exc:
        return failure(exc)
