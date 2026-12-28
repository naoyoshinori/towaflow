"""Small transaction boundary for the v1 Database."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .core import check_database, create_engine, create_database

_ENDED = ("completed", "failed", "cancelled")


def _leave_queue_position(session, _flush_context, _instances) -> None:
    """A Job that has ended keeps its Queue (queue_id) so Queue Chat can show its conversation again, but it no
    longer has a place in the waiting order: its queue_position becomes NULL whichever code ended it."""
    from .tables import JobRow

    for row in list(session.dirty) + list(session.new):
        if isinstance(row, JobRow) and row.state in _ENDED and row.queue_position is not None:
            row.queue_position = None


class Database:
    """Open an exact-version v1 Database and provide ORM transactions."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        check_database(self.path)
        self._engine: Engine | None = create_engine(self.path)
        # The hooks belong to this Database's sessions only: a Session opened on another engine is never touched.
        self._session_factory = sessionmaker(bind=self._engine, expire_on_commit=False)
        self._before_commit_hooks: list[Callable[[Session], None]] = []
        self._after_commit_hooks: list[Callable[[dict], None]] = []
        self._domain_hooks_installed: bool = False
        event.listen(self._session_factory, "before_flush", _leave_queue_position)
        self.notifier = None  # optional ChangeNotifier reference set by the composition root

    def on_before_flush(self, fn: Callable) -> None:
        event.listen(self._session_factory, "before_flush", fn)

    def on_after_flush(self, fn: Callable) -> None:
        event.listen(self._session_factory, "after_flush", fn)

    def on_after_flush_postexec(self, fn: Callable) -> None:
        event.listen(self._session_factory, "after_flush_postexec", fn)

    def on_before_commit(self, fn: Callable[[Session], None]) -> None:
        self._before_commit_hooks.append(fn)

    def on_after_commit(self, fn: Callable[[dict], None]) -> None:
        self._after_commit_hooks.append(fn)

    @classmethod
    def create(cls, path: str | Path) -> Database:
        create_database(path)
        return cls(path)

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        """Commit one service operation, or roll it back on any exception.

        The operation is a write transaction (BEGIN IMMEDIATE): writers run one at a time, so a state it reads in the
        block is still that state when it updates. Do not open another transaction inside the block; it would wait
        for this one."""
        if self._engine is None:
            raise RuntimeError("database is closed")
        session_info: dict = {}
        with self._session_factory() as session, session.begin():
            session.connection(execution_options={"write": True})  # begins the transaction before anything is read
            yield session
            for hook in self._before_commit_hooks:
                hook(session)
            session_info = dict(session.info)
        for after_hook in self._after_commit_hooks:
            after_hook(session_info)

    @contextmanager
    def read(self) -> Iterator[Session]:
        """Provide a read session and roll back any accidental changes."""
        if self._engine is None:
            raise RuntimeError("database is closed")
        with self._session_factory() as session:
            try:
                yield session
            finally:
                session.rollback()

    def close(self) -> None:
        if self._engine is not None:
            self._engine.dispose()
            self._engine = None

    def __enter__(self) -> Database:
        return self

    def __exit__(self, _type, _value, _traceback) -> None:
        self.close()
