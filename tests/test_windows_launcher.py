import re
import os
from pathlib import Path
import subprocess
import time

import pytest
import httpx
from dotenv import dotenv_values

from scripts.windows_launcher import configure_runtime_cache, initialize_config


def test_first_run_creates_token_and_preserves_existing_configuration(tmp_path):
    template = tmp_path / "example.env"
    template.write_text("MOCK_MODE=true\nAPI_TOKEN=\n", encoding="utf-8")
    data = tmp_path / "user-data"

    assert initialize_config(data, template)
    original = (data / ".env").read_text(encoding="utf-8")
    assert re.search(r"^API_TOKEN=[A-Za-z0-9_-]{30,}$", original, re.MULTILINE)

    template.write_text("MOCK_MODE=false\nAPI_TOKEN=\n", encoding="utf-8")
    assert not initialize_config(data, template)
    assert (data / ".env").read_text(encoding="utf-8") == original


def test_missing_token_template_fails_without_writing_config(tmp_path):
    template = tmp_path / "example.env"
    template.write_text("MOCK_MODE=true\n", encoding="utf-8")
    data = tmp_path / "user-data"

    with pytest.raises(ValueError, match="missing API_TOKEN"):
        initialize_config(data, template)
    assert not (data / ".env").exists()


def test_runtime_cache_defaults_to_user_data_and_respects_overrides(tmp_path, monkeypatch):
    key = "COPILOT_CLI_EXTRACT_DIR"
    monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text("", encoding="utf-8")
    configure_runtime_cache(tmp_path)
    assert os.environ[key] == str(tmp_path / "copilot-runtime")

    monkeypatch.setenv(key, "environment-cache")
    (tmp_path / ".env").write_text(f"{key}=file-cache\n", encoding="utf-8")
    configure_runtime_cache(tmp_path)
    assert os.environ[key] == "environment-cache"

    monkeypatch.delenv(key)
    configure_runtime_cache(tmp_path)
    assert os.environ[key] == "file-cache"


@pytest.mark.skipif(not os.environ.get("AI_DLC_WINDOWS_EXE"), reason="No packaged executable specified")
def test_packaged_application_runs_outside_checkout(tmp_path):
    executable = Path(os.environ["AI_DLC_WINDOWS_EXE"]).resolve()
    env = os.environ.copy()
    for key in ("API_TOKEN", "MOCK_MODE", "DATABASE_URL", "AI_DLC_V2_DATA",
                "RUN_DB_PATH", "WORKFLOW_DB_PATH", "WORKSPACE_ROOT", "GITHUB_ORGANIZATION",
                "COPILOT_CLI_EXTRACT_DIR"):
        env.pop(key, None)
    env["LOCALAPPDATA"] = str(tmp_path)
    env["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
    env["COPILOT_CLI_PATH"] = str(tmp_path)
    log_path = tmp_path / "application.log"
    with log_path.open("w+", encoding="utf-8") as log:
        process = subprocess.Popen(
            [str(executable), "--no-browser"], cwd=tmp_path, env=env,
            stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 120
            url = None
            while time.monotonic() < deadline:
                log.flush()
                output = log_path.read_text(encoding="utf-8", errors="replace")
                match = re.search(r"AI DLC: (http://127\.0\.0\.1:\d+)", output)
                if match:
                    url = match.group(1)
                    try:
                        if httpx.get(f"{url}/health").status_code == 200:
                            break
                    except httpx.RequestError:
                        pass
                if process.poll() is not None:
                    pytest.fail(f"Packaged application exited:\n{output}")
                time.sleep(0.25)
            else:
                pytest.fail(f"Packaged application did not become ready:\n{output}")

            token = dotenv_values(tmp_path / "AI-DLC" / ".env")["API_TOKEN"]
            page = httpx.get(url)
            assert page.status_code == 200
            script = re.search(r'src="(main-[^"]+\.js)"', page.text)
            assert script and httpx.get(f"{url}/{script.group(1)}").status_code == 200
            assert httpx.get(f"{url}/api/stacks").status_code == 401
            response = httpx.get(f"{url}/api/stacks", headers={"Authorization": f"Bearer {token}"})
            assert response.status_code == 200
            assert response.json()["stacks"]
            assert (tmp_path / "AI-DLC" / "data" / "runs.sqlite3").is_file()
            headers = {"Authorization": f"Bearer {token}"}
            response = httpx.post(f"{url}/api/workflows", headers=headers, json={
                "jira_key": "TEST-123", "repository": "RogersCommunications/DOAT-Client-UI",
                "stack": "angular",
            })
            assert response.status_code == 202, response.text
            run_url = f"{url}/api/workflows/{response.json()['run_id']}"
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                state = httpx.get(run_url, headers=headers).json()
                if state["phase"] != "running":
                    break
                time.sleep(0.25)
            assert state["phase"] == "awaiting_approval", state
            assert state["pending_approval"]["type"] == "architecture_approval"
            base = f"{url}/api/v1/integrations"
            response = httpx.put(
                f"{base}/configuration/runtime", headers=headers,
                json={"values": {"mock_mode": "false"}, "confirm_live": True},
            )
            assert response.status_code == 200
            result = httpx.post(f"{base}/copilot/test", headers=headers, timeout=30).json()
            assert result["status"] == "ERROR"
            assert "operation=starting local process" in result["message"]
            assert "winerror=5" in result["message"]
            assert str(tmp_path) not in result["message"]
            second = subprocess.run(
                [str(executable), "--no-browser"], cwd=tmp_path, env=env,
                capture_output=True, text=True, timeout=30,
            )
            assert second.returncode != 0
            assert "already running" in second.stderr
        finally:
            process.terminate()
            process.wait(timeout=20)
