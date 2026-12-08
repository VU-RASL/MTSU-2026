from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

from fastapi import HTTPException

from .auth import User, error
from .db import Supabase


def obj(value: Any, message: str = "Request body must be a JSON object") -> dict[str, Any]:
    if not isinstance(value, dict):
        raise error(400, message)
    return value


def string(value: Any, field: str, *, maximum: int | None = None) -> str:
    if not isinstance(value, str):
        raise error(400, f"'{field}' must be a string")
    if maximum is not None and len(value.encode()) > maximum:
        raise error(400, f"'{field}' is too long")
    return value


def integer(value: Any, field: str, *, minimum: int | None = None,
            maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise error(400, f"'{field}' must be a whole number")
    if minimum is not None and value < minimum:
        raise error(400, f"'{field}' must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise error(400, f"'{field}' is out of range")
    return value


def required_positive(value: Any, field: str) -> int:
    return integer(value, field, minimum=1, maximum=2147483647)


def timestamp_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def iso_date(value: str) -> str:
    return value[:10]


def user_can_access_assignment(user: User, assignment: dict[str, Any]) -> bool:
    if user.role == "admin":
        return True
    if user.role == "student":
        return assignment.get("student_id") == user.id
    return assignment.get("assigned_by") == user.id


def user_can_manage_assignment(user: User, assignment: dict[str, Any]) -> bool:
    return user.role == "admin" or (
        user.role == "educator" and assignment.get("assigned_by") == user.id
    )


async def assignment(db: Supabase, assignment_id: int) -> dict[str, Any] | None:
    rows = await db.rows(
        "assignments?id=eq." + str(assignment_id) +
        "&select=id,created_at,scenario_id,persona_id,student_id,assigned_by,status,archived_at,class_id,module_id"
    )
    return rows[0] if rows else None


async def lookup_role(db: Supabase, profile_id: str) -> str | None:
    if not re.fullmatch(r"[0-9]{1,18}", profile_id):
        return None
    rows = await db.rows(
        "profiles?profile_key=eq." + db.encode(profile_id) + "&select=role&limit=2"
    )
    return rows[0].get("role") if len(rows) == 1 else None


async def resolve_assignment_context(db: Supabase, user: User, assignment_id: int):
    record = await assignment(db, assignment_id)
    if not record:
        raise error(404, "Assignment not found")
    if not user_can_access_assignment(user, record):
        raise error(403, "Not your assignment")
    if record.get("archived_at") is not None:
        raise error(404, "Assignment not found")
    if not record.get("persona_id"):
        raise error(409, "Assignment needs an approved persona")
    personas = await db.rows(
        f"personas?id=eq.{record['persona_id']}&archived_at=is.null&select=id,created_at,title,data"
    )
    scenarios = await db.rows(
        f"scenarios?id=eq.{record['scenario_id']}&archived_at=is.null&select=id,created_at,title,summary,setting,difficulty,learning_objectives,instructions,patient_situation,required_tasks,estimated_time"
    )
    if not scenarios:
        raise error(409, "Assigned scenario is missing or archived")
    if not personas:
        raise error(409, "Assigned persona is missing or archived")
    return record, personas[0], scenarios[0]


async def rpc_bool(db: Supabase, name: str, args: dict[str, Any]) -> bool:
    return await db.rpc(name, args) is True


def normalize_uuid(raw: str) -> str:
    if not isinstance(raw, str) or not re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", raw
    ):
        raise error(400, "Expected a UUID")
    return raw.lower()
