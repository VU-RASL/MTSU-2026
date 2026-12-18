from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Body, Response

from .auth import CurrentUser, EducatorUser, User, error
from .db import Supabase
from .logic import (
    assignment, lookup_role, normalize_uuid, obj, required_positive, string,
    resolve_assignment_context, timestamp_now, user_can_access_assignment,
    user_can_manage_assignment,
)

router = APIRouter(prefix="/api")

ASSIGNMENT_COLUMNS = "id,created_at,scenario_id,persona_id,student_id,assigned_by,status,archived_at,class_id,module_id"
RESULT_COLUMNS = "id,created_at,assignment_id,student_id,transcript,auto_score,educator_score,educator_feedback,reviewed_by,reviewed_at"
CLASS_SELECT = "select=id,created_at,course_code,section,owner_id,class_members(student_id),class_modules(module_id)"


def assignment_json(row: dict[str, Any]):
    return {
        "id": row["id"], "createdAt": row["created_at"],
        "scenarioId": row["scenario_id"], "personaId": row.get("persona_id"),
        "archived": row.get("archived_at") is not None,
        "studentId": row["student_id"], "assignedBy": row.get("assigned_by"),
        "status": row["status"], "classId": row.get("class_id"), "moduleId": row.get("module_id"),
    }


def result_json(row: dict[str, Any]):
    return {
        "id": row["id"], "createdAt": row["created_at"],
        "assignmentId": row["assignment_id"], "studentId": row["student_id"],
        "transcript": row["transcript"], "autoScore": row.get("auto_score"),
        "educatorScore": row.get("educator_score"),
        "educatorFeedback": row.get("educator_feedback") or "",
        "reviewedBy": row.get("reviewed_by"), "reviewedAt": row.get("reviewed_at"),
    }


def class_json(row: dict[str, Any]):
    return {
        "id": row["id"], "courseCode": row.get("course_code", ""),
        "section": row.get("section", ""), "createdAt": row["created_at"],
        "studentIds": [item["student_id"] for item in row.get("class_members", [])],
        "moduleIds": [item["module_id"] for item in row.get("class_modules", [])],
    }


def module_json(row: dict[str, Any]):
    return {"id": row["id"], "name": row["name"], "scenarioId": row["scenario_id"],
            "personaId": row["persona_id"], "createdAt": row["created_at"]}


async def assert_class_owner(db: Supabase, user: User, class_id: int):
    rows = await db.rows(f"classes?id=eq.{class_id}&select=owner_id")
    if not rows or (user.role != "admin" and rows[0].get("owner_id") != user.id):
        raise error(404, "Class not found")


async def assert_module_owner(db: Supabase, user: User, module_id: int):
    rows = await db.rows(f"modules?id=eq.{module_id}&archived_at=is.null&select=created_by")
    if not rows or (user.role != "admin" and rows[0].get("created_by") != user.id):
        raise error(404, "Module not found")


def rpc_counts(value: Any):
    if not isinstance(value, dict):
        return {}
    return {key: value[key] for key in ("created", "removed", "kept") if key in value}


async def is_student(db: Supabase, student_id: str):
    if not re.fullmatch(r"[0-9]{1,18}", student_id):
        return False
    rows = await db.rows(
        "profiles?profile_key=eq." + db.encode(student_id) + "&role=eq.student&select=profile_key"
    )
    return len(rows) == 1


@router.get("/students")
async def list_students(user: EducatorUser):
    rows = await Supabase().rows("profiles?role=eq.student&select=profile_key,email,name&order=email.asc.nullslast,id.asc")
    return [{"id": r.get("profile_key", ""), "email": r.get("email") or "", "name": r.get("name") or ""} for r in rows]


@router.get("/modules")
async def list_modules(user: EducatorUser):
    path = "modules?archived_at=is.null&select=id,name,scenario_id,persona_id,created_at&order=created_at.desc,id.desc"
    if user.role != "admin":
        path += "&created_by=eq." + Supabase.encode(user.id)
    rows = await Supabase().rows(path)
    return [module_json(row) for row in rows]


