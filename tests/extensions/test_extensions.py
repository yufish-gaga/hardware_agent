from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import shutil
from collections.abc import Awaitable
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import select

from robolog_sentinel_agent_a.models import GeneratedParserSpec, VendorDocument
from robolog_sentinel_agent_a.retrieval import CONTEXT_LIMIT, parser_context
from robolog_sentinel_agent_a.service import AgentAService
from robolog_sentinel_control_api.app import create_app
from robolog_sentinel_control_api.config import Settings
from robolog_sentinel_control_api.db import Database, DiagnosisJob, utc_now
from robolog_sentinel_control_api.repository import LogRepository, canonical_request_hash
from robolog_sentinel_diagnosis_worker import DiagnosisWorker
from robolog_sentinel_diagnosis_worker.dispatcher import DiagnosisDispatcher
from robolog_sentinel_knowledge.documents import (
    DocumentRuntimeUnavailable,
    decode_file,
    extract_document,
)
from robolog_sentinel_knowledge.models import KnowledgeDocument
from robolog_sentinel_knowledge.repository import KnowledgeRepository
from robolog_sentinel_knowledge.retrieval import KnowledgeRetriever
from robolog_sentinel_knowledge.search import bm25, tokens
from robolog_sentinel_log_worker.worker import LogWorker
from robolog_sentinel_schemas import RawLogEnvelope, payload_sha256
from robolog_sentinel_schemas.models import HumanFeedback


async def with_ticker(scenario: Awaitable[None]) -> None:
    async def tick() -> None:
        while True:
            await asyncio.sleep(0.001)

    task = asyncio.create_task(tick())
    try:
        await scenario
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def vendor(content: str) -> VendorDocument:
    return VendorDocument(
        document_id="doc-1",
        tenant_id="tenant_demo",
        filename="manual.md",
        content=content,
        vendor="aurora",
        hardware_type="motor",
        model="AR-M1",
        firmware="1.2.0",
        content_type="application/json",
        sample_payloads=[{"rpm": 1200}],
    )


