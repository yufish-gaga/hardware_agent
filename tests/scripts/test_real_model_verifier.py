from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import httpx
import pytest


@pytest.fixture
def verifier() -> Any:
    path = Path(__file__).resolve().parents[2] / "scripts" / "verify_real_model_e2e.py"
    spec = importlib.util.spec_from_file_location("real_model_verifier_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_real_model_preflight_rejects_missing_config_without_submitting_logs(
    verifier: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = []

    def server(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        return httpx.Response(200, json={"model_configured": False, "rag_enabled": False})

    client = httpx.Client(transport=httpx.MockTransport(server), base_url="http://fixture")
    monkeypatch.setattr(verifier.httpx, "Client", lambda **kwargs: client)
    with pytest.raises(RuntimeError, match="configure ROBOLOG_MODEL"):
        verifier.verify("http://fixture", tmp_path, rag=True)
    assert requests == ["/health/pipeline"]


@pytest.mark.parametrize("failure", ["none", "index", "citation"])
def test_feedback_rag_verifier_requires_review_index_and_independent_citations(
    verifier: Any, failure: str
) -> None:
    requests: list[str] = []
    reviewed = []

    def server(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requests.append(path)
        if path == "/v1/incidents/source/feedback":
            return httpx.Response(200, json={"incident": {"incident_id": "source"}})
        if path == "/v1/knowledge/documents":
            return httpx.Response(
                200,
                json=[
                    {
                        "document_id": "feedback-document",
                        "review_status": "pending",
                        "document": {"source_incident_id": "source"},
                    }
                ],
            )
        if path.endswith("/review"):
            reviewed.append(True)
            return httpx.Response(200, json={"review_status": "approved"})
        if path == "/v1/knowledge/documents/feedback-document":
            assert reviewed
            return httpx.Response(
                200,
                json={
                    "active_index_version": "pinned",
                    "index_job": {
                        "status": "failed" if failure == "index" else "succeeded",
                        "error": "fixture index failure",
                    },
                },
            )
        if path == "/v1/logs":
            return httpx.Response(202, json={"status_url": "/v1/ingestions/new-job"})
        if path == "/v1/ingestions/new-job":
            return httpx.Response(200, json={"status": "succeeded"})
        if path == "/v1/incidents":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "incident": {
                                "incident_id": "independent-target",
                                "diagnosis_status": "succeeded",
                                "lineage": {"model_name": "fixture-provider"},
                                "root_causes": [{"code": "MOTOR_STALL"}],
                                "knowledge_refs": []
                                if failure == "citation"
                                else [{"document_id": "feedback-document"}],
                            }
                        }
                    ]
                },
            )
        raise AssertionError(path)

    with httpx.Client(transport=httpx.MockTransport(server), base_url="http://fixture") as client:
        if failure == "none":
            result = verifier._verify_feedback_rag(client, {"incident_id": "source"}, "fixture-run")
            assert result["target_incident_id"] != result["source_incident_id"]
            assert result["knowledge_refs"] and result["predicted_root_cause"] == "MOTOR_STALL"
        else:
            with pytest.raises(
                RuntimeError, match="indexing failed" if failure == "index" else "did not cite"
            ):
                verifier._verify_feedback_rag(client, {"incident_id": "source"}, "fixture-run")
            if failure == "index":
                assert "/v1/logs" not in requests
    assert reviewed == [True]


@pytest.mark.parametrize("failure", ["none", "fallback", "root_cause"])
def test_model_acceptance_rejects_fallback_and_wrong_label(verifier: Any, failure: str) -> None:
    incident = {
        "diagnosis_status": "fallback" if failure == "fallback" else "succeeded",
        "lineage": {"model_name": "fixture-provider"},
        "root_causes": [{"code": "MOTOR_OVERHEAT" if failure == "root_cause" else "MOTOR_STALL"}],
    }
    if failure == "none":
        verifier._require_model_diagnosis(incident, "MOTOR_STALL")
    else:
        with pytest.raises(RuntimeError, match="fell back" if failure == "fallback" else "labeled"):
            verifier._require_model_diagnosis(incident, "MOTOR_STALL")


@pytest.mark.parametrize("failure", ["none", "operator", "attributes"])
def test_parser_acceptance_checks_held_out_output(verifier: Any, failure: str) -> None:
    def server(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/canonical-logs"
        assert request.url.params["robot_id"] == "new-robot"
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "canonical": {
                            "operator_id": "builtin" if failure == "operator" else "generated",
                            "operator_version": "1.0.0",
                            "parse_status": "success",
                            "attributes": {
                                "rpm": 1200 if failure == "attributes" else 875,
                                "status": "RUNNING",
                            },
                        }
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(server), base_url="http://fixture") as client:
        spec = {"metadata": {"parser_id": "generated", "version": "1.0.0"}}
        if failure == "none":
            assert (
                verifier._verify_parser_output(client, "new-robot", spec)["attributes"]["rpm"]
                == 875
            )
        else:
            with pytest.raises(RuntimeError, match="held-out sample"):
                verifier._verify_parser_output(client, "new-robot", spec)
