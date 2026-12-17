#!/usr/bin/env python3
"""Zero-dependency CLI to validate, deploy, list, and pull n8n workflows."""

from __future__ import annotations

import argparse
import copy
import difflib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WORKFLOWS_DIR = REPO_ROOT / "workflows"
DEFAULT_ENVIRONMENTS_DIR = REPO_ROOT / "environments"

# n8n Public REST API (/api/v1/workflows) strictly rejects non-standard/read-only keys
ALLOWED_SETTINGS_KEYS = {
    "executionOrder",
    "timezone",
    "saveManualExecutions",
    "saveDataErrorExecution",
    "saveDataSuccessExecution",
    "saveExecutionProgress",
    "executionTimeout",
    "callerPolicy",
    "callerIds",
    "errorWorkflow",
    "timeSavedPerExecution",
}

VOLATILE_SERVER_FIELDS = {
    "id",
    "active",
    "createdAt",
    "updatedAt",
    "versionId",
    "meta",
    "shared",
    "activeVersion",
    "activeVersionId",
    "triggerCount",
    "isArchived",
    "pinData",
}

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("OpenRouter API key", re.compile(r"sk-or-v1-[A-Za-z0-9]{10,}")),
    ("Google OAuth client secret", re.compile(r"GOCSPX-[A-Za-z0-9_-]{10,}")),
    ("Private key PEM block", re.compile(r"BEGIN (?:RSA )?PRIVATE KEY")),
    (
        "Bearer JWT token",
        re.compile(r"eyJ[A-Za-z0-9_-]{20,}\.eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}"),
    ),
]


class DeployError(Exception):
    """Domain error raised for validation, configuration, or n8n API failures."""


def load_dotenv(dotenv_path: Path) -> None:
    """Load key=value pairs from a .env file without overriding existing env vars."""
    if not dotenv_path.is_file():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        if key and key not in os.environ:
            os.environ[key] = val