@router.post("/modules", status_code=201)
async def create_module(user: EducatorUser, body: Any = Body(...)):
    obj(body)
    name = body.get("name")
    if not isinstance(name, str):
        raise error(400, "'name' is required (up to 200 characters)")
    name = name.strip()
    if not name or len(name.encode()) > 200:
        raise error(400, "'name' is required (up to 200 characters)")
    scenario_id = required_positive(body.get("scenarioId"), "scenarioId")
    persona_id = required_positive(body.get("personaId"), "personaId")
    db = Supabase()
    if not await db.rows(f"scenarios?id=eq.{scenario_id}&archived_at=is.null&select=id"):
        raise error(400, "Scenario not found")
    if not await db.rows(f"personas?id=eq.{persona_id}&archived_at=is.null&select=id"):
        raise error(400, "Persona not found")
    rows = await db.request("POST", "modules?select=id,name,scenario_id,persona_id,created_at", {
        "name": name, "scenario_id": scenario_id, "persona_id": persona_id, "created_by": user.id,
    })
    if not isinstance(rows, list) or len(rows) != 1:
        raise error(503, "Unable to create module")
    return module_json(rows[0])


@router.delete("/modules/{module_id}")
async def delete_module(module_id: int, user: EducatorUser):
    db = Supabase()
    await assert_module_owner(db, user, module_id)
    return rpc_counts(await db.rpc("vera_delete_module", {"p_module": module_id}))


@router.get("/classes")
async def list_classes(user: EducatorUser):
    path = f"classes?{CLASS_SELECT}&order=created_at.desc,id.desc"
    if user.role != "admin":
        path += "&owner_id=eq." + Supabase.encode(user.id)
    rows = await Supabase().rows(path)
    return [class_json(row) for row in rows]


@router.post("/classes", status_code=201)
async def create_class(user: EducatorUser, body: Any = Body(...)):
    obj(body)
    course = body.get("courseCode")
    if not isinstance(course, str):
        raise error(400, "'courseCode' is required (up to 100 characters)")
    course = course.strip()
    if not course or len(course.encode()) > 100:
        raise error(400, "'courseCode' is required (up to 100 characters)")
    section = body.get("section", "")
    if not isinstance(section, str) or len(section.encode()) > 100:
        raise error(400, "'section' must be text (up to 100 characters)")
    section = section.strip()
    student_ids = body.get("studentIds", [])
    if not isinstance(student_ids, list):
        raise error(400, "'studentIds' must be a list")
    db = Supabase()
    for student_id in student_ids:
        if not isinstance(student_id, str) or not await is_student(db, student_id):
            raise error(400, f"Not a student account: {student_id}")
    created = await db.request("POST", "classes?select=id", {
        "course_code": course, "section": section, "owner_id": user.id,
    })
    if not isinstance(created, list) or len(created) != 1:
        raise error(503, "Unable to create class")
    class_id = created[0]["id"]
    for student_id in student_ids:
        await db.rpc("vera_add_class_member", {"p_class": class_id, "p_student": student_id})
    rows = await db.rows(f"classes?id=eq.{class_id}&{CLASS_SELECT}")
    if not rows:
        raise error(503, "Unable to read the created class")
    return class_json(rows[0])


@router.delete("/classes/{class_id}")
async def delete_class(class_id: int, user: EducatorUser):
    db = Supabase()
    await assert_class_owner(db, user, class_id)
    return rpc_counts(await db.rpc("vera_delete_class", {"p_class": class_id}))


@router.post("/classes/{class_id}/students")
async def add_class_student(class_id: int, user: EducatorUser, body: Any = Body(...)):
    obj(body)
    student_id = body.get("studentId")
    if not isinstance(student_id, str) or not student_id.strip() or len(student_id) > 18:
        raise error(400, "'studentId' is required")
    student_id = student_id.strip()
    db = Supabase()
    await assert_class_owner(db, user, class_id)
    if not await is_student(db, student_id):
        raise error(400, "Not a student account")
    return rpc_counts(await db.rpc("vera_add_class_member", {"p_class": class_id, "p_student": student_id}))


@router.delete("/classes/{class_id}/students/{student_id}")
async def remove_class_student(class_id: int, student_id: str, user: EducatorUser):
    if not re.fullmatch(r"[0-9]{1,18}", student_id):
        raise error(400, "Invalid student ID")
    db = Supabase()
    await assert_class_owner(db, user, class_id)
    return rpc_counts(await db.rpc("vera_remove_class_member", {"p_class": class_id, "p_student": student_id}))


