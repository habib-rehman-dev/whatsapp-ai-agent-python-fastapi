import asyncio
import hashlib
import hmac
import json
import re
import time
from collections import deque
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from agents import Model, ModelResponse, Usage
from alembic import command
from alembic.config import Config
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText
from sqlalchemy import select

from whatsapp_clinic_agent import main
from whatsapp_clinic_agent.clinic import ROOT, load_clinic
from whatsapp_clinic_agent.storage import Appointment, Message, Storage


SECRET = "test-app-secret"
PHONE_ID = "12345"
WA_ID = "919876543210"


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "clinic.sqlite3"
    monkeypatch.setenv("CLINIC_DB_PATH", str(path))
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    return path


@pytest.fixture
def anyio_backend():
    return "asyncio"


def event_payload(message_id, text, wa_id=WA_ID, phone_id=PHONE_ID):
    return {
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"field": "messages", "value": {
            "metadata": {"phone_number_id": phone_id},
            "messages": [{"id": message_id, "from": wa_id, "type": "text", "text": {"body": text}}],
        }}]}],
    }


async def signed_post(client, payload):
    body = json.dumps(payload).encode()
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return await client.post(
        "/webhook", content=body, headers={"X-Hub-Signature-256": f"sha256={digest}"}
    )


class ScriptedModel(Model):
    def __init__(self):
        self.steps = deque()
        self.inputs = []

    async def get_response(self, system_instructions, input, **kwargs):
        self.inputs.append(list(input))
        sequence = len(self.inputs)
        step = self.steps.popleft()
        if callable(step):
            step = step(input)
        if isinstance(step, tuple):
            name, arguments = step
            output = ResponseFunctionToolCall(
                type="function_call", name=name, arguments=json.dumps(arguments),
                call_id=f"call-{sequence}", id=f"fc-{sequence}", status="completed",
            )
        else:
            output = ResponseOutputMessage(
                id=f"msg-{sequence}", type="message", role="assistant", status="completed",
                content=[ResponseOutputText(type="output_text", text=step, annotations=[])],
            )
        return ModelResponse(output=[output], usage=Usage(), response_id=None)

    async def stream_response(self, *args, **kwargs):
        raise AssertionError("The webhook uses nonstreaming agent runs")


