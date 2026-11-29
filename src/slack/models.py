"""Slack thread ↔ pitch mapping."""

from uuid import UUID

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel

from src.models import TimestampModel, UUIDModel


class SlackThread(UUIDModel, TimestampModel, table=True):
    __tablename__ = "slack_threads"
    __table_args__ = (
        UniqueConstraint("channel_id", "thread_ts", name="slack_threads_channel_thread_key"),
    )

    channel_id: str = Field(max_length=64, index=True)
    thread_ts: str = Field(max_length=64)
    pitch_id: UUID = Field(foreign_key="pitches.id", index=True)


class SlackThreadCreate(SQLModel):
    channel_id: str
    thread_ts: str
    pitch_id: UUID