@router.post("/classes/{class_id}/modules")
async def assign_class_module(class_id: int, user: EducatorUser, body: Any = Body(...)):
    obj(body)
    module_id = required_positive(body.get("moduleId"), "moduleId")
    db = Supabase()
    await assert_class_owner(db, user, class_id)
    await assert_module_owner(db, user, module_id)
    return rpc_counts(await db.rpc("vera_assign_module_to_class", {"p_class": class_id, "p_module": module_id}))


@router.delete("/classes/{class_id}/modules/{module_id}")
async def unassign_class_module(class_id: int, module_id: int, user: EducatorUser):
    db = Supabase()
    await assert_class_owner(db, user, class_id)
    return rpc_counts(await db.rpc("vera_unassign_module_from_class", {"p_class": class_id, "p_module": module_id}))


@router.get("/assignments")
async def list_assignments(user: CurrentUser, studentId: str | None = None,
                           status: str | None = None, scenarioId: str | None = None):
    statuses = {"assigned", "in_progress", "completed", "reviewed"}
    if status is not None and status not in statuses:
        raise error(400, "'status' must be assigned, in_progress, completed or reviewed")
    scenario_id = None
    if scenarioId is not None:
        if not scenarioId.isdecimal() or int(scenarioId) < 1 or int(scenarioId) > 2147483647:
            raise error(400, "'scenarioId' must be a positive whole number")
        scenario_id = int(scenarioId)
    params = [f"select={ASSIGNMENT_COLUMNS}", "order=created_at.desc,id.desc"]
    if user.role == "student":
        params.append("student_id=eq." + Supabase.encode(user.id))
    elif studentId:
        params.append("student_id=eq." + Supabase.encode(studentId))
    if status:
        params.append("status=eq." + Supabase.encode(status))
    if scenario_id:
        params.append(f"scenario_id=eq.{scenario_id}")
    if user.role == "educator":
        params.append("assigned_by=eq." + Supabase.encode(user.id))
    rows = await Supabase().rows("assignments?" + "&".join(params))
    return [assignment_json(row) for row in rows]


@router.post("/assignments", status_code=201)
async def create_assignment(user: EducatorUser, body: Any = Body(...)):
    obj(body)
    scenario_id = required_positive(body.get("scenarioId"), "scenarioId")
    persona_id = required_positive(body.get("personaId"), "personaId")
    student = body.get("studentId")
    if isinstance(student, int) and not isinstance(student, bool):
        student = str(student)
    if not isinstance(student, str) or not student:
        raise error(400, "'studentId' is required")
    db = Supabase()
    if await lookup_role(db, student) != "student":
        raise error(400, "'studentId' must be the id of a student in profiles")
    if not await db.rows(f"scenarios?id=eq.{scenario_id}&archived_at=is.null&select=id"):
        raise error(400, "Selected scenario is missing or archived")
    if not await db.rows(f"personas?id=eq.{persona_id}&archived_at=is.null&select=id"):
        raise error(400, "Selected persona is missing or archived")
    rows = await db.request("POST", f"assignments?{ASSIGNMENT_COLUMNS}", {
        "scenario_id": scenario_id, "persona_id": persona_id,
        "student_id": student, "assigned_by": user.id, "status": "assigned",
    })
    if not isinstance(rows, list) or len(rows) != 1:
        raise error(503, "Unable to create assignment")
    return assignment_json(rows[0])


@router.get("/assignments/{assignment_id}")
async def get_assignment(assignment_id: int, user: CurrentUser):
    record = await assignment(Supabase(), assignment_id)
    if not record:
        raise error(404, "Assignment not found")
    if not user_can_access_assignment(user, record):
        raise error(403, "Not your assignment")
    return assignment_json(record)


@router.put("/assignments/{assignment_id}")
async def update_assignment(assignment_id: int, user: CurrentUser, body: Any = Body(...)):
    obj(body)
    status = body.get("status")
    if not isinstance(status, str):
        raise error(400, "'status' is required")
    if status not in {"assigned", "in_progress", "completed", "reviewed"}:
        raise error(400, "'status' must be assigned, in_progress, completed or reviewed")
    db = Supabase()
    record = await assignment(db, assignment_id)
    if not record:
        raise error(404, "Assignment not found")
    if not user_can_access_assignment(user, record):
        raise error(403, "Not your assignment")
    if user.role == "student" and status != "in_progress":
        raise error(403, "Students can only set status to in_progress")
    if user.role == "student" and record["status"] in {"completed", "reviewed"}:
        return assignment_json(record)
    rows = await db.request("PATCH", f"assignments?id=eq.{assignment_id}&select={ASSIGNMENT_COLUMNS}", {"status": status})
    if not isinstance(rows, list) or not rows:
        raise error(404, "Assignment not found")
    return assignment_json(rows[0])


