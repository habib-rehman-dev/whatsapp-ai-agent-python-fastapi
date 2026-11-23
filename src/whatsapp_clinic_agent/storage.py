import os
import time
from datetime import date as CalendarDate
from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import (
    URL,
    Date,
    Float,
    Index,
    Text,
    create_engine,
    delete,
    inspect,
    select,
    text,
)
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import DeclarativeBase, Mapped, aliased, mapped_column, sessionmaker

from .clinic import ROOT

HISTORY_LIMIT = 20


class Base(DeclarativeBase):
    pass


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (Index("ix_messages_wa_id_id", "wa_id", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    wa_id: Mapped[str]
    role: Mapped[str]
    content: Mapped[str] = mapped_column(Text)


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        Index(
            "uq_appointments_active_slot", "date", "time",
            unique=True, sqlite_where=text("status = 'booked'"),
        ),
    )

    booking_id: Mapped[str] = mapped_column(primary_key=True)
    wa_id: Mapped[str]
    name: Mapped[str]
    date: Mapped[CalendarDate] = mapped_column(Date)
    time: Mapped[str]
    reason: Mapped[str]
    status: Mapped[str]


class InboundEvent(Base):
    __tablename__ = "inbound_events"
    __table_args__ = (Index("ix_inbound_events_wa_id_id", "wa_id", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    wa_message_id: Mapped[str] = mapped_column(unique=True)
    wa_id: Mapped[str]
    body: Mapped[str | None] = mapped_column(Text)
    reply: Mapped[str | None] = mapped_column(Text)
    action_reply: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[float] = mapped_column(Float, default=0)


def database_path() -> Path:
    return Path(os.environ.get("CLINIC_DB_PATH") or ROOT / "clinic.sqlite3").expanduser().resolve()


def sqlite_engine(path: Path):
    return create_engine(URL.create("sqlite", database=str(path)))


class Storage:
    def __init__(self, path: Path):
        migration_command = "uv run --env-file .env alembic upgrade head"
        if not path.is_file():
            raise RuntimeError(f"SQLite database file is missing at {path}. Run {migration_command}.")
        self.engine = sqlite_engine(path)
        try:
            config = Config(str(ROOT / "alembic.ini"))
            head = ScriptDirectory.from_config(config).get_current_head()
            with self.engine.connect() as connection:
                current = MigrationContext.configure(connection).get_current_revision()
                tables = set(inspect(connection).get_table_names())
            if current != head or not Base.metadata.tables.keys() <= tables:
                raise RuntimeError(f"SQLite schema is out of date at {path}. Run {migration_command}.")
        except DBAPIError as exc:
            self.engine.dispose()
            raise RuntimeError(f"Could not open SQLite database at {path}: {exc.orig}") from exc
        except RuntimeError:
            self.engine.dispose()
            raise
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)

    def enqueue(self, messages: list[dict]) -> None:
        if messages:
            with self.sessions.begin() as session:
                statement = insert(InboundEvent).values(messages).on_conflict_do_nothing(
                    index_elements=[InboundEvent.wa_message_id]
                )
                session.execute(statement)

    def next_event(self) -> InboundEvent | None:
        earlier = aliased(InboundEvent)
        earlier_pending = select(earlier.id).where(
            earlier.wa_id == InboundEvent.wa_id,
            earlier.id < InboundEvent.id,
            earlier.body.is_not(None),
        ).exists()
        with self.sessions() as session:
            return session.scalar(
                select(InboundEvent)
                .where(
                    InboundEvent.body.is_not(None),
                    InboundEvent.next_attempt_at <= time.time(),
                    ~earlier_pending,
                )
                .order_by(InboundEvent.id)
                .limit(1)
            )

    def history(self, wa_id: str) -> list[dict[str, str]]:
        with self.sessions() as session:
            rows = session.scalars(
                select(Message)
                .where(Message.wa_id == wa_id)
                .order_by(Message.id.desc())
                .limit(HISTORY_LIMIT)
            ).all()
            return [{"role": row.role, "content": row.content} for row in reversed(rows)]

    def save_reply(self, event_id: int, reply: str) -> None:
        with self.sessions.begin() as session:
            session.get(InboundEvent, event_id).reply = reply

    def complete(self, event_id: int) -> None:
        with self.sessions.begin() as session:
            event = session.get(InboundEvent, event_id)
            session.add_all([
                Message(wa_id=event.wa_id, role="user", content=event.body),
                Message(wa_id=event.wa_id, role="assistant", content=event.reply),
            ])
            keep = select(Message.id).where(Message.wa_id == event.wa_id).order_by(
                Message.id.desc()
            ).limit(HISTORY_LIMIT)
            session.execute(delete(Message).where(Message.wa_id == event.wa_id, Message.id.not_in(keep)))
            event.body = event.reply = event.action_reply = None

    def retry_later(self, event_id: int) -> None:
        with self.sessions.begin() as session:
            event = session.get(InboundEvent, event_id)
            event.attempts += 1
            delay = min(2 ** min(event.attempts, 6), 60)
            event.next_attempt_at = time.time() + delay

    def booked_times(self, day: CalendarDate) -> set[str]:
        with self.sessions() as session:
            return set(session.scalars(
                select(Appointment.time).where(Appointment.date == day, Appointment.status == "booked")
            ))

    def book(self, event_id: int, name: str, day: CalendarDate, slot: str, reason: str) -> dict:
        with self.sessions.begin() as session:
            event = session.get(InboundEvent, event_id)
            if event.action_reply:
                return {"status": "already_processed", "confirmation": event.action_reply}
            booking_id = f"SD-{uuid4().hex[:12].upper()}"
            statement = insert(Appointment).values(
                booking_id=booking_id, wa_id=event.wa_id, name=name,
                date=day, time=slot, reason=reason, status="booked",
            ).on_conflict_do_nothing().returning(Appointment.booking_id)
            if session.scalar(statement) is None:
                return {"status": "unavailable"}
            event.action_reply = (
                f"Booked for {name} on {day:%d %b %Y} at {slot} IST. Booking ID: {booking_id}."
            )
            return {"status": "booked", "booking_id": booking_id}

    def cancel(self, event_id: int, booking_id: str) -> dict:
        with self.sessions.begin() as session:
            event = session.get(InboundEvent, event_id)
            if event.action_reply:
                return {"status": "already_processed", "confirmation": event.action_reply}
            appointment = session.scalar(select(Appointment).where(
                Appointment.booking_id == booking_id, Appointment.wa_id == event.wa_id
            ))
            if appointment is None:
                return {"status": "not_found"}
            appointment.status = "cancelled"
            event.action_reply = (
                f"Cancelled booking {booking_id} for {appointment.date:%d %b %Y} "
                f"at {appointment.time} IST."
            )
            return {"status": "cancelled", "booking_id": booking_id}

    def action_reply(self, event_id: int) -> str | None:
        with self.sessions() as session:
            return session.scalar(
                select(InboundEvent.action_reply).where(InboundEvent.id == event_id)
            )
