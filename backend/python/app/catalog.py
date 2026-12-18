from __future__ import annotations

from copy import deepcopy
from typing import Any

from fastapi import APIRouter, Body, Response

from .auth import CurrentUser, EducatorUser, error
from .db import Supabase
from .logic import integer, obj, string, timestamp_now

router = APIRouter(prefix="/api")
MISSING = object()


PERSONA_DEFAULTS: dict[str, Any] = {
    "id": 0, "createdAt": "", "title": "", "summary": "", "color": "",
    "metadata": {"contentWarnings": []},
    "identity": {"name": "", "age": -1, "ethnicity": "", "sex": "", "gender": "", "sexualOrientation": ""},
    "presentation": {"affect": "", "speech": "", "misc": ""},
    "health": {
        "chiefComplaint": "", "diagnosis": {"actual": "", "differential": []},
        "historyOfPresentIllness": {"medicationsAndAllergies": []},
        "pastMedicalHistory": [], "familyMedicalHistory": [], "psychiatricProfile": "",
    },
    "goals": [], "challenges": [], "thoughtsAndFeelings": [], "tasksAndActivities": [],
    "influencesAndSupports": [], "socialHistory": [], "culturalComponents": [],
    "emotionalWellbeing": [], "socialDeterminantsOfHealth": [], "promptsAndSpecialInstructions": [],
}

PERSONA_STRINGS = [
    "title", "summary", "color", "identity.name", "identity.ethnicity", "identity.sex",
    "identity.gender", "identity.sexualOrientation", "presentation.affect", "presentation.speech",
    "presentation.misc", "health.chiefComplaint", "health.diagnosis.actual", "health.psychiatricProfile",
]
PERSONA_LISTS = [
    "metadata.contentWarnings", "health.diagnosis.differential",
    "health.historyOfPresentIllness.medicationsAndAllergies", "health.pastMedicalHistory",
    "health.familyMedicalHistory", "goals", "challenges", "thoughtsAndFeelings", "tasksAndActivities",
    "influencesAndSupports", "socialHistory", "culturalComponents", "emotionalWellbeing",
    "socialDeterminantsOfHealth", "promptsAndSpecialInstructions",
]


def at_path(value: dict[str, Any], path: str, default=MISSING):
    current: Any = value
    for key in path.split("."):
        if not isinstance(current, dict) or key not in current:
            return default
        current = current[key]
    return current


def put_path(value: dict[str, Any], path: str, content: Any):
    keys = path.split(".")
    current = value
    for key in keys[:-1]:
        current = current.setdefault(key, {})
    current[keys[-1]] = content


def apply_persona(body: Any, target: dict[str, Any]) -> dict[str, Any]:
    obj(body)
    for path in PERSONA_STRINGS:
        val = at_path(body, path)
        if val is not MISSING:
            if not isinstance(val, str):
                raise error(400, f"'{path}' must be a string")
            put_path(target, path, val)
    age = at_path(body, "identity.age")
    if age is not MISSING:
        if isinstance(age, bool) or not isinstance(age, int):
            raise error(400, "'identity.age' must be an integer")
        put_path(target, "identity.age", age)
    for path in PERSONA_LISTS:
        val = at_path(body, path)
        if val is MISSING:
            continue
        if isinstance(val, str):
            items = [val] if val else []
        elif isinstance(val, list) and all(isinstance(item, str) for item in val):
            items = val
        else:
            raise error(400, f"'{path}' must be a list of strings")
        put_path(target, path, items)
    if not target.get("title"):
        raise error(400, "'title' is required")
    return target


