"""Automated unit and mock-API integration tests for scripts/n8n_deploy.py."""

from __future__ import annotations

import contextlib
import copy
import http.server
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import n8n_deploy  # noqa: E402


class MockN8nState:
    """In-memory state for a mock n8n /api/v1 server."""

    def __init__(self) -> None:
        self.workflows: dict[str, dict] = {}
        self.tags: dict[str, dict] = {}
        self.requests: list[tuple[str, str]] = []
        self.next_wf_num = 1
        self.next_tag_num = 1


def make_handler(state: MockN8nState, expected_api_key: str):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: object) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            if self.headers.get("X-N8N-API-KEY") != expected_api_key:
                self._send_json(401, {"message": "Unauthorized"})
                return False
            return True

        def _read_body(self) -> object:
            length = int(self.headers.get("Content-Length") or 0)
            if length == 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self) -> None:
            if not self._check_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            state.requests.append(("GET", parsed.path))
            qs = urllib.parse.parse_qs(parsed.query)

            if parsed.path == "/api/v1/workflows":
                all_items = list(state.workflows.values())
                cursor = qs.get("cursor", [None])[0]
                if cursor == "page2":
                    self._send_json(200, {"data": all_items[1:], "nextCursor": None})
                elif len(all_items) > 1:
                    self._send_json(200, {"data": all_items[:1], "nextCursor": "page2"})
                else:
                    self._send_json(200, {"data": all_items, "nextCursor": None})
                return

            if parsed.path.startswith("/api/v1/workflows/"):
                wf_id = urllib.parse.unquote(parsed.path.split("/")[-1])
                wf = state.workflows.get(wf_id)
                if not wf:
                    self._send_json(404, {"message": "Not found"})
                else:
                    self._send_json(200, wf)
                return

            if parsed.path == "/api/v1/tags":
                self._send_json(200, {"data": list(state.tags.values()), "nextCursor": None})
                return

            self._send_json(404, {"message": f"Unknown path {parsed.path}"})

        def do_POST(self) -> None:
            if not self._check_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            state.requests.append(("POST", parsed.path))
            body = self._read_body()

            if parsed.path == "/api/v1/workflows":
                # Validate strict API payload contract
                for forbidden in ("id", "active", "versionId", "meta", "tags", "pinData"):
                    if forbidden in body:
                        self._send_json(400, {"message": f"Additional property '{forbidden}' not allowed"})
                        return
                if "availableInMCP" in (body.get("settings") or {}):
                    self._send_json(400, {"message": "Unknown setting 'availableInMCP'"})
                    return

                wf_id = f"wf_{state.next_wf_num}"
                state.next_wf_num += 1
                stored = {
                    "id": wf_id,
                    "name": body["name"],
                    "active": False,
                    "nodes": body["nodes"],
                    "connections": body["connections"],
                    "settings": body.get("settings", {}),
                    "tags": [],
                    "createdAt": "2026-12-17T00:00:00.000Z",
                    "updatedAt": "2026-12-17T00:00:00.000Z",
                    "versionId": "v1",
                }
                state.workflows[wf_id] = stored
                self._send_json(200, stored)
                return

            if parsed.path.endswith("/activate"):
                wf_id = urllib.parse.unquote(parsed.path.split("/")[-2])
                if wf_id not in state.workflows:
                    self._send_json(404, {"message": "Not found"})
                    return
                state.workflows[wf_id]["active"] = True
                self._send_json(200, state.workflows[wf_id])
                return

            if parsed.path.endswith("/deactivate"):
                wf_id = urllib.parse.unquote(parsed.path.split("/")[-2])
                if wf_id not in state.workflows:
                    self._send_json(404, {"message": "Not found"})
                    return
                state.workflows[wf_id]["active"] = False
                self._send_json(200, state.workflows[wf_id])
                return

            if parsed.path == "/api/v1/tags":
                tid = f"tag_{state.next_tag_num}"
                state.next_tag_num += 1
                tag = {"id": tid, "name": body["name"]}
                state.tags[tid] = tag
                self._send_json(201, tag)
                return

            self._send_json(404, {"message": f"Unknown path {parsed.path}"})

        def do_PUT(self) -> None:
            if not self._check_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            state.requests.append(("PUT", parsed.path))
            body = self._read_body()

            if parsed.path.endswith("/tags"):
                wf_id = urllib.parse.unquote(parsed.path.split("/")[-2])
                if wf_id not in state.workflows:
                    self._send_json(404, {"message": "Not found"})
                    return
                assigned = [state.tags[item["id"]] for item in body if item["id"] in state.tags]
                state.workflows[wf_id]["tags"] = assigned
                self._send_json(200, assigned)
                return

            if parsed.path.startswith("/api/v1/workflows/"):
                wf_id = urllib.parse.unquote(parsed.path.split("/")[-1])
                if wf_id not in state.workflows:
                    self._send_json(404, {"message": "Not found"})
                    return
                for forbidden in ("id", "active", "versionId", "meta", "tags", "pinData"):
                    if forbidden in body:
                        self._send_json(400, {"message": f"Additional property '{forbidden}' not allowed"})
                        return
                wf = state.workflows[wf_id]
                wf["name"] = body["name"]
                wf["nodes"] = body["nodes"]
                wf["connections"] = body["connections"]
                wf["settings"] = body.get("settings", {})
                self._send_json(200, wf)
                return

            self._send_json(404, {"message": f"Unknown path {parsed.path}"})

    return Handler