@router.delete("/assignments/{assignment_id}", status_code=204)
async def delete_assignment(assignment_id: int, user: EducatorUser):
    db = Supabase()
    record = await assignment(db, assignment_id)
    if not record:
        raise error(404, "Assignment not found")
    if not user_can_manage_assignment(user, record):
        raise error(403, "Not your assignment")
    rows = await db.request("DELETE", f"assignments?id=eq.{assignment_id}&select=id")
    if not rows:
        raise error(404, "Assignment not found")
    return Response(status_code=204)


def validate_transcript(body: Any):
    obj(body)
    turns = body.get("transcript")
    if not isinstance(turns, list):
        raise error(400, "'transcript' must be a list of turns")
    for turn in turns:
        if not isinstance(turn, dict):
            raise error(400, "Every transcript turn must be an object")
        if not isinstance(turn.get("role"), str) or turn["role"] not in {"student", "patient"}:
            raise error(400, "Every transcript turn needs a 'role' of \"student\" or \"patient\"")
        if not isinstance(turn.get("text"), str):
            raise error(400, "Every transcript turn needs 'text'")
    auto_score = body.get("autoScore")
    if auto_score is not None and not isinstance(auto_score, dict):
        raise error(400, "'autoScore' must be an object or null")
    return turns, auto_score


@router.get("/assignments/{assignment_id}/results")
async def list_results(assignment_id: int, user: CurrentUser):
    db = Supabase()
    record = await assignment(db, assignment_id)
    if not record:
        raise error(404, "Assignment not found")
    if not user_can_access_assignment(user, record):
        raise error(403, "Not your assignment")
    rows = await db.rows(f"session_results?assignment_id=eq.{assignment_id}&select={RESULT_COLUMNS}&order=created_at.asc,id.asc")
    return [result_json(row) for row in rows]


@router.post("/assignments/{assignment_id}/results", status_code=201)
async def submit_result(assignment_id: int, user: CurrentUser, body: Any = Body(...)):
    db = Supabase()
    record = await assignment(db, assignment_id)
    if not record:
        raise error(404, "Assignment not found")
    if not user_can_access_assignment(user, record):
        raise error(403, "Not your assignment")
    transcript, auto_score = validate_transcript(body)
    rows = await db.request("POST", f"session_results?{RESULT_COLUMNS}", {
        "assignment_id": assignment_id, "student_id": record["student_id"],
        "transcript": transcript, "auto_score": auto_score,
    })
    if not isinstance(rows, list) or len(rows) != 1:
        raise error(503, "Unable to save result")
    await db.request("PATCH", f"assignments?id=eq.{assignment_id}&select=id", {"status": "completed"})
    return result_json(rows[0])


async def get_result_and_assignment(db: Supabase, result_id: int):
    rows = await db.rows(f"session_results?id=eq.{result_id}&select={RESULT_COLUMNS}")
    if not rows:
        raise error(404, "Result not found")
    result = rows[0]
    record = await assignment(db, result["assignment_id"])
    if not record or record["student_id"] != result["student_id"]:
        raise error(404, "Result not found")
    return result, record


@router.get("/results/{result_id}")
async def get_result(result_id: int, user: CurrentUser):
    result, record = await get_result_and_assignment(Supabase(), result_id)
    if not user_can_access_assignment(user, record):
        raise error(403, "Not your result")
    return result_json(result)


@router.put("/results/{result_id}/review")
async def review_result(result_id: int, user: EducatorUser, body: Any = Body(...)):
    obj(body)
    if "educatorScore" not in body and "educatorFeedback" not in body:
        raise error(400, "Send 'educatorScore', 'educatorFeedback', or both")
    patch: dict[str, Any] = {"reviewed_by": user.id, "reviewed_at": timestamp_now()}
    if "educatorScore" in body:
        score = body["educatorScore"]
        if score is not None and (isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 100):
            raise error(400, "'educatorScore' must be a number from 0 to 100, or null")
        patch["educator_score"] = score
    if "educatorFeedback" in body:
        patch["educator_feedback"] = string(body["educatorFeedback"], "educatorFeedback")
    db = Supabase()
    result, record = await get_result_and_assignment(db, result_id)
    if not user_can_manage_assignment(user, record):
        raise error(403, "Not your result")
    rows = await db.request("PATCH", f"session_results?id=eq.{result_id}&select={RESULT_COLUMNS}", patch)
    if not isinstance(rows, list) or not rows:
        raise error(404, "Result not found")
    await db.request("PATCH", f"assignments?id=eq.{record['id']}&select=id", {"status": "reviewed"})
    return result_json(rows[0])


