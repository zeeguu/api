"""
A session of its own, for a write that must not share the caller's
transaction: a record that has to survive the caller's rollback, or a row
whose commit must not also commit the caller's half-done work.

    with side_session() as session:
        session.add(...)
    # committed here

On an error the side session is rolled back and the error raised: the
caller decides whether it matters (catch it, log it, report it), since a
`with` that swallowed it would run the code after the block as if the write
had happened.
"""

from contextlib import contextmanager

from sqlalchemy.orm import Session


@contextmanager
def side_session(bind=None):
    """
    `bind`: the engine (or connection) to write through; the app's engine by
    default, which needs an app context. The LLM ledger passes its own, to
    write from threads that have none.
    """
    if bind is None:
        from zeeguu.core.model.db import db

        bind = db.engine
    session = Session(bind=bind)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
