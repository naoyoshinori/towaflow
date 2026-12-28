"""API token lifecycle for the approved v1 model."""

from __future__ import annotations

import builtins
from .audit import record_audit

import hashlib
import secrets
import threading
import time
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.orm import selectinload
from sqlalchemy.exc import IntegrityError

from ..infra import access, auth
from ..infra.clock import normalize_utc, now_utc
from ..infra.errors import ConflictError, DomainError, NotFoundError
from ..database import Database
from ..database.tables import (
    ApiTokenRow,
    ApiTokenWorkspaceRow,
    WorkspaceRow,
)
from ..infra.paging import ascii_lower, choices, matches, python_order
from ..infra.validation import FieldError, Validation, ValidationFailed

TOKEN_STATUSES = ("active", "revoked", "expired")
TOKEN_SORTS = ("name", "status", "expires_at", "last_used", "created_at")


class TokenError(DomainError):
    pass


class TokenNotFound(NotFoundError, TokenError):
    pass


class TokenConflict(ConflictError, TokenError):
    pass


@dataclass(frozen=True)
class Token:
    name: str
    role: str
    workspaces: tuple[str, ...]  # Workspace names or ("*",); admin is always ("*",)
    created_at: str
    expires_at: str | None
    last_used: str | None
    revoked_at: str | None


@dataclass(frozen=True)
class CreatedToken:
    token: Token
    secret: str


