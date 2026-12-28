"""Load the rows a list refers to with one query per table, instead of one `session.get()` per row.

`session.get()` answers from the session's identity map when the row is already loaded, so a list that preloads the
rows it will look up keeps its code as it is and issues a constant number of queries, however long the page is. A
row that does not exist is still asked for again by `get()`; that is only the case of a deleted definition.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select

CHUNK = 500  # well under SQLite's limit on bound variables


def preload(session, model, ids: Iterable[int | None], *, options: Iterable = ()) -> None:
    """Put the rows of `model` with these primary keys into the session (None and repeated ids are ignored)."""
    wanted = sorted({i for i in ids if i is not None})
    loader_options = tuple(options)
    for start in range(0, len(wanted), CHUNK):
        chunk = wanted[start : start + CHUNK]
        stmt = select(model).where(model.id.in_(chunk))
        if loader_options:
            stmt = stmt.options(*loader_options)
        rows = list(session.scalars(stmt))
        # A session's identity map holds its rows only weakly: keep them, or `get()` finds them gone and asks again.
        session.info.setdefault("preloaded", []).append(rows)
