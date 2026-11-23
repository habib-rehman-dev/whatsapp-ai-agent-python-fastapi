from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator

ROOT = Path(__file__).resolve().parents[2]
Weekday = Literal[
    "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday",
]


class OpeningHours(BaseModel):
    opens: time
    closes: time


class Service(BaseModel):
    name: str
    unit: str
    min_inr: int
    max_inr: int


class FAQ(BaseModel):
    question: str
    answer: str


class BookingPolicy(BaseModel):
    slot_minutes: int = Field(gt=0)
    days_ahead: int = Field(gt=0)


class Clinic(BaseModel):
    name: str
    city: str
    address: str
    timezone: str
    hours: dict[Weekday, list[OpeningHours]]
    booking: BookingPolicy
    price_note: str
    services: list[Service]
    faqs: list[FAQ]

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown timezone: {value}") from exc
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def info(self, topic: str) -> dict:
        data = self.model_dump(mode="json")
        match topic.strip().lower():
            case "overview":
                return {key: data[key] for key in ("name", "city", "address", "timezone")}
            case "hours":
                return {"hours": data["hours"], "timezone": self.timezone}
            case "address":
                return {"address": self.address}
            case "services" | "prices":
                return {"services": data["services"], "price_note": self.price_note}
            case "faqs":
                return {"faqs": data["faqs"]}
            case "booking":
                return data["booking"]
            case _:
                return {"available_topics": [
                    "overview", "hours", "address", "services", "prices", "faqs", "booking",
                ]}

    def candidate_slots(self, day: date, now: datetime) -> list[str]:
        weekdays = (
            "monday", "tuesday", "wednesday", "thursday", "friday",
            "saturday", "sunday",
        )
        if not now.date() <= day <= now.date() + timedelta(days=self.booking.days_ahead):
            return []
        duration = timedelta(minutes=self.booking.slot_minutes)
        slots = []
        for window in self.hours.get(weekdays[day.weekday()], []):
            start = datetime.combine(day, window.opens, self.tz)
            end = datetime.combine(day, window.closes, self.tz)
            while start + duration <= end:
                if start > now:
                    slots.append(start.strftime("%H:%M"))
                start += duration
        return slots


def load_clinic() -> Clinic:
    return Clinic.model_validate_json((ROOT / "clinic.json").read_text(encoding="utf-8"))
