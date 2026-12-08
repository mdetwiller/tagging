from __future__ import annotations

from sqlalchemy import Boolean, Column, Float, Integer, String

from .db import CorticoBase

# Read-only mirrors of the snapshot, holding only the columns this app reads.


class Conversation(CorticoBase):
    __tablename__ = "conversation"

    id = Column(Integer, primary_key=True)
    project_id = Column(Integer)
    title = Column(String, nullable=False)


class Highlight(CorticoBase):
    __tablename__ = "highlight"

    id = Column(Integer, primary_key=True)
    conversation_id = Column(Integer, nullable=False)
    text = Column(String, nullable=False)
    start_offset = Column(Float, nullable=False)
    end_offset = Column(Float, nullable=False)
    review_status = Column(String, nullable=False)


class Snippet(CorticoBase):
    """One speaker turn; consecutive snippets in a conversation never share a speaker."""

    __tablename__ = "snippet"

    id = Column(Integer, primary_key=True)
    conversation_id = Column(Integer, nullable=False)
    order_index = Column(Integer, nullable=False)
    start_offset = Column(Float, nullable=False)
    end_offset = Column(Float, nullable=False)
    text = Column(String, nullable=False)
    is_facilitator_prompt = Column(Boolean, nullable=False)


class GuideQuestion(CorticoBase):
    __tablename__ = "guidequestion"

    id = Column(Integer, primary_key=True)
    text = Column(String, nullable=False)
    shorthand_code = Column(String)
    order_index = Column(Integer, nullable=False)


class Project(CorticoBase):
    __tablename__ = "project"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)


class HighlightSpeaker(CorticoBase):
    """Who speaks in a highlight, from Cortico's highlight transcript (scripts/fetch_speakers.py).
    Hosted only: the local snapshot has no such table, so read it through
    `judgments.speakers_for`, which checks that it exists."""

    __tablename__ = "highlight_speaker"

    highlight_id = Column(Integer, primary_key=True)
    # The non-facilitator who says the most words, else whoever does.
    speaker = Column(String)
    # Every non-facilitator speaker, in order of first appearance, joined with ", ".
    speakers = Column(String)
