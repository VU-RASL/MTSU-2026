from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from .db import DatabaseError, Supabase

PROFILE_ID = re.compile(r"^[1-9][0-9]{0,17}$")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


@dataclass(frozen=True)
class User:
    id: str
    role: str

    @property
    def educator(self) -> bool:
        return self.role in {"educator", "admin"}


def error(status: int, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail=message)


async def current_user(request: Request) -> User:
    headers = request.headers.getlist("authorization")
    if len(headers) != 1:
        raise error(401, "Login required")
    value = headers[0]
    if len(value) < 8 or len(value) > 8200 or value[:7].lower() != "bearer ":
        raise error(401, "Login required")
    token = value[7:]
    parts = token.split(".")
    if len(parts) != 3 or any(not part or not re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in parts):
        raise error(401, "Login required")

    db = Supabase()
    try:
        auth_user = await db.request("GET", "/auth/v1/user", token=token, auth=True)
        if (not isinstance(auth_user, dict) or "is_anonymous" not in auth_user
                or not isinstance(auth_user["is_anonymous"], bool)):
            raise error(503, "Authentication service unavailable. Please try again.")
        if auth_user["is_anonymous"]:
            raise error(401, "Login required")
        auth_id = auth_user.get("id", "")
        if not isinstance(auth_id, str) or not UUID.fullmatch(auth_id):
            raise error(503, "Authentication service unavailable. Please try again.")
        rows = await db.rows(
            "profiles?auth_user_id=eq." + db.encode(auth_id) + "&select=profile_key,role&limit=2"
        )
        if not rows:
            await db.request("POST", "profiles?on_conflict=auth_user_id", {
                "auth_user_id": auth_id, "role": "student",
            }, minimal=True)
            rows = await db.rows(
                "profiles?auth_user_id=eq." + db.encode(auth_id) + "&select=profile_key,role&limit=2"
            )
    except HTTPException:
        raise
    except DatabaseError as exc:
        if exc.status in (401, 403):
            raise error(401, "Login required") from exc
        if exc.code == "PGRST205":
            raise error(503, "Supabase database schema is not initialized. Apply the project migrations.") from exc
        raise error(503, "Authentication service unavailable. Please try again.") from exc
    if len(rows) != 1:
        raise error(503, "Authentication service unavailable. Please try again.")
    profile_id, role = rows[0].get("profile_key"), rows[0].get("role")
    if not isinstance(profile_id, str) or not PROFILE_ID.fullmatch(profile_id) or role not in {"student", "educator", "admin"}:
        raise error(503, "Authentication service unavailable. Please try again.")
    return User(profile_id, role)


async def educator(user: Annotated[User, Depends(current_user)]) -> User:
    if not user.educator:
        raise error(403, "Educators only")
    return user


CurrentUser = Annotated[User, Depends(current_user)]
EducatorUser = Annotated[User, Depends(educator)]
