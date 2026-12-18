"""Offline tests for core backend contracts; no Supabase/OpenAI calls are made."""

from __future__ import annotations

import asyncio
import re
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException
from starlette.requests import Request

from app.auth import User, current_user
from app.catalog import PERSONA_DEFAULTS, apply_persona, apply_scenario, topic_body
from app.db import DatabaseError
from app.educator import create_assignment
from app.logic import (
    integer,
    normalize_uuid,
    required_positive,
    user_can_access_assignment,
    user_can_manage_assignment,
)
from app.main import app
from app.patient import build_patient_instructions
from app.realtime import RealtimeError, project_event, validate_uuid


AUTH_ID = "d9428888-122b-11e1-b85c-61cd3cbb3210"
CONVERSATION_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"


class InputValidationTests(unittest.TestCase):
    def test_integer_rejects_booleans_and_values_outside_bounds(self):
        with self.assertRaises(HTTPException):
            integer(True, "count")
        with self.assertRaises(HTTPException):
            required_positive(0, "id")
        with self.assertRaises(HTTPException):
            integer(11, "count", maximum=10)
        self.assertEqual(required_positive(4, "id"), 4)

    def test_uuid_normalization_accepts_uppercase_and_rejects_bad_shapes(self):
        self.assertEqual(normalize_uuid(AUTH_ID.upper()), AUTH_ID)
        with self.assertRaises(HTTPException):
            normalize_uuid("not-a-uuid")
        with self.assertRaises(RealtimeError):
            validate_uuid("0" * 36, "sessionId")
        self.assertEqual(validate_uuid(CONVERSATION_ID.upper(), "sessionId"), CONVERSATION_ID)

    def test_persona_create_defaults_and_list_field_conversion(self):
        persona = apply_persona({"title": "Test case", "goals": "Build rapport"}, dict(PERSONA_DEFAULTS))
        self.assertEqual(persona["goals"], ["Build rapport"])
        self.assertEqual(persona["color"], "")
        self.assertEqual(persona["identity"]["age"], -1)

    def test_persona_rejects_missing_title_and_wrong_nested_types(self):
        with self.assertRaises(HTTPException):
            apply_persona({"summary": "No title"}, dict(PERSONA_DEFAULTS))
        with self.assertRaises(HTTPException):
            apply_persona({"title": "Case", "identity": {"age": "adult"}}, dict(PERSONA_DEFAULTS))
        with self.assertRaises(HTTPException):
            apply_persona({"title": "Case", "goals": ["ok", 5]}, dict(PERSONA_DEFAULTS))

    def test_scenario_converts_textareas_to_string_lists_and_rejects_invalid_time(self):
        scenario = apply_scenario({
            "title": "Interview",
            "learningObjectives": "Ask open questions",
            "requiredTasks": ["Introduce yourself"],
            "estimatedTime": 15,
        })
        self.assertEqual(scenario["learningObjectives"], ["Ask open questions"])
        self.assertEqual(scenario["requiredTasks"], ["Introduce yourself"])
        self.assertEqual(scenario["estimatedTime"], 15)
        with self.assertRaises(HTTPException):
            apply_scenario({"title": "Interview", "estimatedTime": True})
        with self.assertRaises(HTTPException):
            apply_scenario({"summary": "Missing title"})

    def test_learning_topic_update_sends_only_mutable_database_fields(self):
        updated = topic_body(
            {"content": "Updated lesson"},
            {"id": 12, "createdAt": "2026-12-18", "title": "Lesson", "content": "Old", "position": 4},
        )
        self.assertEqual(updated, {"title": "Lesson", "content": "Updated lesson", "position": 4})


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.assignment = {"student_id": "12", "assigned_by": "34"}

    def test_assignment_visibility_matches_student_educator_admin_roles(self):
        self.assertTrue(user_can_access_assignment(User("12", "student"), self.assignment))
        self.assertFalse(user_can_access_assignment(User("99", "student"), self.assignment))
        self.assertTrue(user_can_access_assignment(User("34", "educator"), self.assignment))
        self.assertFalse(user_can_access_assignment(User("35", "educator"), self.assignment))
        self.assertTrue(user_can_access_assignment(User("99", "admin"), self.assignment))

    def test_assignment_management_is_owner_or_admin_only(self):
        self.assertTrue(user_can_manage_assignment(User("34", "educator"), self.assignment))
        self.assertFalse(user_can_manage_assignment(User("12", "educator"), self.assignment))
        self.assertFalse(user_can_manage_assignment(User("12", "student"), self.assignment))
        self.assertTrue(user_can_manage_assignment(User("99", "admin"), self.assignment))


