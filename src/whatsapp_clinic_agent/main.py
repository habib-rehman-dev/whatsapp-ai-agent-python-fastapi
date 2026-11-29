import asyncio
import hashlib
import hmac
import logging
from contextlib import asynccontextmanager, suppress

import httpx
from agents import Agent, OpenAIResponsesModel
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from openai import AsyncOpenAI
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from .clinic import Clinic, load_clinic
from .clinic_agent import ClinicContext, create_assistant, reply_to_event
from .storage import Storage, database_path
from .whatsapp import Settings, Webhook, WhatsApp

logger = logging.getLogger(__name__)


async def process_messages(
    storage: Storage, clinic: Clinic, assistant: Agent[ClinicContext],
    whatsapp: WhatsApp, wake: asyncio.Event,
):
    while True:
        wake.clear()
        try:
            event = storage.next_event()
        except OperationalError:
            logger.warning("Could not read the SQLite message queue. Will retry.")
            await asyncio.sleep(1)
            continue
        if event is None:
            with suppress(TimeoutError):
                await asyncio.wait_for(wake.wait(), timeout=1)
            continue

        try:
            reply = event.reply
            if reply is None:
                reply = await asyncio.wait_for(
                    reply_to_event(assistant, clinic, storage, event), timeout=60
                )
                storage.save_reply(event.id, reply)
            await whatsapp.send_text(event.wa_id, reply)
            storage.complete(event.id)
            logger.info("Sent reply for inbound event %s.", event.id)
        except Exception as exc:
            status_code = getattr(exc, "status_code", None)
            if isinstance(exc, httpx.HTTPStatusError):
                status_code = exc.response.status_code
            logger.warning(
                "Event %s attempt %s failed (%s, HTTP %s). Will retry.",
                event.id, event.attempts + 1, type(exc).__name__, status_code or "-",
            )
            try:
                storage.retry_later(event.id)
            except OperationalError:
                logger.warning("Could not update the SQLite retry schedule. Will retry.")
                await asyncio.sleep(1)


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage = Storage(database_path())
    try:
        settings = Settings.from_env()
        clinic = load_clinic()
        app.state.settings = settings
        app.state.storage = storage
        app.state.wake = asyncio.Event()
        async with (
            httpx.AsyncClient(timeout=10) as graph_client,
            AsyncOpenAI(
                api_key=settings.groq_api_key,
                base_url="https://api.groq.com/openai/v1",
                timeout=20,
                max_retries=0,
            ) as groq_client,
        ):
            whatsapp = WhatsApp(graph_client, settings)
            assistant = create_assistant(OpenAIResponsesModel(settings.model, groq_client))
            worker = asyncio.create_task(
                process_messages(storage, clinic, assistant, whatsapp, app.state.wake)
            )
            try:
                yield
            finally:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker
    finally:
        storage.engine.dispose()


app = FastAPI(title="Smile Dental Clinic WhatsApp assistant", lifespan=lifespan)


@app.middleware("http")
async def verify_post_signature(request: Request, call_next):
    if request.method == "POST":
        secret = request.app.state.settings.app_secret
        signature = request.headers.get("X-Hub-Signature-256", "")
        if len(signature) != 71 or not signature.startswith("sha256=") or not signature.isascii():
            return JSONResponse({"detail": "Invalid webhook signature"}, status_code=403)
        digest = hmac.new(secret.encode(), await request.body(), hashlib.sha256)
        if not hmac.compare_digest(signature, f"sha256={digest.hexdigest()}"):
            return JSONResponse({"detail": "Invalid webhook signature"}, status_code=403)
    return await call_next(request)


@app.get("/webhook", response_class=PlainTextResponse)
async def verify_webhook(request: Request):
    token = request.app.state.settings.verify_token
    challenge = request.query_params.get("hub.challenge")
    supplied = request.query_params.get("hub.verify_token", "")
    if (
        challenge is not None
        and request.query_params.get("hub.mode") == "subscribe"
        and hmac.compare_digest(token.encode(), supplied.encode())
    ):
        return challenge
    raise HTTPException(status_code=403, detail="Webhook verification failed")


@app.post("/webhook")
async def receive_webhook(request: Request):
    try:
        payload = Webhook.model_validate_json(await request.body())
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail="Invalid webhook payload") from exc
    events = payload.incoming_texts(request.app.state.settings.phone_number_id)
    request.app.state.storage.enqueue(events)
    if events:
        request.app.state.wake.set()
        logger.info("Queued %d matching incoming text message(s).", len(events))
    else:
        logger.info("Webhook accepted with no matching incoming text messages.")
    return {"status": "ok"}