@pytest.fixture
async def integration(database, monkeypatch):
    for key, value in {
        "WHATSAPP_APP_SECRET": SECRET,
        "WHATSAPP_VERIFY_TOKEN": "test-verify",
        "WHATSAPP_ACCESS_TOKEN": "test-access",
        "WHATSAPP_PHONE_NUMBER_ID": PHONE_ID,
        "OPENAI_API_KEY": "test-openai",
    }.items():
        monkeypatch.setenv(key, value)
    model = ScriptedModel()
    requests = []
    fail_book_once = False

    def graph(request):
        nonlocal fail_book_once
        payload = json.loads(request.content)
        requests.append((request, payload))
        if payload["text"]["body"].startswith("Booked") and not fail_book_once:
            fail_book_once = True
            return httpx.Response(503)
        return httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})

    def graph_client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(graph), **kwargs)

    monkeypatch.setattr(main, "OpenAIResponsesModel", lambda *args: model)
    monkeypatch.setattr(main, "httpx", SimpleNamespace(
        AsyncClient=graph_client, HTTPStatusError=httpx.HTTPStatusError,
    ))
    async with (
        main.app.router.lifespan_context(main.app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client,
    ):
        yield client, main.app.state.storage, model, requests


async def wait_history(storage, count):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        history = storage.history(WA_ID)
        if len(history) == count:
            return history
        await asyncio.sleep(0.02)
    pytest.fail(f"Expected {count} saved messages, found {len(storage.history(WA_ID))}")


@pytest.mark.anyio
async def test_webhook_verifies_challenge_and_authenticates_every_post(integration):
    client, storage, _, requests = integration
    params = {"hub.mode": "subscribe", "hub.verify_token": "test-verify", "hub.challenge": "001"}
    assert (await client.get("/webhook", params=params)).text == "001"
    assert (await client.get("/webhook", params={**params, "hub.verify_token": "wrong"})).status_code == 403
    assert (await client.post("/webhook", content=b"not JSON")).status_code == 403
    assert (await client.post("/other")).status_code == 403

    invalid = b'{"modified": true}'
    digest = hmac.new(SECRET.encode(), b'{"modified": false}', hashlib.sha256).hexdigest()
    assert (await client.post("/webhook", content=invalid, headers={
        "X-Hub-Signature-256": f"sha256={digest}",
    })).status_code == 403
    assert (await signed_post(client, {})).status_code == 400
    wrong_phone = event_payload("wrong-phone", "Hello", phone_id="other")
    assert (await signed_post(client, wrong_phone)).status_code == 200
    statuses = event_payload("ignored", "Hello")
    statuses["entry"][0]["changes"][0]["value"].pop("messages")
    statuses["entry"][0]["changes"][0]["value"]["statuses"] = [{"status": "delivered"}]
    assert (await signed_post(client, statuses)).status_code == 200
    assert storage.next_event() is None
    assert requests == []


@pytest.mark.anyio
async def test_signed_hours_price_booking_and_cancellation(integration):
    client, storage, model, requests = integration
    clinic = load_clinic()
    now = datetime.now(clinic.tz)
    day = next(
        now.date() + timedelta(days=offset)
        for offset in range(1, 8)
        if clinic.candidate_slots(now.date() + timedelta(days=offset), now)
    )
    day_text = day.isoformat()

    def cancel_from_history(history):
        booked = next(item["content"] for item in history if item.get("role") == "assistant"
                      and item["content"].startswith("Booked"))
        return "cancel_appointment", {"booking_id": re.search(r"SD-[A-F0-9]+", booked)[0]}

    model.steps.extend([
        ("get_clinic_info", {"topic": "hours"}),
        "Monday–Friday 10am–2pm and 3pm–7pm. Saturday 10am–3pm. Sunday closed.",
        ("get_clinic_info", {"topic": "prices"}),
        "Scaling is ₹1,200–₹2,500 per session. The final fee follows examination.",
        ("check_slots", {"date": day_text}),
        ("book_appointment", {"name": "Asha Patil", "date": day_text, "time": "10:00",
                              "reason": "teeth cleaning"}),
        "Booked.",
        "Would you like me to cancel the booking?",
        cancel_from_history,
        "Cancelled.",
    ])

    messages = [
        "What are your opening hours?",
        "How much is teeth cleaning?",
        f"Book Asha Patil for teeth cleaning on {day_text} at 10am.",
        "I changed my mind.",
        "Yes, cancel it.",
    ]
    histories = []
    for index, message in enumerate(messages, start=1):
        payload = event_payload(f"wamid.{index}", message)
        assert (await signed_post(client, payload)).status_code == 200
        if index == 3:
            assert (await signed_post(client, payload)).status_code == 200
        histories.append(await wait_history(storage, index * 2))
        if index in (3, 4):
            assert storage.booked_times(day) == {"10:00"}

    assert "Sunday closed" in histories[0][-1]["content"]
    assert "₹1,200–₹2,500" in histories[1][-1]["content"]
    assert "Would you like me to cancel" in histories[3][-1]["content"]
    booking_id = re.search(r"SD-[A-F0-9]+", histories[2][-1]["content"])[0]
    assert histories[-1][-1]["content"].startswith(f"Cancelled booking {booking_id}")
    assert storage.booked_times(day) == set()
    with storage.sessions() as session:
        appointment, = session.scalars(select(Appointment)).all()
        assert appointment.status == "cancelled"
        assert appointment.wa_id == WA_ID

    tool_outputs = [str(item["output"]) for call in model.inputs for item in call
                    if item.get("type") == "function_call_output"]
    assert any("monday" in output for output in tool_outputs)
    assert any("1200" in output and "2500" in output for output in tool_outputs)
    assert any("10:00" in output for output in tool_outputs)
    assert len(requests) == 6
    assert requests[2][1] == requests[3][1]
    for request, payload in requests:
        assert request.url.path.endswith(f"/{PHONE_ID}/messages")
        assert request.headers["Authorization"] == "Bearer test-access"
        assert payload["to"] == WA_ID
    assert not model.steps


def test_history_keeps_exactly_twenty_per_sender(database):
    storage = Storage(database)
    for sender, turns in [(WA_ID, 12), ("another-user", 1)]:
        for index in range(turns):
            storage.enqueue([{"wa_message_id": f"{sender}-{index}", "wa_id": sender, "body": str(index)}])
            event = storage.next_event()
            storage.save_reply(event.id, f"reply {index}")
            storage.complete(event.id)
    stored_history = Storage(database).history(WA_ID)
    assert stored_history[0] == {"role": "user", "content": "2"}
    assert stored_history[-1] == {"role": "assistant", "content": "reply 11"}
    assert len(stored_history) == 20
    with storage.sessions() as session:
        assert len(session.scalars(select(Message)).all()) == 22


def test_slot_conflict_and_booking_ownership(database):
    storage = Storage(database)
    day = datetime.now(load_clinic().tz).date() + timedelta(days=1)
    storage.enqueue([{"wa_message_id": "a", "wa_id": WA_ID, "body": "Book"}])
    first = storage.next_event()
    booked = storage.book(first.id, "Asha", day, "10:00", "check-up")
    assert booked["status"] == "booked"
    assert storage.book(first.id, "Asha", day, "10:00", "check-up")["status"] == "already_processed"
    storage.save_reply(first.id, "Booked")
    storage.complete(first.id)

    storage.enqueue([{"wa_message_id": "b", "wa_id": "other", "body": "Book"}])
    second = storage.next_event()
    assert storage.book(second.id, "Ravi", day, "10:00", "check-up") == {"status": "unavailable"}
    assert storage.cancel(second.id, booked["booking_id"]) == {"status": "not_found"}
    assert storage.booked_times(day) == {"10:00"}


@pytest.mark.anyio
async def test_startup_requires_migrated_database(monkeypatch, tmp_path):
    path = tmp_path / "missing.sqlite3"
    monkeypatch.setenv("CLINIC_DB_PATH", str(path))
    with pytest.raises(RuntimeError, match="database file is missing.*alembic upgrade head"):
        async with main.app.router.lifespan_context(main.app):
            pass
    assert not path.exists()
    path.touch()
    with pytest.raises(RuntimeError, match="schema is out of date.*alembic upgrade head"):
        async with main.app.router.lifespan_context(main.app):
            pass