def load_json_file(path: Path) -> dict[str, Any]:
    """Read and parse a JSON object from disk."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise DeployError(f"File not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise DeployError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise DeployError(f"Expected JSON object in {path}")
    return data


def discover_workflows(workflows_dir: Path) -> list[tuple[Path, dict[str, Any]]]:
    """Return sorted (folder, config) pairs for all workflow folders with config.json."""
    if not workflows_dir.is_dir():
        return []
    found: list[tuple[Path, dict[str, Any]]] = []
    for entry in sorted(workflows_dir.iterdir()):
        if not entry.is_dir():
            continue
        cfg_path = entry / "config.json"
        if cfg_path.is_file():
            found.append((entry, load_json_file(cfg_path)))
    return found


def resolve_workflow_dir(workflow_name: str, workflows_dir: Path) -> Path:
    """Resolve and verify a workflow directory under workflows_dir."""
    candidate = (workflows_dir / workflow_name).resolve()
    if not candidate.is_dir():
        raise DeployError(f"Workflow folder not found: {candidate}")
    if not (candidate / "config.json").is_file():
        raise DeployError(f"Missing config.json in {candidate}")
    return candidate


def load_environment(env_name: str, envs_dir: Path) -> dict[str, Any]:
    """Load environment configuration JSON."""
    env_path = envs_dir / f"{env_name}.json"
    if not env_path.is_file():
        raise DeployError(f"Unknown environment '{env_name}': {env_path} not found")
    return load_json_file(env_path)


def resolve_n8n_connection(env_cfg: dict[str, Any]) -> tuple[str, str, int]:
    """Resolve (base_url, api_key, timeout_seconds) from env vars and environment profile."""
    base_url_env = str(env_cfg.get("base_url_env") or "").strip()
    base_url = (
        os.environ.get("N8N_URL", "").strip()
        or (os.environ.get(base_url_env, "").strip() if base_url_env else "")
        or str(env_cfg.get("base_url") or "").strip()
    )
    if not base_url:
        hint = f" or {base_url_env}" if base_url_env else ""
        raise DeployError(
            f"n8n base URL is not configured for environment '{env_cfg.get('name', '?')}'. "
            f"Set N8N_URL{hint}."
        )
    api_key_env = str(env_cfg.get("api_key_env") or "N8N_API_KEY").strip()
    api_key = os.environ.get(api_key_env, "").strip() or os.environ.get("N8N_API_KEY", "").strip()
    if not api_key:
        raise DeployError(f"Missing n8n API key. Export {api_key_env}.")
    timeout = int(env_cfg.get("timeout_seconds") or 30)
    return base_url.rstrip("/"), api_key, timeout


def resolve_mappings(
    config: dict[str, Any],
    env_name: str | None,
) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """Resolve variable and credential placeholder substitutions from env defaults + os.environ."""
    env_overrides = (
        (config.get("environments") or {}).get(env_name, {}).get("variables", {})
        if env_name
        else {}
    )
    resolved_vars: dict[str, str] = {}
    resolved_creds: dict[str, str] = {}
    missing_required: list[str] = []

    for placeholder, spec in (config.get("variables") or {}).items():
        if not isinstance(spec, dict):
            continue
        env_var = str(spec.get("env") or "").strip()
        val = os.environ.get(env_var, "").strip() if env_var else ""
        if not val and placeholder in env_overrides:
            val = str(env_overrides[placeholder]).strip()
        if not val and spec.get("default") is not None:
            val = str(spec["default"]).strip()
        if val:
            resolved_vars[placeholder] = val
        elif spec.get("required"):
            missing_required.append(f"variable '{placeholder}' (env: {env_var or 'n/a'})")

    for placeholder, spec in (config.get("credentials") or {}).items():
        if not isinstance(spec, dict):
            continue
        env_var = str(spec.get("env") or "").strip()
        val = os.environ.get(env_var, "").strip() if env_var else ""
        if val:
            resolved_creds[placeholder] = val
        elif spec.get("required"):
            missing_required.append(f"credential '{placeholder}' (env: {env_var or 'n/a'})")

    return resolved_vars, resolved_creds, missing_required


def replace_placeholders_recursive(obj: Any, replacements: dict[str, str]) -> Any:
    """Recursively replace placeholder strings in nested dicts/lists."""
    if not replacements:
        return obj
    if isinstance(obj, str):
        out = obj
        for placeholder, value in replacements.items():
            if placeholder in out:
                out = out.replace(placeholder, value)
        return out
    if isinstance(obj, list):
        return [replace_placeholders_recursive(item, replacements) for item in obj]
    if isinstance(obj, dict):
        return {k: replace_placeholders_recursive(v, replacements) for k, v in obj.items()}
    return obj


def validate_workflow_folder(
    workflow_dir: Path,
    env_name: str | None = None,
    envs_dir: Path = DEFAULT_ENVIRONMENTS_DIR,
    allow_missing_env: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate manifest, workflow JSON structure, secret hygiene, and required env vars."""
    config = load_json_file(workflow_dir / "config.json")
    wf_filename = str(config.get("workflow_file") or "workflow.json")
    wf_path = workflow_dir / wf_filename
    wf_data = load_json_file(wf_path)

    if not wf_data.get("name") or not isinstance(wf_data.get("name"), str):
        raise DeployError(f"{wf_path}: missing string 'name'")
    nodes = wf_data.get("nodes")
    if not isinstance(nodes, list) or len(nodes) == 0:
        raise DeployError(f"{wf_path}: 'nodes' must be a non-empty list")

    node_names: set[str] = set()
    for idx, node in enumerate(nodes):
        if not isinstance(node, dict):
            raise DeployError(f"{wf_path}: node at index {idx} must be an object")
        n_name = node.get("name")
        if not n_name or not isinstance(n_name, str):
            raise DeployError(f"{wf_path}: node at index {idx} missing 'name'")
        if n_name in node_names:
            raise DeployError(f"{wf_path}: duplicate node name '{n_name}'")
        node_names.add(n_name)
        if not node.get("type") or not isinstance(node.get("type"), str):
            raise DeployError(f"{wf_path}: node '{n_name}' missing 'type'")
        if node.get("typeVersion") is None:
            raise DeployError(f"{wf_path}: node '{n_name}' missing 'typeVersion'")

    connections = wf_data.get("connections")
    if not isinstance(connections, dict):
        raise DeployError(f"{wf_path}: 'connections' must be an object")
    for src, branches in connections.items():
        if src not in node_names:
            raise DeployError(f"{wf_path}: connection source '{src}' does not exist in nodes")
        if not isinstance(branches, dict):
            raise DeployError(f"{wf_path}: connections for '{src}' must be an object")
        for branch_groups in branches.values():
            if not isinstance(branch_groups, list):
                continue
            for group in branch_groups:
                if not isinstance(group, list):
                    continue
                for edge in group:
                    target = edge.get("node") if isinstance(edge, dict) else None
                    if target and target not in node_names:
                        raise DeployError(
                            f"{wf_path}: connection '{src}' -> '{target}' points to missing node"
                        )

    raw_text = wf_path.read_text(encoding="utf-8") + "\n" + (workflow_dir / "config.json").read_text(
        encoding="utf-8"
    )
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(raw_text):
            raise DeployError(
                f"Potential leaked {label} detected in {workflow_dir.name}. "
                "Replace real secrets with placeholders configured in config.json."
            )

    if env_name:
        load_environment(env_name, envs_dir)
        _, _, missing_required = resolve_mappings(config, env_name)
        if missing_required and not allow_missing_env:
            raise DeployError(
                f"Missing required configuration for env '{env_name}': "
                + ", ".join(missing_required)
            )

    return config, wf_data


