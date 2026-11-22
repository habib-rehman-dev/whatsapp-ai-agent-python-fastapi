import hashlib
import hmac
import os

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse


app = FastAPI(title="Smile Dental Clinic webhook")


@app.middleware("http")
async def verify_post_signature(request: Request, call_next):
    if request.method == "POST":
        secret = os.environ.get("WHATSAPP_APP_SECRET")
        signature = request.headers.get("X-Hub-Signature-256", "")
        if not secret or not signature.isascii():
            return JSONResponse({"detail": "Invalid webhook signature"}, status_code=403)
        digest = hmac.new(secret.encode(), await request.body(), hashlib.sha256)
        if not hmac.compare_digest(signature, f"sha256={digest.hexdigest()}"):
            return JSONResponse({"detail": "Invalid webhook signature"}, status_code=403)
    return await call_next(request)


@app.get("/webhook", response_class=PlainTextResponse)
async def verify_webhook(request: Request):
    token = os.environ.get("WHATSAPP_VERIFY_TOKEN")
    challenge = request.query_params.get("hub.challenge")
    supplied = request.query_params.get("hub.verify_token", "")
    if (
        token
        and challenge is not None
        and request.query_params.get("hub.mode") == "subscribe"
        and hmac.compare_digest(token.encode(), supplied.encode())
    ):
        return challenge
    raise HTTPException(status_code=403, detail="Webhook verification failed")


@app.post("/webhook")
async def receive_webhook():
    return {"status": "ok"}
