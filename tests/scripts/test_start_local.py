from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture
def startup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    path = Path(__file__).resolve().parents[2] / "scripts" / "start_local.py"
    spec = importlib.util.spec_from_file_location("start_local_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    (tmp_path / ".env.example").write_text("ROBOLOG_RAG_ENABLED=false\n")
    return module


def settings(*, rag: bool = False) -> dict[str, Any]:
    return {
        "services": {
            "api": {
                "environment": {"ROBOLOG_RAG_ENABLED": str(rag).lower()},
                "ports": [{"target": 8000, "published": "18000"}],
            },
            "grafana": {"ports": [{"target": 3000, "published": "13000"}]},
            "rabbitmq": {"ports": [{"target": 15672, "published": "15673"}]},
            "clickhouse": {"ports": [{"target": 8123, "published": "18123"}]},
        }
    }


def test_full_start_preserves_env_selects_profiles_and_opens_only_ready_pages(
    startup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = "ROBOLOG_MODEL_API_KEY=existing-private-value\n"
    (startup.ROOT / ".env").write_text(original)
    calls: list[tuple[list[str], dict[str, str]]] = []
    events: list[str] = []

    def run(command: list[str], env: dict[str, str], **kwargs: Any) -> Any:
        calls.append((command, dict(env)))
        if "up" in command:
            events.append("up")
        return subprocess.CompletedProcess(command, 0, json.dumps(settings(rag=True)), "")

    monkeypatch.setattr(startup, "run", run)
    monkeypatch.setattr(startup, "wait_http", lambda url, deadline: events.append("ready:" + url))
    monkeypatch.setattr(
        startup.webbrowser, "open", lambda url, **kw: events.append("open:" + url) or True
    )
    args = argparse.Namespace(core=False, no_build=False, timeout=10, no_browser=False)
    startup.start(args, ["docker"], {"DISPLAY": ":0"})
    assert (startup.ROOT / ".env").read_text() == original
    up = next((cmd, env) for cmd, env in calls if "up" in cmd)
    assert all(profile in up[0] for profile in startup.PROFILES)
    assert "--wait" in up[0] and "--no-build" in up[0] and "diagnosis-worker" not in up[0]
    stages = [
        next(token for token in cmd if token in {"build", "stop", "up"})
        for cmd, _ in calls
        if any(token in cmd for token in {"build", "stop", "up"})
    ]
    assert stages == ["build", "stop", "up"]
    assert up[1]["ROBOLOG_CELERY_EXTRAS"] == "queue,rag"
    assert up[1]["ROBOLOG_ENABLE_OCR"] == "true"
    assert up[1]["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://otel-collector:4318"
    assert any("stop" in cmd and "diagnosis-worker" in cmd for cmd, _ in calls)
    assert events.index("ready:http://localhost:18000/health/ready") < events.index(
        "open:http://localhost:18000"
    )
    assert events.index("ready:http://localhost:13000/api/health") < events.index(
        "open:http://localhost:13000"
    )
    assert any("celery-worker" in cmd and "ping" in cmd for cmd, _ in calls)


def test_core_start_creates_env_and_stops_optional_consumers(
    startup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], env: dict[str, str], **kwargs: Any) -> Any:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, json.dumps(settings()), "")

    monkeypatch.setattr(startup, "run", run)
    monkeypatch.setattr(startup, "wait_http", lambda *args: None)
    monkeypatch.setattr(
        startup.webbrowser, "open", lambda *a, **kw: pytest.fail("browser disabled")
    )
    startup.start(
        argparse.Namespace(core=True, no_build=True, timeout=10, no_browser=True), ["docker"], {}
    )
    assert (startup.ROOT / ".env").read_text() == "ROBOLOG_RAG_ENABLED=false\n"
    assert (startup.ROOT / ".env").stat().st_mode & 0o777 == 0o600
    up = next(cmd for cmd in calls if "up" in cmd)
    assert "--profile" not in up and "--no-build" in up
    stop = next(cmd for cmd in calls if "stop" in cmd)
    assert "dispatcher" in stop and "celery-worker" in stop
    assert not any("down" in cmd or "-v" in cmd for cmd in calls)


def test_failed_start_never_opens_browser(startup: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], env: dict[str, str], **kwargs: Any) -> Any:
        calls.append(command)
        if "up" in command:
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0, json.dumps(settings()), "")

    monkeypatch.setattr(startup, "run", run)
    monkeypatch.setattr(startup.webbrowser, "open", lambda *a, **kw: pytest.fail("startup failed"))
    with pytest.raises(subprocess.CalledProcessError):
        startup.start(
            argparse.Namespace(core=False, no_build=False, timeout=10, no_browser=False),
            ["docker"],
            {},
        )
    assert calls[-1][-2:] == ["ps", "--all"]