def clean_settings(settings: dict[str, Any] | None) -> dict[str, Any]:
    """Filter workflow settings to keys accepted by the n8n Public API."""
    if not isinstance(settings, dict):
        return {"executionOrder": "v1"}
    filtered = {k: v for k, v in settings.items() if k in ALLOWED_SETTINGS_KEYS}
    if "executionOrder" not in filtered:
        filtered["executionOrder"] = "v1"
    return filtered


def preserve_remote_credentials(
    nodes: list[dict[str, Any]],
    remote_workflow: dict[str, Any],
    unresolved_placeholders: set[str],
) -> None:
    """Keep existing server credential IDs when local credential placeholders are unresolved."""
    if not unresolved_placeholders:
        return
    remote_by_name = {
        n.get("name"): n for n in (remote_workflow.get("nodes") or []) if isinstance(n, dict)
    }
    for node in nodes:
        creds = node.get("credentials")
        if not isinstance(creds, dict):
            continue
        remote_node = remote_by_name.get(node.get("name"))
        remote_creds = remote_node.get("credentials") if isinstance(remote_node, dict) else None
        if not isinstance(remote_creds, dict):
            continue
        for cred_type, cred_ref in creds.items():
            if not isinstance(cred_ref, dict):
                continue
            cred_id = str(cred_ref.get("id") or "")
            if cred_id in unresolved_placeholders and isinstance(remote_creds.get(cred_type), dict):
                remote_ref = remote_creds[cred_type]
                if remote_ref.get("id"):
                    cred_ref["id"] = remote_ref["id"]
                if remote_ref.get("name"):
                    cred_ref["name"] = remote_ref["name"]