class N8nDeployTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="n8n_deploy_test_"))
        self.workflows_dir = self.tmp_dir / "workflows"
        self.envs_dir = self.tmp_dir / "environments"
        self.workflows_dir.mkdir(parents=True)
        self.envs_dir.mkdir(parents=True)

        # Copy environments
        for env_file in (REPO_ROOT / "environments").glob("*.json"):
            shutil.copy2(env_file, self.envs_dir / env_file.name)

        # Create a clean sample workflow folder for fast, isolated tests
        self.sample_dir = self.workflows_dir / "sample-flow"
        self.sample_dir.mkdir()
        (self.sample_dir / "config.json").write_text(
            json.dumps(
                {
                    "name": "sample-flow",
                    "description": "Sample test workflow",
                    "workflow_file": "workflow.json",
                    "tags": ["data-eng", "ci-test"],
                    "credentials": {
                        "REPLACE_WITH_GOOGLE_SERVICE_ACCOUNT_CREDENTIAL_ID": {
                            "env": "TEST_CRED_GOOGLE_ID",
                            "required": False,
                        }
                    },
                    "variables": {
                        "REPLACE_WITH_SHEET_ID": {
                            "env": "TEST_SHEET_ID",
                            "required": True,
                        }
                    },
                    "environments": {
                        "dev": {"active": False},
                        "prod": {"active": True},
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        (self.sample_dir / "workflow.json").write_text(
            json.dumps(
                {
                    "name": "Sample Flow",
                    "id": "should-be-stripped",
                    "active": False,
                    "versionId": "old-version",
                    "meta": {"instanceId": "abc"},
                    "settings": {
                        "executionOrder": "v1",
                        "timezone": "Europe/Paris",
                        "availableInMCP": True,
                    },
                    "nodes": [
                        {
                            "id": "n1",
                            "name": "Manual Trigger",
                            "type": "n8n-nodes-base.manualTrigger",
                            "typeVersion": 1,
                            "position": [0, 0],
                            "parameters": {},
                        },
                        {
                            "id": "n2",
                            "name": "Read Sheet",
                            "type": "n8n-nodes-base.googleSheets",
                            "typeVersion": 4.7,
                            "position": [240, 0],
                            "credentials": {
                                "googleApi": {
                                    "id": "REPLACE_WITH_GOOGLE_SERVICE_ACCOUNT_CREDENTIAL_ID",
                                    "name": "Google SA",
                                }
                            },
                            "parameters": {
                                "authentication": "serviceAccount",
                                "operation": "read",
                                "documentId": {"__rl": True, "mode": "id", "value": "REPLACE_WITH_SHEET_ID"},
                            },
                        },
                    ],
                    "connections": {
                        "Manual Trigger": {
                            "main": [[{"node": "Read Sheet", "type": "main", "index": 0}]]
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        self.state = MockN8nState()
        self.api_key = "test-n8n-api-key"
        self.server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.state, self.api_key)
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        self.saved_env = dict(os.environ)
        os.environ["N8N_URL"] = f"http://127.0.0.1:{self.port}"
        os.environ["N8N_API_KEY"] = self.api_key
        os.environ["TEST_SHEET_ID"] = "sheet_prod_12345"
        os.environ["TEST_CRED_GOOGLE_ID"] = "cred_google_999"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        os.environ.clear()
        os.environ.update(self.saved_env)
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _run_cli(self, *args: str, use_repo: bool = False) -> tuple[int, str, str]:
        wf_dir = str(REPO_ROOT / "workflows") if use_repo else str(self.workflows_dir)
        envs_dir = str(REPO_ROOT / "environments") if use_repo else str(self.envs_dir)
        full_args = [
            "--workflows-dir",
            wf_dir,
            "--envs-dir",
            envs_dir,
            "--dotenv",
            str(self.tmp_dir / ".nonexistent.env"),
            *args,
        ]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = n8n_deploy.main(full_args)
        return code, out.getvalue(), err.getvalue()

    def test_1_list_workflows_on_real_repo(self) -> None:
        code, out, err = self._run_cli("list", use_repo=True)
        self.assertEqual(code, 0, err)
        self.assertIn("data-engineering-prospecting", out)

    def test_2_validate_real_workflow(self) -> None:
        code, out, err = self._run_cli("validate", "data-engineering-prospecting", "--env", "local", use_repo=True)
        self.assertEqual(code, 0, err)
        self.assertIn("VALID:", out)

    def test_3_validate_rejects_leaked_secrets(self) -> None:
        wf_path = self.sample_dir / "workflow.json"
        txt = wf_path.read_text(encoding="utf-8")
        wf_path.write_text(txt.replace("REPLACE_WITH_SHEET_ID", "sk-or-v1-secret1234567890"), encoding="utf-8")

        code, _, err = self._run_cli("validate", "sample-flow")
        self.assertEqual(code, 1)
        self.assertIn("OpenRouter API key", err)

    def test_4_validate_enforces_required_env(self) -> None:
        os.environ.pop("TEST_SHEET_ID", None)
        code, _, err = self._run_cli("validate", "sample-flow", "--env", "prod")
        self.assertEqual(code, 1)
        self.assertIn("TEST_SHEET_ID", err)

        code_allow, out_allow, _ = self._run_cli(
            "validate", "sample-flow", "--env", "prod", "--allow-missing-env"
        )
        self.assertEqual(code_allow, 0)
        self.assertIn("VALID:", out_allow)

    def test_5_deploy_dry_run_makes_no_mutations(self) -> None:
        code, out, err = self._run_cli("deploy", "sample-flow", "--env", "prod", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("[DRY-RUN] CREATE", out)
        self.assertEqual(len(self.state.workflows), 0)
        mutating = [m for m, _ in self.state.requests if m in ("POST", "PUT")]
        self.assertEqual(mutating, [])

    def test_6_deploy_create_substitutes_placeholders_sets_tags_and_activates(self) -> None:
        code, out, err = self._run_cli("deploy", "sample-flow", "--env", "prod")
        self.assertEqual(code, 0, err)
        self.assertIn("DEPLOYED (CREATE)", out)
        self.assertEqual(len(self.state.workflows), 1)

        wf = next(iter(self.state.workflows.values()))
        self.assertEqual(wf["active"], True)
        self.assertEqual([t["name"] for t in wf["tags"]], ["data-eng", "ci-test"])
        self.assertNotIn("availableInMCP", wf["settings"])
        read_node = next(n for n in wf["nodes"] if n["name"] == "Read Sheet")
        self.assertEqual(read_node["parameters"]["documentId"]["value"], "sheet_prod_12345")
        self.assertEqual(read_node["credentials"]["googleApi"]["id"], "cred_google_999")

    def test_7_deploy_update_idempotent_and_preserves_remote_credentials(self) -> None:
        # First create in prod
        code1, _, err1 = self._run_cli("deploy", "sample-flow", "--env", "prod")
        self.assertEqual(code1, 0, err1)
        wf_id = next(iter(self.state.workflows.keys()))

        # Simulate credential ID edited in UI and unset env var locally
        self.state.workflows[wf_id]["nodes"][1]["credentials"]["googleApi"]["id"] = "ui_cred_real_777"
        os.environ.pop("TEST_CRED_GOOGLE_ID", None)

        # Second deploy in dev (active: false) should UPDATE (not create a 2nd workflow) and keep ui_cred_real_777
        code2, out2, err2 = self._run_cli("deploy", "sample-flow", "--env", "dev")
        self.assertEqual(code2, 0, err2)
        self.assertIn(f"DEPLOYED (UPDATE {wf_id})", out2)
        self.assertEqual(len(self.state.workflows), 1)
        self.assertEqual(self.state.workflows[wf_id]["active"], False)
        self.assertEqual(
            self.state.workflows[wf_id]["nodes"][1]["credentials"]["googleApi"]["id"],
            "ui_cred_real_777",
        )

    def test_8_deploy_fails_on_duplicate_remote_names(self) -> None:
        self.state.workflows["wf_a"] = {"id": "wf_a", "name": "Sample Flow", "nodes": [], "connections": {}}
        self.state.workflows["wf_b"] = {"id": "wf_b", "name": "Sample Flow", "nodes": [], "connections": {}}

        code, _, err = self._run_cli("deploy", "sample-flow", "--env", "dev")
        self.assertEqual(code, 1)
        self.assertIn("Multiple remote workflows named 'Sample Flow'", err)

    def test_9_pull_sanitizes_secrets_and_metadata_roundtrip(self) -> None:
        code1, _, err1 = self._run_cli("deploy", "sample-flow", "--env", "prod")
        self.assertEqual(code1, 0, err1)
        wf_id = next(iter(self.state.workflows.keys()))
        # Simulate UI edit: add a note to Read Sheet
        self.state.workflows[wf_id]["nodes"][1]["notes"] = "Edited in UI"

        code_pull, out_pull, err_pull = self._run_cli("pull", "sample-flow", "--env", "prod")
        self.assertEqual(code_pull, 0, err_pull)
        self.assertIn("PULLED:", out_pull)

        pulled = json.loads((self.sample_dir / "workflow.json").read_text(encoding="utf-8"))
        self.assertNotIn("createdAt", pulled)
        self.assertNotIn("updatedAt", pulled)
        self.assertNotIn("versionId", pulled)
        self.assertEqual(pulled["active"], False)
        self.assertEqual(pulled["nodes"][1]["notes"], "Edited in UI")
        # Real values must be restored to placeholders
        self.assertEqual(pulled["nodes"][1]["parameters"]["documentId"]["value"], "REPLACE_WITH_SHEET_ID")
        self.assertEqual(
            pulled["nodes"][1]["credentials"]["googleApi"]["id"],
            "REPLACE_WITH_GOOGLE_SERVICE_ACCOUNT_CREDENTIAL_ID",
        )


if __name__ == "__main__":
    unittest.main()