class AssignmentCreationTests(unittest.IsolatedAsyncioTestCase):
    async def test_educator_assignment_validates_references_and_returns_frontend_shape(self):
        class FakeDatabase:
            async def rows(self, path):
                if path.startswith("scenarios?"):
                    return [{"id": 20}]
                if path.startswith("personas?"):
                    return [{"id": 10}]
                raise AssertionError(f"Unexpected lookup: {path}")

            async def request(self, method, path, body=None):
                self.created = (method, path, body)
                return [{
                    "id": 77,
                    "created_at": "2026-12-18T12:00:00Z",
                    "scenario_id": 20,
                    "persona_id": 10,
                    "student_id": "12",
                    "assigned_by": "34",
                    "status": "assigned",
                    "archived_at": None,
                    "class_id": None,
                    "module_id": None,
                }]

        database = FakeDatabase()
        with (
            patch("app.educator.Supabase", return_value=database),
            patch("app.educator.lookup_role", new=AsyncMock(return_value="student")),
        ):
            result = await create_assignment(
                User("34", "educator"),
                {"scenarioId": 20, "personaId": 10, "studentId": "12"},
            )

        self.assertEqual(result["id"], 77)
        self.assertEqual(result["studentId"], "12")
        self.assertEqual(result["assignedBy"], "34")
        self.assertEqual(result["status"], "assigned")
        self.assertEqual(database.created[0], "POST")


class PatientInstructionTests(unittest.TestCase):
    def setUp(self):
        self.assignment = {
            "id": 7, "archived_at": None, "persona_id": 10, "scenario_id": 20,
        }
        self.persona = {
            "id": 10,
            "created_at": "2026-01-01T00:00:00Z",
            "title": "Patient test",
            "data": {
                "identity": {"name": "Alex Morgan", "age": 30},
                "health": {
                    "chiefComplaint": "Headache for two days",
                    "historyOfPresentIllness": {"medicationsAndAllergies": []},
                },
                "presentation": {"affect": "Concerned", "speech": "Brief answers"},
            },
        }
        self.scenario = {
            "id": 20,
            "created_at": "2026-01-01T00:00:00Z",
            "title": "Clinic interview",
            "summary": "Practice gathering a history",
            "setting": "Primary care clinic",
            "difficulty": "Introductory",
            "learning_objectives": ["Use open questions"],
            "instructions": "",
            "patient_situation": "",
            "required_tasks": ["Ask about onset"],
            "estimated_time": 10,
        }

    def test_valid_context_builds_patient_prompt_and_snapshots(self):
        result = build_patient_instructions(self.assignment, self.persona, self.scenario)
        self.assertEqual(result["version"], "vera-patient-v1")
        self.assertIn('"name":"Alex Morgan"', result["text"])
        self.assertEqual(result["persona_snapshot"]["source"]["id"], 10)
        self.assertEqual(result["scenario_snapshot"]["instructions"], result["text"])

    def test_missing_name_or_case_facts_is_rejected(self):
        self.persona["data"]["identity"]["name"] = " "
        with self.assertRaises(HTTPException):
            build_patient_instructions(self.assignment, self.persona, self.scenario)
        self.persona["data"]["identity"]["name"] = "Alex Morgan"
        self.persona["data"]["health"]["chiefComplaint"] = ""
        with self.assertRaises(HTTPException):
            build_patient_instructions(self.assignment, self.persona, self.scenario)

    def test_context_mismatch_and_invalid_age_are_rejected(self):
        bad_assignment = dict(self.assignment, scenario_id=999)
        with self.assertRaises(HTTPException):
            build_patient_instructions(bad_assignment, self.persona, self.scenario)
        self.persona["data"]["identity"]["age"] = 131
        with self.assertRaises(HTTPException):
            build_patient_instructions(self.assignment, self.persona, self.scenario)


class RealtimeProjectionTests(unittest.TestCase):
    def test_projection_keeps_transcript_and_drops_raw_audio(self):
        event = {
            "event_id": "event-1",
            "type": "conversation.item.created",
            "item": {
                "id": "item-1",
                "type": "message",
                "role": "user",
                "content": [{"type": "input_audio", "audio": "raw-audio", "transcript": "Hello"}],
            },
            "private_provider_field": "discard me",
        }
        projected = project_event(event)
        self.assertEqual(projected["item"]["content"][0]["transcript"], "Hello")
        self.assertNotIn("audio", projected["item"]["content"][0])
        self.assertNotIn("private_provider_field", projected)

    def test_projection_rejects_invalid_usage_and_missing_event_identity(self):
        with self.assertRaises(RealtimeError):
            project_event({"type": "response.done", "event_id": "e", "usage": {"input_tokens": float("nan")}})
        with self.assertRaises(RealtimeError):
            project_event({"type": "response.done"})


class AppContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_route_and_public_schema_routes(self):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = await client.get("/api/health")
            persona_schema = await client.get("/api/personas/schema")
            scenario_schema = await client.get("/api/scenarios/schema")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json(), {"status": "ok"})
        self.assertTrue(persona_schema.json()["fields"])
        self.assertTrue(scenario_schema.json()["fields"])

    async def test_api_route_contracts_are_registered(self):
        paths = app.openapi()["paths"]
        self.assertIn("/api/realtime/session", paths)
        self.assertIn("/api/assignments/{assignment_id}/results", paths)
        self.assertIn("/api/conversations/{conversation_id}/tree", paths)
        self.assertIn("/api/classes/{class_id}/students/{student_id}", paths)

    async def test_python_routes_match_all_application_crow_routes(self):
        source_root = Path(__file__).resolve().parents[2] / "src"
        cpp_routes = set()
        route_pattern = re.compile(r'(?m)^\s*CROW_ROUTE\(app,\s*"([^"]+)"\)')
        for source in source_root.glob("*.cpp"):
            text = source.read_text()
            for match in route_pattern.finditer(text):
                method_match = re.match(r'\s*\.methods\("([A-Z]+)"_method\)', text[match.end():])
                method = method_match.group(1) if method_match else "GET"
                path = re.sub(r"/<(?:int|string)>", "/{param}", match.group(1))
                cpp_routes.add((path, method))

        python_routes = set()
        for path, operations in app.openapi()["paths"].items():
            normalized = re.sub(r"/\{[^}]+\}", "/{param}", path)
            for method in operations:
                if method in {"get", "post", "put", "delete"}:
                    python_routes.add((normalized, method.upper()))

        self.assertEqual(python_routes, cpp_routes)

    async def test_supabase_profile_provisioning_flow_is_used_after_auth(self):
        request = Request({
            "type": "http", "method": "GET", "path": "/api/auth/me",
            "headers": [(b"authorization", b"Bearer a.b.c")],
            "query_string": b"", "server": ("test", 80), "client": ("test", 1),
            "scheme": "http", "http_version": "1.1",
        })
        calls = []

        async def fake_request(self, method, path, body=None, **kwargs):
            calls.append((method, path, body))
            if path == "/auth/v1/user":
                return {"id": AUTH_ID, "is_anonymous": False}
            if path.startswith("profiles?") and method == "POST":
                return None
            raise AssertionError(f"Unexpected Supabase request: {method} {path}")

        row_reads = 0

        async def fake_rows(self, path):
            nonlocal row_reads
            row_reads += 1
            calls.append(("GET_ROWS", path, None))
            if row_reads == 1:
                return []
            return [{"profile_key": "12", "role": "student"}]

        with (
            patch("app.auth.Supabase.__init__", lambda self: None),
            patch("app.auth.Supabase.request", fake_request),
            patch("app.auth.Supabase.rows", fake_rows),
        ):
            user = await current_user(request)

        self.assertEqual(user, User("12", "student"))
        self.assertTrue(any(method == "POST" and path.startswith("profiles?") for method, path, _ in calls))

    async def test_missing_profiles_table_reports_migrations_requirement(self):
        request = Request({
            "type": "http", "method": "GET", "path": "/api/auth/me",
            "headers": [(b"authorization", b"Bearer a.b.c")],
            "query_string": b"", "server": ("test", 80), "client": ("test", 1),
            "scheme": "http", "http_version": "1.1",
        })

        async def fake_request(self, method, path, body=None, **kwargs):
            return {"id": AUTH_ID, "is_anonymous": False}

        async def missing_table(self, path):
            raise DatabaseError("Supabase returned HTTP 404", 404, "PGRST205")

        with (
            patch("app.auth.Supabase.__init__", lambda self: None),
            patch("app.auth.Supabase.request", fake_request),
            patch("app.auth.Supabase.rows", missing_table),
        ):
            with self.assertRaises(HTTPException) as caught:
                await current_user(request)

        self.assertEqual(caught.exception.status_code, 503)
        self.assertIn("Apply the project migrations", caught.exception.detail)


if __name__ == "__main__":
    unittest.main()