def render_workflow_payload(
    wf_data: dict[str, Any],
    config: dict[str, Any],
    env_name: str,
    remote_workflow: dict[str, Any] | None = None,
    overwrite_placeholders: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """Build a clean n8n Public API payload with substituted variables and credentials."""
    resolved_vars, resolved_creds, _ = resolve_mappings(config, env_name)
    all_replacements = {**resolved_vars, **resolved_creds}

    rendered_nodes = replace_placeholders_recursive(
        copy.deepcopy(wf_data.get("nodes") or []),
        all_replacements,
    )
    rendered_connections = replace_placeholders_recursive(
        copy.deepcopy(wf_data.get("connections") or {}),
        all_replacements,
    )

    unresolved_cred_placeholders = {
        p for p in (config.get("credentials") or {}) if p not in resolved_creds
    }
    if remote_workflow is not None and not overwrite_placeholders:
        preserve_remote_credentials(
            rendered_nodes, remote_workflow, unresolved_cred_placeholders
        )

    unresolved_var_placeholders = [
        p for p in (config.get("variables") or {}) if p not in resolved_vars
    ]

    payload = {
        "name": wf_data["name"],
        "nodes": rendered_nodes,
        "connections": rendered_connections,
        "settings": clean_settings(wf_data.get("settings")),
    }
    return payload, unresolved_var_placeholders


def sanitize_pulled_workflow(
    remote_workflow: dict[str, Any],
    config: dict[str, Any],
    env_name: str,
) -> dict[str, Any]:
    """Strip server metadata and restore placeholders for clean Git commits."""
    resolved_vars, resolved_creds, _ = resolve_mappings(config, env_name)
    reverse_replacements: dict[str, str] = {}
    for placeholder, real_val in resolved_vars.items():
        if real_val:
            reverse_replacements[real_val] = placeholder
    for placeholder, real_val in resolved_creds.items():
        if real_val:
            reverse_replacements[real_val] = placeholder

    cleaned = {
        k: copy.deepcopy(v)
        for k, v in remote_workflow.items()
        if k not in VOLATILE_SERVER_FIELDS
    }
    if "settings" in cleaned:
        cleaned["settings"] = clean_settings(cleaned.get("settings"))
    if isinstance(cleaned.get("tags"), list):
        cleaned["tags"] = [
            {"name": t["name"]} if isinstance(t, dict) and "name" in t else {"name": str(t)}
            for t in cleaned["tags"]
        ]

    # Sort longest values first to avoid partial substring collisions during reverse substitution
    for real_val in sorted(reverse_replacements, key=len, reverse=True):
        placeholder = reverse_replacements[real_val]
        cleaned = replace_placeholders_recursive(cleaned, {real_val: placeholder})

    # Re-sanitize any remaining credential IDs in nodes if a credential placeholder matches
    cred_placeholders = list((config.get("credentials") or {}).keys())
    if len(cred_placeholders) > 0:
        for node in cleaned.get("nodes") or []:
            creds = node.get("credentials") if isinstance(node, dict) else None
            if not isinstance(creds, dict):
                continue
            for cred_type, cred_ref in creds.items():
                if not isinstance(cred_ref, dict):
                    continue
                cid = str(cred_ref.get("id") or "")
                if cid in resolved_creds.values():
                    for ph, rv in resolved_creds.items():
                        if rv == cid:
                            cred_ref["id"] = ph
                            break
                elif cid and not cid.startswith("REPLACE_WITH_"):
                    # Heuristic match by credential type if env var wasn't exported during pull
                    if cred_type == "googleApi" and "REPLACE_WITH_GOOGLE_SERVICE_ACCOUNT_CREDENTIAL_ID" in cred_placeholders:
                        cred_ref["id"] = "REPLACE_WITH_GOOGLE_SERVICE_ACCOUNT_CREDENTIAL_ID"
                    elif cred_type in ("httpHeaderAuth", "httpTemplatedCustomAuth") and "REPLACE_WITH_OPENROUTER_CREDENTIAL_ID" in cred_placeholders:
                        cred_ref["id"] = "REPLACE_WITH_OPENROUTER_CREDENTIAL_ID"

    cleaned["active"] = False
    return cleaned


class N8nApiClient:
    """Minimal HTTP client for the official n8n Public REST API (/api/v1)."""

    def __init__(self, base_url: str, api_key: str, timeout: int = 30) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _request(self, method: str, path: str, body: Any = None) -> Any:
        url = f"{self.base_url}{path}"
        headers = {
            "X-N8N-API-KEY": self.api_key,
            "Accept": "application/json",
        }
        data: bytes | None = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise DeployError(f"n8n API {method} {path} failed (HTTP {exc.code}): {err_body}") from exc
        except urllib.error.URLError as exc:
            raise DeployError(f"Cannot reach n8n API at {url}: {exc.reason}") from exc

    def _paginate(self, base_path: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            params: dict[str, str] = {"limit": "250"}
            if cursor:
                params["cursor"] = cursor
            query = urllib.parse.urlencode(params)
            res = self._request("GET", f"{base_path}?{query}")
            page_items = res.get("data") if isinstance(res, dict) else res
            if isinstance(page_items, list):
                items.extend(page_items)
            cursor = res.get("nextCursor") if isinstance(res, dict) else None
            if not cursor:
                break
        return items

    def list_workflows(self) -> list[dict[str, Any]]:
        return self._paginate("/api/v1/workflows")

    def get_workflow(self, workflow_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/v1/workflows/{urllib.parse.quote(workflow_id)}")

    def create_workflow(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/api/v1/workflows", payload)

    def update_workflow(self, workflow_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", f"/api/v1/workflows/{urllib.parse.quote(workflow_id)}", payload)

    def activate_workflow(self, workflow_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/workflows/{urllib.parse.quote(workflow_id)}/activate")

    def deactivate_workflow(self, workflow_id: str) -> dict[str, Any]:
        return self._request(
            "POST", f"/api/v1/workflows/{urllib.parse.quote(workflow_id)}/deactivate"
        )

    def list_tags(self) -> list[dict[str, Any]]:
        return self._paginate("/api/v1/tags")

    def create_tag(self, name: str) -> dict[str, Any]:
        return self._request("POST", "/api/v1/tags", {"name": name})

    def update_workflow_tags(self, workflow_id: str, tag_ids: list[str]) -> Any:
        body = [{"id": tid} for tid in tag_ids]
        return self._request(
            "PUT", f"/api/v1/workflows/{urllib.parse.quote(workflow_id)}/tags", body
        )


def resolve_remote_workflow(
    client: N8nApiClient,
    config: dict[str, Any],
    wf_name: str,
    env_name: str,
    explicit_id: str | None = None,
) -> dict[str, Any] | None:
    """Locate a workflow on the server by configured ID or unique exact name."""
    target_id = explicit_id or (config.get("environments") or {}).get(env_name, {}).get("workflow_id")
    if target_id:
        try:
            return client.get_workflow(str(target_id))
        except DeployError as exc:
            if "HTTP 404" not in str(exc):
                raise

    matches = [w for w in client.list_workflows() if w.get("name") == wf_name]
    if len(matches) > 1:
        ids = ", ".join(str(m.get("id")) for m in matches)
        raise DeployError(
            f"Multiple remote workflows named '{wf_name}' found ({ids}). "
            f"Set environments.{env_name}.workflow_id in config.json to disambiguate."
        )
    if len(matches) == 1:
        return client.get_workflow(str(matches[0]["id"]))
    return None


def sync_tags(client: N8nApiClient, workflow_id: str, tag_names: list[str]) -> list[str]:
    """Ensure all desired tags exist on n8n and assign them to the workflow."""
    clean_names = [str(t).strip() for t in tag_names if str(t).strip()]
    if not clean_names:
        return []
    existing_by_name = {t["name"]: t["id"] for t in client.list_tags() if "name" in t and "id" in t}
    tag_ids: list[str] = []
    for name in clean_names:
        tid = existing_by_name.get(name)
        if not tid:
            created = client.create_tag(name)
            tid = created["id"]
            existing_by_name[name] = tid
        tag_ids.append(str(tid))
    client.update_workflow_tags(workflow_id, tag_ids)
    return clean_names


def desired_active_state(
    config: dict[str, Any],
    env_cfg: dict[str, Any],
    env_name: str,
    activate_flag: bool,
    deactivate_flag: bool,
) -> bool:
    """Compute target workflow active state from CLI flags, config.json, or env defaults."""
    if activate_flag:
        return True
    if deactivate_flag:
        return False
    env_section = (config.get("environments") or {}).get(env_name, {})
    if isinstance(env_section, dict) and "active" in env_section:
        return bool(env_section["active"])
    return bool(env_cfg.get("default_active", False))


def compute_concise_diff(remote_wf: dict[str, Any], local_payload: dict[str, Any]) -> str:
    """Return a concise unified diff comparing canonical remote vs local payloads."""
    remote_comparable = {
        "name": remote_wf.get("name"),
        "nodes": remote_wf.get("nodes") or [],
        "connections": remote_wf.get("connections") or {},
        "settings": clean_settings(remote_wf.get("settings")),
    }
    a = json.dumps(remote_comparable, indent=2, ensure_ascii=False, sort_keys=True).splitlines()
    b = json.dumps(local_payload, indent=2, ensure_ascii=False, sort_keys=True).splitlines()
    diff_lines = list(difflib.unified_diff(a, b, fromfile="remote", tofile="local", n=2))
    if not diff_lines:
        return "(no node/connection/setting changes)"
    if len(diff_lines) > 80:
        return "\n".join(diff_lines[:80] + [f"... ({len(diff_lines) - 80} more diff lines)"])
    return "\n".join(diff_lines)


def cmd_list(args: argparse.Namespace) -> int:
    workflows = discover_workflows(Path(args.workflows_dir))
    if not workflows:
        print("No workflow folders with config.json found.")
        return 0
    for folder, cfg in workflows:
        envs = ", ".join((cfg.get("environments") or {}).keys()) or "-"
        tags = ", ".join(cfg.get("tags") or []) or "-"
        print(f"{folder.name}  |  envs: [{envs}]  |  tags: [{tags}]  |  {cfg.get('description', '')}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    wf_dir = resolve_workflow_dir(args.workflow, Path(args.workflows_dir))
    config, wf_data = validate_workflow_folder(
        wf_dir,
        env_name=args.env,
        envs_dir=Path(args.envs_dir),
        allow_missing_env=args.allow_missing_env,
    )
    print(
        f"VALID: {args.workflow} ('{wf_data['name']}', {len(wf_data['nodes'])} nodes"
        + (f", env={args.env}" if args.env else "")
        + ")"
    )
    if args.env:
        _, _, _ = resolve_mappings(config, args.env)
    return 0


def cmd_deploy(args: argparse.Namespace) -> int:
    wf_dir = resolve_workflow_dir(args.workflow, Path(args.workflows_dir))
    env_cfg = load_environment(args.env, Path(args.envs_dir))
    config, wf_data = validate_workflow_folder(
        wf_dir, env_name=args.env, envs_dir=Path(args.envs_dir)
    )
    base_url, api_key, timeout = resolve_n8n_connection(env_cfg)
    client = N8nApiClient(base_url, api_key, timeout=timeout)

    remote = resolve_remote_workflow(client, config, wf_data["name"], args.env)
    payload, unresolved_vars = render_workflow_payload(
        wf_data,
        config,
        args.env,
        remote_workflow=remote,
        overwrite_placeholders=args.overwrite_placeholders,
    )
    target_active = desired_active_state(
        config, env_cfg, args.env, args.activate, args.deactivate
    )
    desired_tags = [str(t) for t in (config.get("tags") or [])]

    action = f"UPDATE {remote['id']}" if remote else "CREATE"
    if args.dry_run:
        print(f"[DRY-RUN] {action} workflow '{payload['name']}' on {base_url} (env={args.env})")
        print(f"[DRY-RUN] Target active: {target_active} | Tags: {desired_tags}")
        if unresolved_vars:
            print(f"[DRY-RUN] Unresolved optional placeholders kept: {unresolved_vars}")
        if remote:
            print(compute_concise_diff(remote, payload))
        return 0

    if remote:
        saved = client.update_workflow(str(remote["id"]), payload)
        wf_id = str(saved.get("id") or remote["id"])
    else:
        saved = client.create_workflow(payload)
        wf_id = str(saved["id"])

    synced_tags = sync_tags(client, wf_id, desired_tags)
    if target_active:
        client.activate_workflow(wf_id)
    else:
        client.deactivate_workflow(wf_id)

    print(
        f"DEPLOYED ({action}): '{payload['name']}' -> id={wf_id}, "
        f"url={base_url}/workflow/{wf_id}, active={target_active}, tags={synced_tags}"
    )
    return 0


def cmd_pull(args: argparse.Namespace) -> int:
    wf_dir = resolve_workflow_dir(args.workflow, Path(args.workflows_dir))
    env_cfg = load_environment(args.env, Path(args.envs_dir))
    config = load_json_file(wf_dir / "config.json")
    wf_filename = str(config.get("workflow_file") or "workflow.json")
    wf_path = wf_dir / wf_filename
    local_name = wf_data_name = (
        load_json_file(wf_path).get("name") if wf_path.is_file() else config.get("name")
    )

    base_url, api_key, timeout = resolve_n8n_connection(env_cfg)
    client = N8nApiClient(base_url, api_key, timeout=timeout)
    remote = resolve_remote_workflow(
        client, config, str(local_name), args.env, explicit_id=args.workflow_id
    )
    if not remote:
        raise DeployError(
            f"Workflow '{wf_data_name}' not found on {base_url} (env={args.env})."
        )

    sanitized = sanitize_pulled_workflow(remote, config, args.env)
    output_text = json.dumps(sanitized, indent=2, ensure_ascii=False) + "\n"

    if args.dry_run:
        print(f"[DRY-RUN] Would write {wf_path} from remote id={remote['id']} ({len(sanitized.get('nodes', []))} nodes)")
        return 0

    wf_path.write_text(output_text, encoding="utf-8")
    print(
        f"PULLED: remote id={remote['id']} -> {wf_path} ({len(sanitized.get('nodes', []))} nodes, sanitized)"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate, deploy, list, and pull folder-based n8n workflows."
    )
    parser.add_argument(
        "--workflows-dir",
        default=str(DEFAULT_WORKFLOWS_DIR),
        help="Path to workflows directory (default: ./workflows)",
    )
    parser.add_argument(
        "--envs-dir",
        default=str(DEFAULT_ENVIRONMENTS_DIR),
        help="Path to environments directory (default: ./environments)",
    )
    parser.add_argument(
        "--dotenv",
        default=str(REPO_ROOT / ".env"),
        help="Optional .env file to load when variables are unset",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List available workflow folders")

    p_val = sub.add_parser("validate", help="Validate a workflow folder locally")
    p_val.add_argument("workflow", help="Workflow folder name under workflows/")
    p_val.add_argument("--env", help="Optional target environment to check required vars")
    p_val.add_argument(
        "--allow-missing-env",
        action="store_true",
        help="Skip missing required env var check (useful for PR validation)",
    )

    p_dep = sub.add_parser("deploy", help="Deploy a workflow folder to an n8n instance")
    p_dep.add_argument("workflow", help="Workflow folder name under workflows/")
    p_dep.add_argument("--env", required=True, help="Target environment (e.g. local, dev, prod)")
    p_dep.add_argument("--dry-run", action="store_true", help="Preview changes without mutating n8n")
    act_group = p_dep.add_mutually_exclusive_group()
    act_group.add_argument("--activate", action="store_true", help="Force activate after deploy")
    act_group.add_argument("--deactivate", action="store_true", help="Force deactivate after deploy")
    p_dep.add_argument(
        "--overwrite-placeholders",
        action="store_true",
        help="Overwrite server credential IDs even if credential env vars are unset",
    )

    p_pull = sub.add_parser("pull", help="Pull a workflow from n8n back into its Git folder")
    p_pull.add_argument("workflow", help="Workflow folder name under workflows/")
    p_pull.add_argument("--env", required=True, help="Source environment (e.g. local, dev, prod)")
    p_pull.add_argument("--workflow-id", help="Optional explicit n8n workflow ID override")
    p_pull.add_argument("--dry-run", action="store_true", help="Preview pull without writing files")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.dotenv:
        load_dotenv(Path(args.dotenv))

    try:
        if args.command == "list":
            return cmd_list(args)
        if args.command == "validate":
            return cmd_validate(args)
        if args.command == "deploy":
            return cmd_deploy(args)
        if args.command == "pull":
            return cmd_pull(args)
        parser.print_help()
        return 2
    except DeployError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
