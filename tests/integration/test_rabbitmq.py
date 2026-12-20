"""Real broker delivery/DLQ smoke; every run owns its queues and exchanges."""

from __future__ import annotations

import os
import time
import uuid

import pytest
from celery import Celery
from kombu import Exchange, Queue

BROKER_URL = os.getenv("ROBOLOG_RABBIT_TEST_URL")
pytestmark = pytest.mark.skipif(not BROKER_URL, reason="ROBOLOG_RABBIT_TEST_URL not configured")


def test_persistent_delivery_rejects_to_dead_letter_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    from robolog_sentinel_diagnosis_worker import queue

    prefix = "robolog.test." + uuid.uuid4().hex
    exchange = Exchange(prefix, type="direct", durable=True)
    dead_exchange = Exchange(prefix + ".dead", type="direct", durable=True)
    main = Queue(
        prefix,
        exchange=exchange,
        routing_key="diagnosis",
        durable=True,
        queue_arguments={
            "x-dead-letter-exchange": dead_exchange.name,
            "x-dead-letter-routing-key": "dead",
        },
    )
    dead = Queue(prefix + ".dead", exchange=dead_exchange, routing_key="dead", durable=True)
    app = Celery(prefix, broker=BROKER_URL)
    app.conf.update(
        task_serializer="json",
        accept_content=["json"],
        task_queues=(main, dead),
        task_default_queue=main.name,
        task_default_exchange=exchange.name,
        task_default_routing_key="diagnosis",
        task_default_delivery_mode="persistent",
        broker_transport_options={"confirm_publish": True},
        task_publish_retry=False,
    )

    def identity(job_id: str) -> str:
        return job_id

    task = app.task(name="robolog.diagnosis.consume")(identity)
    monkeypatch.setattr(queue, "app", app)
    monkeypatch.setattr(queue, "consume_task", task)
    job_id = str(uuid.uuid4())
    with app.connection_for_write() as connection:
        try:
            queue.CeleryPublisher().publish(job_id)
            source = main.bind(connection)
            source.declare()
            message = source.get(no_ack=False)
            assert message is not None and message.payload[0] == [job_id]
            assert message.properties["delivery_mode"] == 2
            message.reject(requeue=False)
            target = dead.bind(connection)
            received = None
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and received is None:
                received = target.get(no_ack=False)
                if received is None:
                    time.sleep(0.05)
            assert received is not None and received.payload[0] == [job_id]
            received.ack()
        finally:
            main.bind(connection).delete(if_unused=False, if_empty=False)
            dead.bind(connection).delete(if_unused=False, if_empty=False)
            exchange.bind(connection).delete(if_unused=False)
            dead_exchange.bind(connection).delete(if_unused=False)
    app.close()
