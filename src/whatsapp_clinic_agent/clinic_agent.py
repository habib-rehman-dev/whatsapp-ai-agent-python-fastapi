from dataclasses import dataclass
from datetime import date as CalendarDate
from datetime import datetime

from agents import (
    Agent,
    Model,
    ModelSettings,
    RunConfig,
    RunContextWrapper,
    Runner,
    function_tool,
)

from .clinic import Clinic
from .storage import InboundEvent, Storage


@dataclass
class ClinicContext:
    clinic: Clinic
    storage: Storage
    event_id: int


def parse_date(value: str) -> CalendarDate | None:
    try:
        day = CalendarDate.fromisoformat(value)
    except ValueError:
        return None
    return day if day.isoformat() == value else None


@function_tool(failure_error_function=None)
def get_clinic_info(ctx: RunContextWrapper[ClinicContext], topic: str) -> dict:
    """Read clinic details. Topics are overview, hours, address, services, prices, faqs and booking."""
    return ctx.context.clinic.info(topic)


@function_tool(failure_error_function=None)
def check_slots(ctx: RunContextWrapper[ClinicContext], date: str) -> dict:
    """List currently available appointment times on a clinic-local date (YYYY-MM-DD)."""
    clinic, storage = ctx.context.clinic, ctx.context.storage
    day = parse_date(date)
    if day is None:
        return {"status": "invalid_date", "format": "YYYY-MM-DD"}
    now = datetime.now(clinic.tz)
    reserved = storage.booked_times(day)
    times = [slot for slot in clinic.candidate_slots(day, now) if slot not in reserved]
    return {"date": date, "times": times, "timezone": clinic.timezone}


@function_tool(failure_error_function=None)
def book_appointment(
    ctx: RunContextWrapper[ClinicContext], name: str, date: str, time: str, reason: str,
) -> dict:
    """Book a requested appointment for this WhatsApp user. Use YYYY-MM-DD and 24-hour HH:MM."""
    clinic, storage = ctx.context.clinic, ctx.context.storage
    name, reason = " ".join(name.split()), " ".join(reason.split())
    if not (1 <= len(name) <= 100 and 1 <= len(reason) <= 200):
        return {"status": "invalid_details", "name_max_length": 100, "reason_max_length": 200}
    day = parse_date(date)
    if day is None:
        return {"status": "invalid_date", "format": "YYYY-MM-DD"}
    if time not in clinic.candidate_slots(day, datetime.now(clinic.tz)):
        return {"status": "unavailable"}
    return storage.book(ctx.context.event_id, name, day, time, reason)


@function_tool(failure_error_function=None)
def cancel_appointment(ctx: RunContextWrapper[ClinicContext], booking_id: str) -> dict:
    """Cancel an appointment identified by its booking ID and owned by this WhatsApp user."""
    return ctx.context.storage.cancel(ctx.context.event_id, booking_id.strip().upper())


def instructions(ctx: RunContextWrapper[ClinicContext], agent: Agent[ClinicContext]) -> str:
    clinic = ctx.context.clinic
    today = datetime.now(clinic.tz).date()
    return f"""
You are the WhatsApp receptionist for {clinic.name}, a fictional clinic in {clinic.city}.
Today at the clinic is {today:%A, %Y-%m-%d}. Interpret relative dates in {clinic.timezone}.
Reply in the user's language when possible. Keep replies brief and use plain text.

Use get_clinic_info for all clinic facts, hours, prices, address, service and FAQ answers.
Quote listed price ranges with their units and say that the final fee follows examination.
Say when a detail is unavailable. Keep the conversation to clinic information and scheduling.
For symptoms or treatment questions, offer to arrange an examination. Avoid diagnoses and
treatment advice. Ask for a brief visit reason only and avoid requesting sensitive records.

Use check_slots before offering or booking a time. Ask for any missing name, date, time
or reason. Book only when the user explicitly asks to book or accepts a specific offered
slot and all four details are known. If unavailable, offer alternatives from check_slots.

Cancel only on a clear cancellation request. If the user says something ambiguous such as
'I changed my mind', ask whether they want to cancel. For a clear follow-up like 'Yes, cancel
it', use the booking ID from this conversation when there is one unambiguous booking.
If the intended booking is unclear or its ID is missing, ask for the ID from the confirmation.
If a tool fails or returns not_found, explain and ask for the appropriate details.
Report a booking or cancellation only when the corresponding tool succeeds.
"""


def create_assistant(model: Model) -> Agent[ClinicContext]:
    return Agent(
        name="Smile Dental receptionist",
        instructions=instructions,
        model=model,
        model_settings=ModelSettings(store=False, parallel_tool_calls=False),
        tools=[get_clinic_info, check_slots, book_appointment, cancel_appointment],
    )


async def reply_to_event(
    assistant: Agent[ClinicContext], clinic: Clinic, storage: Storage, event: InboundEvent,
) -> str:
    if event.action_reply:
        return event.action_reply
    history = storage.history(event.wa_id)
    result = await Runner.run(
        assistant,
        [*history, {"role": "user", "content": event.body}],
        context=ClinicContext(clinic, storage, event.id),
        run_config=RunConfig(tracing_disabled=True),
        max_turns=8,
    )
    reply = storage.action_reply(event.id) or result.final_output
    if not isinstance(reply, str) or not reply.strip():
        raise RuntimeError("Agent returned no reply")
    return reply.strip()[:4096]
