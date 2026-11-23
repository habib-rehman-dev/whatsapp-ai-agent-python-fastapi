import os
from dataclasses import dataclass, field

import httpx
from pydantic import BaseModel, Field


@dataclass(frozen=True)
class Settings:
    app_secret: str = field(repr=False)
    verify_token: str = field(repr=False)
    access_token: str = field(repr=False)
    phone_number_id: str
    openai_api_key: str = field(repr=False)
    graph_version: str
    model: str

    @classmethod
    def from_env(cls):
        def required(name: str) -> str:
            value = os.environ.get(name, "").strip()
            if not value:
                raise RuntimeError(f"Set {name} in .env before starting the application.")
            return value

        return cls(
            app_secret=required("WHATSAPP_APP_SECRET"),
            verify_token=required("WHATSAPP_VERIFY_TOKEN"),
            access_token=required("WHATSAPP_ACCESS_TOKEN"),
            phone_number_id=required("WHATSAPP_PHONE_NUMBER_ID"),
            openai_api_key=required("OPENAI_API_KEY"),
            graph_version=os.environ.get("WHATSAPP_GRAPH_API_VERSION") or "v26.0",
            model=os.environ.get("OPENAI_MODEL") or "gpt-5-mini",
        )


class TextMessage(BaseModel):
    body: str


class IncomingMessage(BaseModel):
    id: str
    sender: str | None = Field(default=None, alias="from")
    type: str
    text: TextMessage | None = None


class Metadata(BaseModel):
    phone_number_id: str


class ChangeValue(BaseModel):
    metadata: Metadata | None = None
    messages: list[IncomingMessage] = Field(default_factory=list)


class Change(BaseModel):
    field: str
    value: ChangeValue


class Entry(BaseModel):
    changes: list[Change]


class Webhook(BaseModel):
    object: str
    entry: list[Entry]

    def incoming_texts(self, phone_number_id: str) -> list[dict]:
        if self.object != "whatsapp_business_account":
            return []
        events = []
        for entry in self.entry:
            for change in entry.changes:
                metadata = change.value.metadata
                if change.field != "messages" or not metadata:
                    continue
                if metadata.phone_number_id != phone_number_id:
                    continue
                for message in change.value.messages:
                    if (
                        message.type == "text" and message.sender
                        and message.text and message.text.body.strip()
                    ):
                        events.append({
                            "wa_message_id": message.id,
                            "wa_id": message.sender,
                            "body": message.text.body.strip(),
                        })
        return events


class WhatsApp:
    def __init__(self, client: httpx.AsyncClient, settings: Settings):
        self.client = client
        self.url = (
            f"https://graph.facebook.com/{settings.graph_version}/"
            f"{settings.phone_number_id}/messages"
        )
        self.headers = {"Authorization": f"Bearer {settings.access_token}"}

    async def send_text(self, wa_id: str, text: str) -> None:
        response = await self.client.post(
            self.url,
            headers=self.headers,
            json={
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": wa_id,
                "type": "text",
                "text": {"body": text},
            },
        )
        response.raise_for_status()
