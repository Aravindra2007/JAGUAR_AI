import os
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from action_authorization import (
    RiskLevel,
    action_fingerprint,
    classify_action,
    consume_action_grant,
    issue_action_grant,
    requires_confirmation,
)
from api.mobile_api import _authenticated_user
from api.mobile_api import app as mobile_app
from jaguar_core.automation.system import SystemResult
from jaguar_core.autonomous import (
    confirm_autonomous_action,
    run_autonomous_goal,
)
from jaguar_core.executor import ExecutionReport, PlanExecutor
from jaguar_core.planner import Plan, PlanStep
from router import CommandRouter


class RiskClassificationTests(unittest.TestCase):
    def test_reversible_voice_actions_run_without_confirmation(self):
        for action, inputs in (
            ("open_application", {"name": "chrome"}),
            ("open_website", {"url_or_alias": "google"}),
            ("create_folder", {"path": "Project"}),
            ("write_file", {"path": "Project/readme.txt", "content": "hello"}),
            (
                "set_reminder",
                {"message": "Call home", "fire_at_iso": "2030-01-01T10:00:00"},
            ),
        ):
            with self.subTest(action=action):
                self.assertEqual(classify_action("tool", action, inputs), RiskLevel.LOW)
                self.assertFalse(requires_confirmation("tool", action, inputs))

    def test_sensitive_config_and_desktop_actions_need_authorization(self):
        self.assertEqual(
            classify_action("tool", "write_file", {"path": ".env"}),
            RiskLevel.MEDIUM,
        )
        self.assertTrue(requires_confirmation("tool", "write_file", {"path": ".env"}))
        self.assertEqual(
            classify_action("plan", "apply_jobs", {}),
            RiskLevel.HIGH,
        )
        with patch.dict(
            os.environ,
            {"JAGUAR_TRUSTED_ACTIONS": "plan:apply_jobs,tool:write_file"},
        ):
            self.assertTrue(requires_confirmation("plan", "apply_jobs", {}))
            self.assertFalse(
                requires_confirmation("tool", "write_file", {"path": ".env"})
            )

    def test_credential_and_startup_files_require_confirmation(self):
        for path in (
            ".aws/credentials",
            ".ssh/authorized_keys",
            ".git/hooks/pre-commit",
            ".env.production",
            ".vscode/tasks.json",
            "service-account.pem",
        ):
            with self.subTest(path=path):
                self.assertEqual(
                    classify_action("tool", "write_file", {"path": path}),
                    RiskLevel.MEDIUM,
                )
                self.assertTrue(
                    requires_confirmation("tool", "write_file", {"path": path})
                )

    def test_action_grants_are_user_action_bound_and_single_use(self):
        payload = {"target": "Enter", "params": {}}
        fingerprint = action_fingerprint("press", payload)
        token = issue_action_grant("owner", "plan", "press", fingerprint)

        self.assertFalse(
            consume_action_grant(token, "other", "plan", "press", fingerprint)
        )
        self.assertTrue(
            consume_action_grant(token, "owner", "plan", "press", fingerprint)
        )
        self.assertFalse(
            consume_action_grant(token, "owner", "plan", "press", fingerprint)
        )


class AutonomousAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.plan = Plan(
            goal="Type a note",
            steps=[
                PlanStep(1, "type", "Type this note", target="Hello Jaguar"),
                PlanStep(2, "done", "Finished."),
            ],
        )
        self.system = Mock()
        self.system.type_text.return_value = SystemResult(
            True,
            "type",
            "Typed 12 chars",
        )
        self.system.wait.return_value = SystemResult(True, "wait", "Waited")
        self.patchers = [
            patch(
                "jaguar_core.autonomous.make_plan",
                return_value=self.plan,
            ),
            patch(
                "jaguar_core.autonomous.memory.recall_context_block",
                return_value="",
            ),
            patch("jaguar_core.autonomous.memory.log_result"),
            patch(
                "jaguar_core.executor.SystemAutomation",
                return_value=self.system,
            ),
            patch("jaguar_core.executor.BrowserAutomation"),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_direct_executor_call_cannot_run_high_risk_action(self):
        executor = PlanExecutor(user_id="owner")
        self.addCleanup(executor.close)
        report = ExecutionReport(
            goal="Type a note",
            started_at=0,
            finished_at=0,
        )

        result = executor._run_step(self.plan.steps[0], report)

        self.assertFalse(result.ok)
        self.assertTrue(result.data["authorization_required"])
        self.system.type_text.assert_not_called()

    def test_autonomous_action_pauses_then_voice_confirmation_resumes(self):
        job = run_autonomous_goal(
            "Type a note",
            user_id="owner",
            background=False,
        )

        self.assertEqual(job.status, "awaiting_confirmation")
        self.assertIsNotNone(job.pending_confirmation)
        self.system.type_text.assert_not_called()
        token = job.pending_confirmation["token"]

        self.assertIsNone(
            confirm_autonomous_action(
                job.id,
                token,
                "yes",
                user_id="another-user",
            )
        )
        self.assertEqual(job.status, "awaiting_confirmation")

        with patch("router.db.save_chat_message"):
            result = CommandRouter().process_with_confirmation(
                token,
                "yes",
                user_id="owner",
            )

        self.assertIn("2/2 steps OK", result)
        self.assertEqual(job.status, "done")
        self.system.type_text.assert_called_once_with("Hello Jaguar")

    def test_mobile_task_route_returns_and_resolves_authorization_request(self):
        previous_overrides = dict(mobile_app.dependency_overrides)
        mobile_app.dependency_overrides[_authenticated_user] = lambda: {"id": "owner"}

        def restore_overrides():
            mobile_app.dependency_overrides.clear()
            mobile_app.dependency_overrides.update(previous_overrides)

        self.addCleanup(restore_overrides)
        client = TestClient(mobile_app)

        created = client.post(
            "/task",
            json={"goal": "Type a note", "background": False},
        )
        self.assertEqual(created.status_code, 200, created.text)
        task = created.json()
        self.assertEqual(task["status"], "awaiting_confirmation")
        token = task["pending_confirmation"]["token"]

        mobile_app.dependency_overrides[_authenticated_user] = lambda: {
            "id": "another-user",
        }
        rejected = client.post(
            f"/task/{task['job_id']}/confirm",
            json={"token": token, "decision": "yes"},
        )
        self.assertEqual(rejected.status_code, 404, rejected.text)
        self.assertEqual(
            confirm_autonomous_action(
                task["job_id"],
                token,
                "yes",
                user_id="another-user",
            ),
            None,
        )
        self.system.type_text.assert_not_called()

        mobile_app.dependency_overrides[_authenticated_user] = lambda: {"id": "owner"}
        confirmed = client.post(
            f"/task/{task['job_id']}/confirm",
            json={"token": token, "decision": "yes"},
        )

        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(confirmed.json()["status"], "done")
        self.system.type_text.assert_called_once_with("Hello Jaguar")

    def test_flask_autonomous_route_enforces_job_owner(self):
        import app as flask_module

        if not flask_module.JAGUAR_AUTONOMOUS_AVAILABLE:
            self.skipTest("Autonomous core is unavailable.")
        client = flask_module.app.test_client()
        user_row = lambda user_id: {
            "id": user_id,
            "username": user_id,
            "email": f"{user_id}@example.test",
            "verified": True,
        }

        def set_session_user(user_id):
            with client.session_transaction() as session:
                session["_user_id"] = user_id
                session["_fresh"] = True

        with (
            patch(
                "app.db.get_user_by_id",
                side_effect=lambda user_id: user_row(user_id),
            ),
            patch("app.state.get_llm_config", return_value={}),
        ):
            set_session_user("owner")
            created = client.post(
                "/autonomous",
                json={"goal": "Type a note", "background": False},
            )
            self.assertEqual(created.status_code, 200, created.get_data(as_text=True))
            pending = created.json["job"]["pending_confirmation"]

            set_session_user("another-user")
            rejected = client.post(
                f"/autonomous/{created.json['job']['id']}/confirm",
                json={"token": pending["token"], "decision": "yes"},
            )
            self.assertEqual(rejected.status_code, 404)
            self.system.type_text.assert_not_called()

            set_session_user("owner")
            confirmed = client.post(
                f"/autonomous/{created.json['job']['id']}/confirm",
                json={"token": pending["token"], "decision": "yes"},
            )

        self.assertEqual(confirmed.status_code, 200, confirmed.get_data(as_text=True))
        self.assertEqual(confirmed.json["job"]["status"], "done")
        self.system.type_text.assert_called_once_with("Hello Jaguar")


if __name__ == "__main__":
    unittest.main()