def test_failed_build_keeps_previous_consumer(
    startup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], env: dict[str, str], **kwargs: Any) -> Any:
        calls.append(command)
        if "build" in command:
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0, json.dumps(settings()), "")

    monkeypatch.setattr(startup, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        startup.start(
            argparse.Namespace(core=False, no_build=False, timeout=10, no_browser=True),
            ["docker"],
            {},
        )
    assert not any("stop" in command or "up" in command for command in calls)


def test_noninteractive_docker_denial_has_actionable_message(
    startup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(startup.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(startup.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(
        startup, "run", lambda cmd, env, **kw: subprocess.CompletedProcess(cmd, 1, "", "")
    )
    with pytest.raises(RuntimeError, match="本机终端"):
        startup.docker_command({}, start_daemon=True)


def test_sudo_docker_preserves_only_relevant_override_names(
    startup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def execute(cmd: list[str], **kwargs: Any) -> Any:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(startup.subprocess, "run", execute)
    startup.run(
        ["sudo", "-n", "docker", "compose", "config"],
        {
            "ROBOLOG_ENABLE_OCR": "true",
            "OTEL_EXPORTER_OTLP_ENDPOINT": "endpoint",
            "UNRELATED_SECRET": "private-value",
        },
    )
    assert calls[0][1] == "--preserve-env=OTEL_EXPORTER_OTLP_ENDPOINT,ROBOLOG_ENABLE_OCR"
    assert not any("private-value" in item for item in calls[0])


def test_http_probe_retries_then_obeys_deadline(
    startup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    calls = [0]

    def probe(url: str, **kwargs: Any) -> Any:
        calls[0] += 1
        raise startup.urllib.error.URLError("not ready")

    monkeypatch.setattr(startup.urllib.request, "urlopen", probe)
    monkeypatch.setattr(startup.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        startup.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    with pytest.raises(RuntimeError, match="服务等待超时"):
        startup.wait_http("http://localhost:18000/health/ready", 2)
    assert calls[0] == 2


def test_celery_waits_for_consumer_before_reporting_ready(
    startup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    attempts = [0]

    def run(cmd: list[str], env: dict[str, str], **kwargs: Any) -> Any:
        attempts[0] += 1
        return subprocess.CompletedProcess(cmd, 1 if attempts[0] == 1 else 0, "", "")

    monkeypatch.setattr(startup, "run", run)
    monkeypatch.setattr(startup.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        startup.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    startup.wait_celery(["docker", "compose"], {}, 10)
    assert attempts[0] == 2


def test_stop_keeps_data_and_does_not_create_env(
    startup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(startup, "docker_command", lambda env, **kw: ["docker"])

    def run(cmd: list[str], env: dict[str, str], **kwargs: Any) -> Any:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(startup, "run", run)
    assert startup.main(["stop"]) == 0
    assert not (startup.ROOT / ".env").exists()
    stop = calls[-1]
    assert "stop" in stop and "postgres-diagnosis" in stop
    assert all(profile in stop for profile in startup.PROFILES)
    assert "down" not in stop and "--volumes" not in stop
