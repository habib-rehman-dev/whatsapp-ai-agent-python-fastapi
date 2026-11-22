# Smile Dental Clinic WhatsApp webhook

This starter verifies the Meta subscription challenge and authenticates signed webhook deliveries.

```sh
uv sync
export WHATSAPP_VERIFY_TOKEN='choose-your-own-token'
export WHATSAPP_APP_SECRET='your-meta-app-secret'
uv run uvicorn main:app
```

Point the Meta callback at your public HTTPS URL followed by `/webhook`.
