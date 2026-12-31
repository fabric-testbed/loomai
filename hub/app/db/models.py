"""SQLAlchemy async ORM models."""

from __future__ import annotations

import datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(255), unique=True, nullable=False, index=True)
    email = Column(String(255), nullable=True)
    sub = Column(String(512), unique=True, nullable=False, index=True)
    fabric_uuid = Column(String(255), nullable=True)
    bastion_login = Column(String(255), nullable=True)
    roles_json = Column(Text, default="[]")
    admin = Column(Boolean, default=False)
    created_at = Column(DateTime, server_default=func.now())
    last_login = Column(DateTime, onupdate=func.now(), server_default=func.now())

    # relationships
    servers = relationship("Server", back_populates="user", cascade="all, delete-orphan")
    token_stores = relationship("TokenStore", back_populates="user", cascade="all, delete-orphan")


class Server(Base):
    __tablename__ = "servers"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String(255), default="")
    state = Column(String(32), default="stopped")  # pending | ready | stopping | stopped
    started_at = Column(DateTime, nullable=True)
    last_activity = Column(DateTime, nullable=True)
    # Last time the pod reported a running job (see app/culler/policy.py).
    last_busy = Column(DateTime, nullable=True)
    # True once the page or the pod has reported activity since this server
    # started: the image supports activity reporting. Reset at spawn.
    activity_reported = Column(Boolean, nullable=True, default=False)
    pod_name = Column(String(255), nullable=True)

    user = relationship("User", back_populates="servers")


class TokenStore(Base):
    __tablename__ = "token_stores"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    id_token = Column(Text, nullable=True)
    refresh_token = Column(Text, nullable=True)
    fabric_tokens_json = Column(Text, nullable=True)
    project_id = Column(String(255), nullable=True)
    projects_json = Column(Text, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, onupdate=func.now(), server_default=func.now())

    user = relationship("User", back_populates="token_stores")


class RecordAnchor(Base):
    """One audit-row hash a user's pod sent (WARP receipts; app/routes/record_anchors.py).

    Append-only: rows are inserted and never updated or deleted by the hub.
    """

    __tablename__ = "record_anchors"
    __table_args__ = (UniqueConstraint("username", "session", "seq", name="uq_record_anchor_row"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(255), nullable=False, index=True)
    session = Column(String(128), nullable=False)
    seq = Column(Integer, nullable=False)
    prev = Column(String(80), nullable=False)
    row_hash = Column(String(80), nullable=False)
    row_ts = Column(Float, nullable=True)       # the pod's clock; received_at is the hub's
    received_at = Column(DateTime, server_default=func.now(), nullable=False)