def persona_row(row: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(PERSONA_DEFAULTS)
    data = row.get("data") or {}
    def merge(target: dict[str, Any], source: dict[str, Any]):
        for key, value in source.items():
            if key not in target:
                continue
            if isinstance(target[key], dict) and isinstance(value, dict):
                merge(target[key], value)
            else:
                target[key] = value
    if isinstance(data, dict):
        merge(out, data)
    out["id"] = row["id"]
    out["createdAt"] = str(row["created_at"])[:10]
    out["title"] = row["title"]
    return out


def persona_payload(persona: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in persona.items() if k not in {"id", "createdAt", "title"}}


@router.get("/personas/schema")
async def persona_schema():
    rows = [
        ("title", "Persona Title", "A descriptive title of this persona.", "text", "Persona Details", "", True, False),
        ("summary", "Persona Summary", "A brief summary of the persona's key details.", "textarea", "Persona Details", "", False, False),
        ("metadata.contentWarnings", "Content Warnings", "Specific warnings about sensitive or triggering content associated with the persona, helping to ensure safe and informed interactions.", "textarea", "Safety Notes", "Important context to support safe and informed interactions.", False, True),
        ("presentation.affect", "Affect", "Details the persona's emotional state or mood.", "textarea", "Presentation & Behavior", "Describes how the persona presents and behaves.", False, False),
        ("presentation.speech", "Speech", "Details how the persona communicates verbally.", "textarea", "Presentation & Behavior", "Describes how the persona presents and behaves.", False, False),
        ("presentation.misc", "Misc", "Additional behaviors or characteristics not covered elsewhere.", "textarea", "Presentation & Behavior", "Describes how the persona presents and behaves.", False, False),
        ("identity.name", "Name", "The persona's name.", "text", "Identity", "Information about the persona's identity.", False, False),
        ("identity.age", "Age", "The persona's age.", "number", "Identity", "Information about the persona's identity.", False, False),
        ("identity.ethnicity", "Ethnicity", "The persona's ethnicity.", "text", "Identity", "Information about the persona's identity.", False, False),
        ("identity.sex", "Sex", "Sex assigned at birth.", "text", "Identity", "Information about the persona's identity.", False, False),
        ("identity.gender", "Gender", "The persona's gender identity.", "text", "Identity", "Information about the persona's identity.", False, False),
        ("identity.sexualOrientation", "Sexual Orientation", "The persona's sexual orientation.", "text", "Identity", "Information about the persona's identity.", False, False),
        ("health.chiefComplaint", "Chief Complaint", "The main reason the persona is seeking care.", "textarea", "Health", "Details about the persona's health.", False, False),
        ("health.diagnosis.differential", "Differential", "Possible diagnoses being considered.", "textarea", "Diagnosis", "Information about the persona's diagnoses.", False, True),
        ("health.diagnosis.actual", "Actual", "The confirmed diagnosis.", "textarea", "Diagnosis", "Information about the persona's diagnoses.", False, False),
        ("health.historyOfPresentIllness.medicationsAndAllergies", "Medications and Allergies", "The persona's medications and allergies.", "textarea", "Current Health Issue", "Details of the persona's current health issue.", False, True),
        ("health.pastMedicalHistory", "Past Medical History", "The persona's past medical history.", "textarea", "Health", "Details about the persona's health.", False, True),
        ("health.familyMedicalHistory", "Family Medical History", "The persona's family medical history.", "textarea", "Health", "Details about the persona's health.", False, True),
        ("health.psychiatricProfile", "Psychiatric Profile", "The persona's psychiatric history or profile.", "textarea", "Health", "Details about the persona's health.", False, False),
    ]
    descriptions = {
        "goals": ("Goals", "The goals or objectives of the persona."),
        "challenges": ("Challenges", "The challenges faced by the persona."),
        "thoughtsAndFeelings": ("Thoughts and Feelings", "The persona's thoughts and feelings."),
        "tasksAndActivities": ("Tasks and Activities", "Tasks or activities relevant to the persona."),
        "influencesAndSupports": ("Influences and Supports", "The persona's social supports and influences."),
        "socialHistory": ("Social History", "The persona's social history."),
        "culturalComponents": ("Cultural Components", "Cultural aspects relevant to the persona."),
        "emotionalWellbeing": ("Emotional Wellbeing", "Details about the persona's emotional wellbeing."),
        "socialDeterminantsOfHealth": ("Social Determinants of Health", "Factors impacting the persona's health from a social perspective."),
        "promptsAndSpecialInstructions": ("Prompts and Special Instructions", "Special instructions or prompts related to the persona."),
    }
    for path in PERSONA_LISTS:
        if path.startswith("goals") or path in descriptions:
            label, description = descriptions[path]
            rows.append((path, label, description, "textarea", "Additional Details", "", False, True))
    return {"fields": [dict(path=p, label=l, description=d, type=t, section=s,
                             sectionDescription=sd, required=req, multiple=multi)
                       for p, l, d, t, s, sd, req, multi in rows]}


@router.get("/personas")
async def list_personas(user: EducatorUser, search: str = ""):
    db = Supabase()
    rows = []
    last_id = 0
    while True:
        page = await db.rows(
            "personas?select=id,created_at,title,data&archived_at=is.null&order=id.asc&limit=500&id=gt." + str(last_id)
        )
        if not page:
            break
        rows.extend(page)
        last_id = page[-1]["id"]
        if len(page) < 500:
            break
    term = search.casefold()
    return [persona_row(row) for row in rows if not term or term in row.get("title", "").casefold()]


@router.post("/personas", status_code=201)
async def create_persona(user: EducatorUser, body: Any = Body(...)):
    persona = apply_persona(body, deepcopy(PERSONA_DEFAULTS))
    db = Supabase()
    saved = await db.request("POST", "personas?select=id,created_at,title,data", {
        "title": persona["title"], "data": persona_payload(persona),
    })
    if not isinstance(saved, list) or len(saved) != 1:
        raise error(503, "Unable to save persona")
    return persona_row(saved[0])


@router.get("/personas/{persona_id}")
async def get_persona(persona_id: int, user: EducatorUser):
    rows = await Supabase().rows(f"personas?id=eq.{persona_id}&select=id,created_at,title,data")
    if not rows:
        raise error(404, "Persona not found")
    return persona_row(rows[0])


@router.put("/personas/{persona_id}")
async def update_persona(persona_id: int, user: EducatorUser, body: Any = Body(...)):
    db = Supabase()
    rows = await db.rows(f"personas?id=eq.{persona_id}&select=id,created_at,title,data")
    if not rows:
        raise error(404, "Persona not found")
    updated = apply_persona(body, persona_row(rows[0]))
    result = await db.request("PATCH", f"personas?id=eq.{persona_id}&select=id,created_at,title,data", {
        "title": updated["title"], "data": persona_payload(updated),
    })
    if not isinstance(result, list) or not result:
        raise error(404, "Persona not found")
    return persona_row(result[0])


@router.delete("/personas/{persona_id}", status_code=204)
async def delete_persona(persona_id: int, user: EducatorUser):
    result = await Supabase().request("DELETE", f"personas?id=eq.{persona_id}&select=id")
    if not isinstance(result, list) or not result:
        raise error(404, "Persona not found")
    return Response(status_code=204)


SCENARIO_COLUMNS = "id,created_at,title,summary,setting,difficulty,learning_objectives,instructions,patient_situation,required_tasks,estimated_time"
SCENARIO_TEXT = ["title", "summary", "setting", "difficulty", "instructions", "patientSituation"]
SCENARIO_LIST = ["learningObjectives", "requiredTasks"]


def scenario_json(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row["id"], "createdAt": row["created_at"], "title": row["title"],
            "summary": row["summary"], "setting": row["setting"], "difficulty": row["difficulty"],
            "learningObjectives": row["learning_objectives"], "instructions": row["instructions"],
            "patientSituation": row["patient_situation"], "requiredTasks": row["required_tasks"],
            "estimatedTime": row["estimated_time"]}


def apply_scenario(body: Any, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    obj(body)
    data = deepcopy(previous or {"title": "", "summary": "", "setting": "", "difficulty": "",
                                 "learningObjectives": [], "instructions": "", "patientSituation": "",
                                 "requiredTasks": [], "estimatedTime": 0})
    for key in SCENARIO_TEXT:
        if key in body:
            data[key] = string(body[key], key)
    for key in SCENARIO_LIST:
        if key in body:
            value = body[key]
            if isinstance(value, str):
                data[key] = [value] if value else []
            elif isinstance(value, list) and all(isinstance(v, str) for v in value):
                data[key] = value
            else:
                raise error(400, f"'{key}' must be a list of strings")
    if "estimatedTime" in body:
        data["estimatedTime"] = integer(body["estimatedTime"], "estimatedTime", minimum=0, maximum=2147483647)
    if not data["title"]:
        raise error(400, "'title' is required")
    return data


def scenario_body(data: dict[str, Any]):
    return {"title": data["title"], "summary": data["summary"], "setting": data["setting"],
            "difficulty": data["difficulty"], "learning_objectives": data["learningObjectives"],
            "instructions": data["instructions"], "patient_situation": data["patientSituation"],
            "required_tasks": data["requiredTasks"], "estimated_time": data["estimatedTime"]}


@router.get("/scenarios/schema")
async def scenario_schema():
    fields = [
        ("title", "Scenario Title", "text", True, False), ("summary", "Summary", "textarea", False, False),
        ("setting", "Setting", "textarea", False, False), ("difficulty", "Difficulty", "text", False, False),
        ("estimatedTime", "Estimated Time (minutes)", "number", False, False),
        ("learningObjectives", "Learning Objectives", "textarea", False, True),
        ("patientSituation", "Patient Situation", "textarea", False, False),
        ("instructions", "Instructions", "textarea", False, False), ("requiredTasks", "Required Tasks", "textarea", False, True),
    ]
    return {"fields": [dict(path=p, label=l, type=t, required=r, multiple=m) for p, l, t, r, m in fields]}


def student_scenario_view(data: dict[str, Any]):
    return {k: data[k] for k in ("id", "createdAt", "title", "summary", "setting", "difficulty",
                                  "instructions", "estimatedTime", "learningObjectives", "requiredTasks")}


@router.get("/scenarios")
async def list_scenarios(user: CurrentUser, search: str = ""):
    db = Supabase()
    rows = []
    last_id = 0
    while True:
        page = await db.rows(
            f"scenarios?select={SCENARIO_COLUMNS}&archived_at=is.null&order=id.asc&limit=500&id=gt.{last_id}"
        )
        if not page:
            break
        rows.extend(page)
        last_id = page[-1]["id"]
        if len(page) < 500:
            break
    needle = search.casefold()
    result = [scenario_json(row) for row in rows if not needle or needle in row["title"].casefold()]
    return result if user.educator else [student_scenario_view(row) for row in result]


@router.post("/scenarios", status_code=201)
async def create_scenario(user: EducatorUser, body: Any = Body(...)):
    data = apply_scenario(body)
    rows = await Supabase().request("POST", f"scenarios?select={SCENARIO_COLUMNS}", scenario_body(data))
    if not isinstance(rows, list) or len(rows) != 1:
        raise error(503, "Unable to save scenario")
    return scenario_json(rows[0])


@router.get("/scenarios/{scenario_id}")
async def get_scenario(scenario_id: int, user: CurrentUser):
    if scenario_id <= 0:
        raise error(400, "Scenario ID must be positive")
    rows = await Supabase().rows(f"scenarios?id=eq.{scenario_id}&archived_at=is.null&select={SCENARIO_COLUMNS}")
    if not rows:
        raise error(404, "Scenario not found")
    result = scenario_json(rows[0])
    return result if user.educator else student_scenario_view(result)


@router.put("/scenarios/{scenario_id}")
async def update_scenario(scenario_id: int, user: EducatorUser, body: Any = Body(...)):
    if scenario_id <= 0:
        raise error(400, "Scenario ID must be positive")
    db = Supabase()
    rows = await db.rows(f"scenarios?id=eq.{scenario_id}&archived_at=is.null&select={SCENARIO_COLUMNS}")
    if not rows:
        raise error(404, "Scenario not found")
    data = apply_scenario(body, scenario_json(rows[0]))
    saved = await db.request("PATCH", f"scenarios?id=eq.{scenario_id}&archived_at=is.null&select={SCENARIO_COLUMNS}", scenario_body(data))
    if not isinstance(saved, list) or not saved:
        raise error(404, "Scenario not found")
    return scenario_json(saved[0])


@router.delete("/scenarios/{scenario_id}", status_code=204)
async def delete_scenario(scenario_id: int, user: EducatorUser):
    if scenario_id <= 0:
        raise error(400, "Scenario ID must be positive")
    saved = await Supabase().request("PATCH", f"scenarios?id=eq.{scenario_id}&archived_at=is.null&select=id", {"archived_at": timestamp_now()})
    if not isinstance(saved, list) or not saved:
        raise error(404, "Scenario not found")
    return Response(status_code=204)


def topic_json(row: dict[str, Any]):
    return {"id": row["id"], "createdAt": row["created_at"][:10], "title": row["title"],
            "content": row["content"], "position": row["position"]}


def topic_body(body: Any, current: dict[str, Any] | None = None):
    obj(body)
    data = {
        "title": (current or {}).get("title", ""),
        "content": (current or {}).get("content", ""),
        "position": (current or {}).get("position", 0),
    }
    if "title" in body:
        data["title"] = string(body["title"], "title")
    if "content" in body:
        data["content"] = string(body["content"], "content")
    if "position" in body:
        data["position"] = integer(body["position"], "position", minimum=-2147483648, maximum=2147483647)
    if not data["title"]:
        raise error(400, "'title' is required")
    return data


@router.get("/learning-topics")
async def list_topics(user: CurrentUser):
    rows = await Supabase().rows("learning_topics?select=id,created_at,title,content,position&order=position.asc,id.asc")
    return [topic_json(row) for row in rows]


@router.get("/learning-topics/{topic_id}")
async def get_topic(topic_id: int, user: CurrentUser):
    rows = await Supabase().rows(f"learning_topics?id=eq.{topic_id}&select=id,created_at,title,content,position")
    if not rows:
        raise error(404, "Learning topic not found")
    return topic_json(rows[0])


@router.post("/learning-topics", status_code=201)
async def create_topic(user: EducatorUser, body: Any = Body(...)):
    data = topic_body(body)
    rows = await Supabase().request("POST", "learning_topics?select=id,created_at,title,content,position", data)
    if not isinstance(rows, list) or len(rows) != 1:
        raise error(503, "Unable to save learning topic")
    return topic_json(rows[0])


@router.put("/learning-topics/{topic_id}")
async def update_topic(topic_id: int, user: EducatorUser, body: Any = Body(...)):
    db = Supabase()
    rows = await db.rows(f"learning_topics?id=eq.{topic_id}&select=id,created_at,title,content,position")
    if not rows:
        raise error(404, "Learning topic not found")
    result = await db.request("PATCH", f"learning_topics?id=eq.{topic_id}&select=id,created_at,title,content,position", topic_body(body, topic_json(rows[0])))
    if not isinstance(result, list) or not result:
        raise error(404, "Learning topic not found")
    return topic_json(result[0])


@router.delete("/learning-topics/{topic_id}", status_code=204)
async def delete_topic(topic_id: int, user: EducatorUser):
    rows = await Supabase().request("DELETE", f"learning_topics?id=eq.{topic_id}&select=id")
    if not isinstance(rows, list) or not rows:
        raise error(404, "Learning topic not found")
    return Response(status_code=204)