def pdf_bytes(*, scan: bool = False) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=200)
    stream = DecodedStreamObject()
    if scan:
        glyphs = {
            "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
            "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
            "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
        }
        commands = ["0 0 0 rg"]
        for letter_index, letter in enumerate("TEST"):
            for row, line in enumerate(glyphs[letter]):
                for column, filled in enumerate(line):
                    if filled == "1":
                        commands.append(
                            f"{40 + letter_index * 48 + column * 7} {150 - row * 7} 7 7 re f"
                        )
        stream.set_data(("\n".join(commands)).encode())
    else:
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
        )
        stream.set_data(b"BT /F1 18 Tf 30 100 Td (rpm is numeric) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def test_agent_a_large_context_keeps_late_fields_and_original_lines() -> None:
    text = (
        "# Device\nAurora AR-M1\n"
        + "".join(
            f"# Maintenance {index}\n" + ("routine maintenance\n" * 20) for index in range(100)
        )
        + "# Telemetry fields\nrpm is numeric\n"
    )
    doc = vendor(text)
    selection = parser_context(doc)
    assert (
        selection.mode == "retrieved"
        and sum(len(item.content) for item in selection.excerpts) <= CONTEXT_LIMIT
    )
    field = next(item for item in selection.excerpts if "rpm is numeric" in item.content)
    assert "rpm is numeric" in doc.content.splitlines()[field.line_start - 1 : field.line_end]
    assert field.line_start > 1000
    assert selection.content_hash == hashlib.sha256(text.encode()).hexdigest()
    with pytest.raises(ValueError):
        parser_context(vendor("x" * 7000))
    assert parser_context(vendor("rpm is numeric")).mode == "full_text"


def test_agent_a_rejects_omitted_but_real_source_citation(parser_spec_data: dict[str, Any]) -> None:
    async def scenario() -> None:
        text = (
            "# Device\nAurora AR-M1\n"
            + "".join(
                f"# Notes {index}\n" + ("ordinary unrelated notes\n" * 50) for index in range(70)
            )
            + "# rpm fields\nrpm is numeric\n"
        )
        doc = vendor(text)
        selection = parser_context(doc)
        omitted_line = next(
            number
            for number, line in enumerate(text.splitlines(), 1)
            if line.strip()
            and not any(item.line_start <= number <= item.line_end for item in selection.excerpts)
        )

        class Generator:
            async def generate(self, _doc: VendorDocument, **kwargs: Any) -> GeneratedParserSpec:
                return GeneratedParserSpec(
                    parser_spec=parser_spec_data,
                    evidence=[
                        {
                            "field": "rpm",
                            "quote": text.splitlines()[omitted_line - 1],
                            "line_start": omitted_line,
                            "line_end": omitted_line,
                        }
                    ],
                )

        class Repository:
            async def register_operator(self, **kwargs: Any) -> None:
                raise AssertionError("unseen evidence registered")

            async def review_operator(self, **kwargs: Any) -> None:
                pass

        service = AgentAService(
            generator=Generator(),
            repository=Repository(),
            checkpointer=InMemorySaver(),
            max_repairs=0,
        )
        result = await asyncio.wait_for(service.start(doc), 3)
        assert result.status == "failed" and result.context_mode == "retrieved"
        assert any("omitted" in error for error in result.validation_errors)

    asyncio.run(with_ticker(scenario()))


def test_pdf_text_hash_and_bounds() -> None:
    data = pdf_bytes()
    result = extract_document(data, media_type="application/pdf", use_ocr=False)
    assert "rpm is numeric" in result.content
    assert result.source.pages[0].page == 1 and result.source.pages[0].method == "text"
    assert result.source.file_hash == hashlib.sha256(data).hexdigest()
    assert decode_file(base64.b64encode(data).decode()) == data
    for encoded in ("not-base64", ""):
        with pytest.raises(ValueError):
            decode_file(encoded)
    with pytest.raises(ValueError):
        extract_document(b"bad", media_type="application/pdf")
    with pytest.raises(ValueError):
        extract_document(b"\xff", media_type="text/plain")
    with pytest.raises(ValueError):
        extract_document(b" ", media_type="text/plain")
    assert extract_document(b"hello", media_type="text/plain").content == "hello"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.encrypt("password")
    output = io.BytesIO()
    writer.write(output)
    with pytest.raises(ValueError, match="encrypted"):
        extract_document(output.getvalue(), media_type="application/pdf")


def test_real_native_ocr_for_vector_only_pdf(monkeypatch: pytest.MonkeyPatch) -> None:
    if Path("/usr/bin/pdftoppm").exists():
        monkeypatch.setenv("PATH", "/usr/bin:" + os.environ.get("PATH", ""))
    if not shutil.which("tesseract") or not shutil.which("pdftoppm"):
        pytest.skip("native OCR runtime unavailable")
    result = extract_document(
        pdf_bytes(scan=True), media_type="application/pdf", ocr_language="eng"
    )
    assert result.source.pages[0].method == "ocr"
    assert "TEST" in result.content.upper()


def test_pdf_missing_ocr_runtime_is_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("robolog_sentinel_knowledge.documents.shutil.which", lambda _: None)
    with pytest.raises(DocumentRuntimeUnavailable):
        extract_document(pdf_bytes(scan=True), media_type="application/pdf")


def test_pdf_api_imports_knowledge_and_vendor_provenance(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = create_app(Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'pdf.db'}"))
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                body = {
                    "filename": "manual.pdf",
                    "file_base64": base64.b64encode(pdf_bytes()).decode(),
                    "media_type": "application/pdf",
                    "use_ocr": False,
                    "vendor": "aurora",
                    "hardware_type": "motor",
                    "model": "AR-M1",
                }
                response = await client.post(
                    "/v1/vendor-documents/file",
                    json={**body, "firmware": "1.2.0", "content_type": "application/json"},
                )
                assert response.status_code == 201, response.text
                assert response.json()["source_metadata"]["pages"][0]["method"] == "text"
                response = await client.post(
                    "/v1/knowledge/documents/file",
                    json={
                        **body,
                        "source": "manual.pdf",
                        "source_version": "1",
                        "firmware": {"min_version": "1.2.0"},
                    },
                )
                assert response.status_code == 201, response.text
                data = (await client.get("/v1/knowledge/documents")).json()[0]
                assert (
                    data["review_status"] == "pending"
                    and data["document"]["source_metadata"]["file_hash"]
                )
                bad = await client.post(
                    "/v1/vendor-documents/file",
                    json={
                        **body,
                        "file_base64": "bad",
                        "firmware": "1.2.0",
                        "content_type": "application/json",
                    },
                )
                assert bad.status_code == 422

    asyncio.run(with_ticker(scenario()))


def test_chinese_lexical_retrieval_orders_actual_fault_terms() -> None:
    assert "堵转" in tokens("电机堵转")
    scores = bm25("电机 堵转 机械阻塞", ["相机丢帧检查链路", "电机堵转检查机械阻塞"])
    assert scores[1] > scores[0]


async def queued_job(tmp_path: Path, data: dict[str, Any]) -> tuple[Database, LogRepository, str]:
    db = Database(f"sqlite+aiosqlite:///{tmp_path / 'queue.db'}")
    await db.initialize()
    repo = LogRepository(db.sessions)
    await repo.bootstrap_builtin_operators()
    payload = {
        "rpm": 10,
        "current_a": 13,
        "temperature_c": 65,
        "status": "STALLED",
        "error_code": "E_STALL",
    }
    env = RawLogEnvelope.model_validate(
        {**data, "payload": payload, "raw_hash": payload_sha256(payload)}
    )
    wire = env.model_dump(mode="json")
    await repo.create_ingestion(
        payload=wire,
        idempotency_key="queue-test",
        request_hash=canonical_request_hash(wire),
        raw_log_id=env.raw_log_id,
    )
    await LogWorker(repo, batch_size=1).drain_once()
    async with db.sessions() as session:
        job_id = await session.scalar(select(DiagnosisJob.job_id))
    assert job_id is not None
    return db, repo, job_id


def test_broker_failure_replays_without_advancing_log_state(
    tmp_path: Path, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        db, repo, job_id = await queued_job(tmp_path, raw_envelope_data)

        class Publisher:
            def __init__(self) -> None:
                self.failed = True
                self.calls: list[str] = []

            def publish(self, value: str) -> None:
                self.calls.append(value)
                if self.failed:
                    raise ConnectionError("broker offline")

            def publish_index(self) -> None:
                pass

        publisher = Publisher()
        dispatcher = DiagnosisDispatcher(repo, publisher)
        try:
            assert await dispatcher.drain_once() == 1
            async with db.sessions() as session, session.begin():
                job = await session.get(DiagnosisJob, job_id)
                assert job is not None and job.status == "pending" and job.attempts == 0
                assert job.queue_error == "ConnectionError"
                job.queue_retry_at = utc_now()
            publisher.failed = False
            assert await dispatcher.drain_once() == 1
            assert publisher.calls == [job_id, job_id]
            worker = DiagnosisWorker(repo)
            assert await worker.drain_once(job_id=job_id) == 1
            assert await worker.drain_once(job_id=job_id) == 0
            assert await dispatcher.drain_once() == 0
            retried = await repo.retry_diagnosis(job_id)
            assert retried.job_id != job_id and retried.evidence_version == 2
            assert await worker.drain_once(job_id=job_id) == 0
            assert await worker.drain_once(job_id=retried.job_id) == 1
        finally:
            dispatcher.close()
            await db.dispose()

    asyncio.run(with_ticker(scenario()))


def test_retry_protects_human_feedback(tmp_path: Path, raw_envelope_data: dict[str, Any]) -> None:
    async def scenario() -> None:
        db, repo, job_id = await queued_job(tmp_path, raw_envelope_data)
        try:
            await DiagnosisWorker(repo).drain_once(job_id=job_id)
            async with db.sessions() as session:
                job = await session.get(DiagnosisJob, job_id)
            assert job is not None
            await repo.add_incident_feedback(
                job.incident_id,
                HumanFeedback(
                    verdict="false_positive", actor_id="operator", submitted_at=utc_now()
                ),
            )
            with pytest.raises(ValueError):
                await repo.retry_diagnosis(job_id)
        finally:
            await db.dispose()

    asyncio.run(with_ticker(scenario()))


def test_celery_eager_task_validates_ids_and_config(monkeypatch: pytest.MonkeyPatch) -> None:
    from robolog_sentinel_diagnosis_worker import queue

    calls = []

    class Worker:
        async def drain_once(self, *, job_id: str) -> int:
            calls.append(job_id)
            return 1

    with asyncio.Runner() as runner:
        monkeypatch.setattr(queue, "_runtime", lambda: (runner, Worker(), None))
        import uuid

        job_id = str(uuid.uuid4())
        result = queue.consume_task.apply(args=[job_id], throw=True)
        assert result.get() == 1 and calls == [job_id]
        assert queue.index_once() == 0
        with pytest.raises(ValueError):
            queue.consume("invalid")
    assert queue.app.conf.task_acks_late and queue.app.conf.task_reject_on_worker_lost
    assert not queue.app.conf.task_acks_on_failure_or_timeout


class FixtureEmbedding:
    async def encode(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        return [[1.0, *([0.0] * 511)] for _ in texts]


def test_lexical_unknown_code_reranking_and_scope(
    tmp_path: Path, raw_envelope_data: dict[str, Any]
) -> None:
    async def scenario() -> None:
        from robolog_sentinel_agent_b import EvidencePack
        from robolog_sentinel_knowledge.indexing import KnowledgeIndexer
        from robolog_sentinel_knowledge.reranking import RERANKER_REVISION, BGEReranker

        db, _repo, job_id = await queued_job(tmp_path, raw_envelope_data)
        knowledge = KnowledgeRepository(db.sessions)
        try:
            for source, content, firmware in (
                ("obstruction", "# Mechanism\n电机堵转来自机械阻塞。", "1.2.0"),
                ("checks", "# Checks\n电机低转速需要检查驱动。", "1.2.0"),
                ("wrong", "# Mechanism\n电机堵转来自机械阻塞。", "2.0.0"),
            ):
                doc = await knowledge.import_document(
                    KnowledgeDocument(
                        source=source,
                        source_version="1",
                        content=content,
                        vendor="aurora",
                        hardware_type="motor",
                        model="AR-M1",
                        firmware={"min_version": firmware, "max_version_exclusive": "3.0.0"},
                    )
                )
                await knowledge.review(doc.document_id, approved=True, actor_id="reviewer")
            indexer = KnowledgeIndexer(knowledge, FixtureEmbedding())
            while await indexer.drain_once():
                pass
            async with db.sessions() as session:
                job = await session.get(DiagnosisJob, job_id)
            assert job is not None
            pack = EvidencePack.model_validate(job.evidence)
            pack.canonical_logs[0].attributes["error_code"] = "E_UNDOCUMENTED"
            base = await KnowledgeRetriever(knowledge).augment(pack)
            assert {chunk.source for chunk in base.knowledge_chunks} == {"obstruction", "checks"}

            class Scores:
                def predict(self, pairs: Any, **kwargs: Any) -> list[float]:
                    return [0.1, 0.9]

            reranker = BGEReranker()
            reranker._model = Scores()
            try:
                ranked = await reranker.rerank("堵转", base.knowledge_chunks)
                assert ranked[0].chunk_id == base.knowledge_chunks[1].chunk_id
                assert ranked[0].reranker_revision == RERANKER_REVISION
                augmented = await KnowledgeRetriever(knowledge, reranker=reranker).augment(pack)
                assert len(augmented.knowledge_chunks) == 2

                class Broken:
                    async def rerank(self, query: str, chunks: Any) -> Any:
                        raise TimeoutError()

                fallback = await KnowledgeRetriever(knowledge, reranker=Broken()).augment(pack)
                assert len(fallback.knowledge_chunks) == 2 and "reranker unavailable" in (
                    fallback.retrieval_reason or ""
                )
            finally:
                reranker.close()
        finally:
            await db.dispose()

    asyncio.run(with_ticker(scenario()))


def test_file_cli_import_and_hnsw_dialect_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse

    from robolog_sentinel_knowledge import cli

    monkeypatch.setenv("ROBOLOG_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'file-cli.db'}")
    pdf = tmp_path / "manual.pdf"
    pdf.write_bytes(pdf_bytes())
    metadata = tmp_path / "metadata.json"
    metadata.write_text(
        json.dumps(
            {
                "source": "manual.pdf",
                "source_version": "1",
                "vendor": "aurora",
                "hardware_type": "motor",
                "model": "AR-M1",
                "firmware": {"min_version": "1.2.0"},
            }
        )
    )

    async def scenario() -> None:
        await cli.run(
            argparse.Namespace(
                command="import-file",
                file=str(pdf),
                metadata=str(metadata),
                media_type="application/pdf",
                no_ocr=True,
                ocr_language="eng",
            )
        )
        with pytest.raises(ValueError, match="PostgreSQL"):
            await cli.run(argparse.Namespace(command="hnsw"))

    asyncio.run(with_ticker(scenario()))


def test_large_generator_sends_only_retrieved_excerpts(parser_spec_data: dict[str, Any]) -> None:
    from robolog_sentinel_agent_a.generator import OpenAICompatibleParserSpecGenerator
    from robolog_sentinel_model_gateway import ModelGateway

    text = (
        "# Device\nAurora AR-M1\n"
        + "".join(f"# Note {index}\n" + ("routine notes\n" * 100) for index in range(60))
        + "# Fields\nrpm is numeric\n"
    )
    doc = vendor(text)
    selection = parser_context(doc)
    line = next(
        index for index, value in enumerate(text.splitlines(), 1) if value == "rpm is numeric"
    )
    requests = []

    class Response:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict[str, Any]:
            result = {
                "parser_spec": parser_spec_data,
                "evidence": [
                    {
                        "field": "rpm",
                        "quote": "rpm is numeric",
                        "line_start": line,
                        "line_end": line,
                    }
                ],
            }
            return {"choices": [{"message": {"content": json.dumps(result)}}]}

    class Client:
        async def post(self, url: str, **kwargs: Any) -> Response:
            requests.append(kwargs)
            return Response()

    async def scenario() -> None:
        gateway = ModelGateway(
            base_url="https://fixture.invalid/v1",
            api_key="fixture",
            model="fixture",
            client=Client(),
        )
        generator = OpenAICompatibleParserSpecGenerator(
            base_url=gateway.base_url, api_key=gateway.api_key, model=gateway.model, gateway=gateway
        )
        result = await generator.generate(doc)
        assert result.evidence[0].line_start == line

    asyncio.run(with_ticker(scenario()))
    payload = json.loads(requests[0]["json"]["messages"][1]["content"])
    assert payload["vendor_document"] is None
    assert payload["document_context"]["mode"] == "retrieved"
    assert payload["document_context"]["content_hash"] == selection.content_hash
    assert len(json.dumps(payload["document_context"])) < CONTEXT_LIMIT + 3000


def test_memory_broker_publishes_only_ids_and_index_signal() -> None:
    import uuid

    from robolog_sentinel_diagnosis_worker import queue

    job_id = str(uuid.uuid4())
    queue.CeleryPublisher().publish(job_id)
    queue.CeleryPublisher().publish_index()
    with queue.app.connection_for_write() as connection:
        channel = queue.app.conf.task_queues[0].bind(connection)
        first = channel.get(no_ack=False)
        second = channel.get(no_ack=False)
        assert first is not None and second is not None
        assert first.payload[0] == [job_id] and first.headers["task"] == "robolog.diagnosis.consume"
        assert second.payload[0] == [] and second.headers["task"] == "robolog.knowledge.index_once"
        first.ack()
        second.ack()


def test_pdf_page_and_decoded_file_limits() -> None:
    from robolog_sentinel_knowledge.documents import MAX_FILE_BYTES

    writer = PdfWriter()
    for _ in range(101):
        writer.add_blank_page(width=100, height=100)
    output = io.BytesIO()
    writer.write(output)
    with pytest.raises(ValueError, match="100-page"):
        extract_document(output.getvalue(), media_type="application/pdf", use_ocr=False)
    with pytest.raises(ValueError, match="10 MiB"):
        decode_file(base64.b64encode(b"x" * (MAX_FILE_BYTES + 1)).decode())


def test_invalid_retrieval_settings_fail_fast() -> None:
    for kwargs in (
        {"vector_search": "wrong"},
        {"queue_backend": "wrong"},
        {"queue_backend": "celery"},
        {"celery_broker_url": "http://invalid"},
    ):
        with pytest.raises(ValueError):
            Settings(**kwargs)