def _hash(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


LAST_USED_UPDATE_INTERVAL_SECONDS = 60.0


class TokenService:
    def __init__(self, database: Database, *, last_used_interval: float = LAST_USED_UPDATE_INTERVAL_SECONDS):
        self.database = database
        self._last_used_interval = last_used_interval
        self._touch_lock = threading.Lock()
        self._last_touched: dict[str, float] = {}

    def create(self, *, name, role, workspaces=(), expires_at=None, who="launch-token", client="service"):
        problems = Validation()
        if not isinstance(name, str) or not name.strip():
            problems.add("name", "name must not be empty")
        if not access.is_role(role):
            problems.add("role", f"role must be one of: {', '.join(access.ROLES)}")
        ws_list = self._workspaces(workspaces, problems)
        if not problems.failed("role") and not problems.failed("workspaces"):
            if role == "admin":
                if ws_list and ws_list != (access.EVERYWHERE,):
                    problems.add("workspaces", "admin tokens always apply to every workspace (*)")
                else:
                    ws_list = (access.EVERYWHERE,)
            elif not ws_list:
                problems.add("workspaces", "workspaces must not be empty")
            elif access.EVERYWHERE in ws_list and len(ws_list) > 1:
                problems.add("workspaces", "workspaces cannot combine * with specific workspaces")
        if expires_at is not None:
            try:
                expires_at = normalize_utc(
                    expires_at
                )  # stored as UTC text, so the check at sign-in compares like with like
            except ValueError as exc:
                problems.add("expires_at", f"expires_at: {exc}")
        try:
            return self._create(problems, name, role, ws_list, expires_at, who, client)
        except IntegrityError as exc:
            # Two requests can both pass the read; the unique name column decides.
            raise ValidationFailed([FieldError("name", "token name already exists")], conflict=True) from exc

    def _create(self, problems, name, role, workspaces, expires_at, who, client):
        with self.database.transaction() as s:
            # What is only read comes first; nothing is written while a problem is known.
            if (
                not problems.failed("name")
                and s.execute(select(ApiTokenRow).where(ApiTokenRow.name == name.strip())).first()
            ):
                problems.conflict("name", "token name already exists")
            stored_ws: list[int | None] = []
            for workspace in () if problems.failed("workspaces") else workspaces:
                if workspace == access.EVERYWHERE:
                    stored_ws.append(None)
                    continue
                ws_row = s.execute(select(WorkspaceRow).where(WorkspaceRow.name == workspace)).scalar_one_or_none()
                if ws_row is None:
                    problems.add("workspaces", f"workspace not found: {workspace}")
                    continue
                stored_ws.append(ws_row.id)
            problems.raise_if_any()
            secret = secrets.token_urlsafe(32)
            now = now_utc()
            row = ApiTokenRow(
                token_hash=_hash(secret),
                name=name.strip(),
                role=role,
                created_at=now,
                expires_at=expires_at,
                last_used=None,
                revoked_at=None,
                workspace_rows=[ApiTokenWorkspaceRow(workspace_id=ws_id) for ws_id in stored_ws],
            )
            s.add(row)
            value = Token(row.name, row.role, workspaces, row.created_at, row.expires_at, None, None)
            self._audit(
                s,
                "token.created",
                who,
                client,
                {"name": row.name, "role": row.role, "workspaces": list(workspaces)},
            )
            return CreatedToken(value, secret)

    def list(self):
        with self.database.read() as s:
            rows = list(
                s.scalars(
                    select(ApiTokenRow).options(selectinload(ApiTokenRow.workspace_rows)).order_by(ApiTokenRow.name)
                )
            )
            ws_ids = {wr.workspace_id for r in rows for wr in r.workspace_rows if wr.workspace_id is not None}
            workspace_names: dict[int, str] = {}
            if ws_ids:
                found = s.execute(select(WorkspaceRow.id, WorkspaceRow.name).where(WorkspaceRow.id.in_(ws_ids)))
                workspace_names = {workspace_id: name for workspace_id, name in found.all()}
            return [self._view(s, r, workspace_names=workspace_names) for r in rows]

    @staticmethod
    def status_of(token: Token) -> str:
        if token.revoked_at is not None:
            return "revoked"
        if token.expires_at is not None and token.expires_at <= now_utc():
            return "expired"
        return "active"

    def search(self, principal, *, status=None, q=None, sort="name", order=None) -> builtins.list[Token]:
        """The tokens `principal` may see that have `status` and match `q`, in the order of `sort`."""
        statuses = choices(status, TOKEN_STATUSES, "status", TokenError)
        if sort not in TOKEN_SORTS:
            raise TokenError(f"sort must be one of: {', '.join(TOKEN_SORTS)}")
        if order not in (None, "asc", "desc"):
            raise TokenError("order must be asc or desc")
        if not principal.has_role("admin"):
            return []
        spec = {  # sort name: (key, tie-break key, default direction); a missing time sorts as empty text
            "name": (lambda t: ascii_lower(t.name), lambda t: ascii_lower(t.name), "asc"),
            "status": (self.status_of, lambda t: ascii_lower(t.name), "asc"),
            "expires_at": (lambda t: t.expires_at or "", lambda t: ascii_lower(t.name), "asc"),
            "last_used": (lambda t: t.last_used or "", lambda t: ascii_lower(t.name), "desc"),
            "created_at": (lambda t: t.created_at, lambda t: ascii_lower(t.name), "desc"),
        }
        shown = [
            item
            for item in self.list()
            if (statuses is None or self.status_of(item) in statuses) and matches(q, item.name)
        ]
        return python_order(shown, sort, order, spec)

    def revoke(self, name, *, who="launch-token", client="service"):
        with self.database.transaction() as s:
            r = s.execute(select(ApiTokenRow).where(ApiTokenRow.name == name)).scalar_one_or_none()
            if r is None:
                raise TokenNotFound(f"token not found: {name}")
            if r.revoked_at is not None:
                raise TokenConflict("token is already revoked")
            r.revoked_at = now_utc()
            v = self._view(s, r)
            self._audit(s, "token.revoked", who, client, {"name": name})
            return v

    def delete(self, name, *, who="launch-token", client="service") -> None:
        token_hash = None
        with self.database.transaction() as s:
            r = s.execute(select(ApiTokenRow).where(ApiTokenRow.name == name)).scalar_one_or_none()
            if r is None:
                raise TokenNotFound(f"token not found: {name}")
            if r.revoked_at is None and (r.expires_at is None or r.expires_at > now_utc()):
                raise TokenConflict("active token must be revoked before deletion")
            token_hash = r.token_hash
            s.delete(r)
            self._audit(s, "token.deleted", who, client, {"name": name})
        if token_hash is not None:
            with self._touch_lock:
                self._last_touched.pop(token_hash, None)

    def authenticate(self, secret):
        digest = _hash(secret)
        now = now_utc()
        with self.database.transaction() as s:
            r = s.get(ApiTokenRow, digest)
            if r is None or r.revoked_at is not None or (r.expires_at is not None and r.expires_at <= now):
                return None
            r.last_used = now
            return self._view(s, r)

    def _touch_last_used(self, token_hash: str, current_last_used: str | None, now: str) -> None:
        mono = time.monotonic()
        with self._touch_lock:
            prev = self._last_touched.get(token_hash)
            if current_last_used is not None and prev is not None and (mono - prev) < self._last_used_interval:
                return
            self._last_touched[token_hash] = mono
        with self.database.transaction() as s:
            s.execute(update(ApiTokenRow).where(ApiTokenRow.token_hash == token_hash).values(last_used=now))

    def authenticate_principal(self, secret):
        digest = _hash(secret)
        now = now_utc()
        with self.database.read() as s:
            r = s.get(ApiTokenRow, digest)
            if r is None or r.revoked_at is not None or (r.expires_at is not None and r.expires_at <= now):
                return None
            principal = self._principal(r)
            last_used = r.last_used
        self._touch_last_used(digest, last_used, now)
        return principal

    def session_source(self, secret) -> str | None:
        """The name of the issued token this secret is, for the session exchange; None unless it is active."""
        principal = self.authenticate_principal(secret)
        return None if principal is None else principal.name.removeprefix("token:")

    def session_principal(self, name: str):
        """What a session made from the token `name` may do right now, worked out again on every request, so a
        revoked or expired token ends its sessions and a changed scope applies at once. None when it is not active."""
        now = now_utc()
        with self.database.read() as s:
            r = s.execute(select(ApiTokenRow).where(ApiTokenRow.name == name)).scalar_one_or_none()
            if r is None or r.revoked_at is not None or (r.expires_at is not None and r.expires_at <= now):
                return None
            principal = self._principal(r)
            token_hash = r.token_hash
            last_used = r.last_used
        self._touch_last_used(token_hash, last_used, now)
        return principal

    def name_is_valid(self, name: str) -> bool:
        """Whether the token `name` is still active; read-only (``last_used`` is not touched)."""
        with self.database.read() as s:
            r = s.execute(select(ApiTokenRow).where(ApiTokenRow.name == name)).scalar_one_or_none()
            return r is not None and r.revoked_at is None and (r.expires_at is None or r.expires_at > now_utc())

    def is_valid(self, secret) -> bool:
        """Whether the secret is still an unrevoked, unexpired token; read-only (``last_used`` is not touched)."""
        with self.database.read() as s:
            r = s.get(ApiTokenRow, _hash(secret))
            return r is not None and r.revoked_at is None and (r.expires_at is None or r.expires_at > now_utc())

    @staticmethod
    def _workspaces(workspaces, problems=None) -> tuple[str, ...]:
        """The distinct trimmed Workspace names (or '*') of ``workspaces``."""

        def refuse(message):
            if problems is None:
                raise TokenError(message)
            problems.add("workspaces", message)

        if not isinstance(workspaces, (list, tuple)):
            refuse("workspaces must be a string array")
            return ()
        seen: list[str] = []
        for item in workspaces:
            if not isinstance(item, str) or not item.strip():
                refuse("workspaces: each entry must be a workspace name or *")
                continue
            trimmed = item.strip()
            if trimmed in seen:
                refuse(f"workspaces: {trimmed} is given more than once")
                continue
            seen.append(trimmed)
        return tuple(seen)

    @staticmethod
    def _principal(r: ApiTokenRow):
        everywhere = r.role == "admin"
        workspace_ids: set[int] = set()
        for item in r.workspace_rows:
            if item.workspace_id is None:
                everywhere = True
            else:
                workspace_ids.add(item.workspace_id)
        return auth.Principal(
            f"token:{r.name}",
            role=r.role,
            everywhere=everywhere,
            workspace_ids=frozenset() if everywhere else frozenset(workspace_ids),
        )

    @staticmethod
    def _view(s, r: ApiTokenRow, *, workspace_names: dict[int, str] | None = None):
        if r.role == "admin":
            shown = [access.EVERYWHERE]
        else:
            shown = []
            for item in r.workspace_rows:
                if item.workspace_id is None:
                    shown.append(access.EVERYWHERE)
                elif workspace_names is not None:
                    if (ws_name := workspace_names.get(item.workspace_id)) is not None:
                        shown.append(ws_name)
                elif (row := s.get(WorkspaceRow, item.workspace_id)) is not None:
                    shown.append(row.name)
        return Token(
            r.name,
            r.role,
            tuple(shown),
            r.created_at,
            r.expires_at,
            r.last_used,
            r.revoked_at,
        )

    @staticmethod
    def _audit(s, kind, who, client, detail):
        record_audit(s, kind, who, client, detail)