@router.get("/assignments/{assignment_id}/context")
async def assignment_context(assignment_id: int, user: CurrentUser):
    record, persona, scenario = await resolve_assignment_context(Supabase(), user, assignment_id)
    return {"assignmentId": record["id"], "scenarioId": scenario["id"], "personaId": persona["id"]}


@router.get("/assignments/{assignment_id}/instructions")
async def assignment_instructions(assignment_id: int, user: EducatorUser):
    from .patient import build_patient_instructions
    db = Supabase()
    record, persona, scenario = await resolve_assignment_context(db, user, assignment_id)
    result = build_patient_instructions(record, persona, scenario)
    return {"assignmentId": record["id"], "instructionVersion": result["version"], "instructions": result["text"]}


async def sync_conversations(db: Supabase, assignment_id: int):
    try:
        await db.rpc("vera_sync_assignment_conversations", {"p_assignment": assignment_id})
    except Exception:
        # The C++ backend treats sync as best-effort for conversation reads.
        return


@router.get("/assignments/{assignment_id}/conversations")
async def list_conversations(assignment_id: int, user: CurrentUser):
    db = Supabase()
    record = await assignment(db, assignment_id)
    if not record:
        raise error(404, "Assignment not found")
    if not user_can_access_assignment(user, record):
        raise error(403, "Not your assignment")
    await sync_conversations(db, assignment_id)
    rows = await db.rows(
        "conversations?assignment_id=eq." + str(assignment_id) +
        "&select=id,assignment_id,status,created_at,updated_at,completed_at,dialogue_nodes!dialogue_nodes_conversation_id_fkey(count)"
        "&order=created_at.desc,id.desc"
    )
    out = []
    for row in rows:
        relation = row.get("dialogue_nodes") or []
        count = relation[0].get("count", 0) if relation else 0
        out.append({
            "id": row["id"], "assignmentId": assignment_id, "status": row["status"],
            "createdAt": row["created_at"], "updatedAt": row["updated_at"],
            "completedAt": row.get("completed_at"), "lineCount": max(0, count - 1),
        })
    return out


@router.get("/conversations/{conversation_id}/tree")
async def conversation_tree(conversation_id: str, user: CurrentUser):
    conversation_id = normalize_uuid(conversation_id)
    db = Supabase()
    query = f"conversations?id=eq.{conversation_id}&select=id,assignment_id,status,created_at,completed_at,root_node_id,active_node_id"
    rows = await db.rows(query)
    if not rows:
        raise error(404, "Conversation not found")
    conversation = rows[0]
    record = await assignment(db, conversation["assignment_id"])
    if not record or not user_can_access_assignment(user, record):
        raise error(404, "Conversation not found")
    await sync_conversations(db, record["id"])
    rows = await db.rows(query)
    if not rows:
        raise error(404, "Conversation not found")
    conversation = rows[0]
    nodes = await db.rows(
        f"dialogue_nodes?conversation_id=eq.{conversation_id}&select=id,parent_id,sender,text,created_at,status,item_id&order=created_at.asc,id.asc"
    )
    children: dict[str, list[str]] = {}
    for node in nodes:
        if node.get("parent_id"):
            children.setdefault(node["parent_id"], []).append(node["id"])
    output_nodes = {}
    for node in nodes:
        node_id = node["id"]
        output_nodes[node_id] = {
            "id": node_id, "parentId": node.get("parent_id"), "sender": node["sender"],
            "text": node["text"], "timestamp": node["created_at"], "status": node["status"],
            "itemId": node.get("item_id"), "childrenIds": children.get(node_id, []),
        }
    return {
        "conversationId": conversation_id, "assignmentId": record["id"],
        "scenarioId": record["scenario_id"], "status": conversation["status"],
        "createdAt": conversation["created_at"], "completedAt": conversation.get("completed_at"),
        "rootNodeId": conversation.get("root_node_id"), "activeNodeId": conversation.get("active_node_id"),
        "nodes": output_nodes,
    }
