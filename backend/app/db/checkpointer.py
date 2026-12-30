"""SQLAlchemy-backed LangGraph checkpoint saver persisting across restarts (PostgreSQL & SQLite)."""

from __future__ import annotations

import base64
import threading
from collections.abc import Iterator, Sequence
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
    get_checkpoint_metadata,
)
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from backend.app.db.models import GraphCheckpoint
from backend.app.db.session import system_rls_context


def _encode_typed(val: tuple[str, bytes]) -> list[str]:
    return [val[0], base64.b64encode(val[1]).decode("ascii")]


def _decode_typed(val: list[str] | tuple[str, str]) -> tuple[str, bytes]:
    return str(val[0]), base64.b64decode(val[1])


class SqlAlchemyCheckpointSaver(InMemorySaver):
    """LangGraph BaseCheckpointSaver backed by the GraphCheckpoint SQL table.

    Uses isolated short-lived SQLAlchemy Sessions bound to the underlying Engine and a
    reentrant lock so LangGraph Pregel worker threads never collide on a shared Session.
    """

    def __init__(self, session_or_engine: Session | Engine) -> None:
        super().__init__()
        self._db_lock = threading.RLock()
        if isinstance(session_or_engine, Engine):
            self._bind: Engine = session_or_engine
        else:
            bind = session_or_engine.get_bind()
            assert isinstance(bind, Engine)
            self._bind = bind

    def _hydrate_thread_from_db(self, thread_id: str) -> None:
        with self._db_lock:
            if thread_id in self.storage and any(self.storage[thread_id].values()):
                return
            with Session(self._bind, expire_on_commit=False) as db, system_rls_context(db):
                rows = db.scalars(
                    select(GraphCheckpoint).where(GraphCheckpoint.thread_id == thread_id)
                ).all()
                for row in rows:
                    payload = row.state_json or {}
                    lg = payload.get("_lg_checkpoint")
                    if not isinstance(lg, dict):
                        continue
                    ns = row.checkpoint_ns or ""
                    ckpt_id = row.checkpoint_id
                    ckpt_blob = _decode_typed(lg["checkpoint"])
                    meta_blob = _decode_typed(lg["metadata"])
                    parent_id = row.parent_checkpoint_id
                    self.storage[thread_id][ns][ckpt_id] = (ckpt_blob, meta_blob, parent_id)

                    for blob_item in lg.get("blobs", []):
                        k, ver, typed = blob_item
                        self.blobs[(thread_id, ns, str(k), ver)] = _decode_typed(typed)

                    outer_key = (thread_id, ns, ckpt_id)
                    for w_item in lg.get("writes", []):
                        task_id, ch, typed, task_path = w_item
                        idx = WRITES_IDX_MAP.get(ch, len(self.writes[outer_key]))
                        self.writes[outer_key][(str(task_id), idx)] = (
                            str(task_id),
                            str(ch),
                            _decode_typed(typed),
                            str(task_path),
                        )

    def _persist_checkpoint_row(
        self,
        *,
        thread_id: str,
        checkpoint_ns: str,
        checkpoint_id: str,
        summary_state: dict[str, Any] | None = None,
        pending_interrupt: str | None = None,
    ) -> None:
        with self._db_lock:
            saved = self.storage[thread_id][checkpoint_ns].get(checkpoint_id)
            if saved is None:
                return
            ckpt_typed, meta_typed, parent_id = saved
            ckpt_obj: Checkpoint = self.serde.loads_typed(ckpt_typed)
            channel_versions = ckpt_obj.get("channel_versions", {})

            blob_entries = []
            for k, v in channel_versions.items():
                b = self.blobs.get((thread_id, checkpoint_ns, k, v))
                if b is not None:
                    blob_entries.append([k, v, _encode_typed(b)])

            outer_key = (thread_id, checkpoint_ns, checkpoint_id)
            write_entries = [
                [task_id, ch, _encode_typed(val), task_path]
                for task_id, ch, val, task_path in self.writes.get(outer_key, {}).values()
            ]

            chan_vals = summary_state or {}
            if not chan_vals:
                loaded_vals = self._load_blobs(thread_id, checkpoint_ns, channel_versions)
                if isinstance(loaded_vals, dict):
                    chan_vals = loaded_vals

            cur_status = chan_vals.get("status")
            is_completed = cur_status not in {None, "", "DRAFT", "AWAITING_CONFIRMATION"}
            state_payload: dict[str, Any] = {
                "grievance_id": chan_vals.get("grievance_id"),
                "citizen_id": chan_vals.get("citizen_id"),
                "trace_id": chan_vals.get("trace_id"),
                "sensitive": bool(chan_vals.get("sensitive", False)),
                "identity_hiding": bool(chan_vals.get("identity_hiding", False)),
                "completed": bool(is_completed),
                "_lg_checkpoint": {
                    "checkpoint": _encode_typed(ckpt_typed),
                    "metadata": _encode_typed(meta_typed),
                    "blobs": blob_entries,
                    "writes": write_entries,
                },
            }

            with Session(self._bind, expire_on_commit=False) as db, system_rls_context(db):
                db.merge(
                    GraphCheckpoint(
                        thread_id=thread_id,
                        checkpoint_ns=checkpoint_ns,
                        checkpoint_id=checkpoint_id,
                        parent_checkpoint_id=parent_id,
                        state_json=state_payload,
                        pending_interrupt=pending_interrupt,
                    )
                )
                db.commit()

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        thread_id = config["configurable"]["thread_id"]
        self._hydrate_thread_from_db(thread_id)
        with self._db_lock:
            return super().get_tuple(config)

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        if config and "configurable" in config and "thread_id" in config["configurable"]:
            self._hydrate_thread_from_db(config["configurable"]["thread_id"])
        with self._db_lock:
            return iter(list(super().list(config, filter=filter, before=before, limit=limit)))

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        values = dict(checkpoint.get("channel_values") or {})
        with self._db_lock:
            out_cfg = super().put(config, checkpoint, metadata, new_versions)
            thread_id = out_cfg["configurable"]["thread_id"]
            ns = out_cfg["configurable"].get("checkpoint_ns", "")
            ckpt_id = out_cfg["configurable"]["checkpoint_id"]
            meta_obj = get_checkpoint_metadata(config, metadata)
            awaiting_conf = (
                meta_obj.get("writes") is not None and not values.get("citizen_confirmed")
            )
            pending = "citizen_confirmation" if awaiting_conf else None
            self._persist_checkpoint_row(
                thread_id=thread_id,
                checkpoint_ns=ns,
                checkpoint_id=ckpt_id,
                summary_state=values,
                pending_interrupt=pending,
            )
            return out_cfg

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        with self._db_lock:
            super().put_writes(config, writes, task_id, task_path=task_path)
            thread_id = config["configurable"]["thread_id"]
            ns = config["configurable"].get("checkpoint_ns", "")
            ckpt_id = get_checkpoint_id(config)
            if ckpt_id:
                has_interrupt = any(ch == "__interrupt__" for ch, _ in writes)
                self._persist_checkpoint_row(
                    thread_id=thread_id,
                    checkpoint_ns=ns,
                    checkpoint_id=ckpt_id,
                    pending_interrupt="citizen_confirmation" if has_interrupt else None,
                )
