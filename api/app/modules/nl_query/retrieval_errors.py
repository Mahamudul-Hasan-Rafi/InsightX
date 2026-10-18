"""Operational retrieval failures and request-owned transaction isolation.

Provider outages may degrade a dense channel. Metadata SQL failures must not
masquerade as semantic ambiguity or leave a request's outer transaction failed.
"""
from contextlib import asynccontextmanager

from sqlalchemy.exc import SQLAlchemyError


class RetrievalIndexUnavailable(RuntimeError):
    """A required metadata/index read failed; contains no driver exception text."""


@asynccontextmanager
async def metadata_savepoint(db):
    """Rollback optional reads locally, preserving earlier request writes.

    Pure injected service tests can omit a session. Every live entrypoint uses
    an AsyncSession, where all SQL failures roll back the enclosing savepoint.
    Connection loss remains a terminal operational failure for the outer request
    owner to clean up. This helper never rolls back earlier request writes.
    """
    if db is None:
        yield
        return
    try:
        async with db.begin_nested():
            yield
    except SQLAlchemyError as exc:
        raise RetrievalIndexUnavailable("Schema retrieval metadata is temporarily unavailable.") from exc
