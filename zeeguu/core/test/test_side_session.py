import pytest
from sqlalchemy import Column, Integer, String, create_engine, select
from sqlalchemy.orm import declarative_base

from zeeguu.core.database.side_session import side_session

Base = declarative_base()


class Note(Base):
    __tablename__ = "note"
    id = Column(Integer, primary_key=True)
    text = Column(String(20))


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'side.db'}")
    Base.metadata.create_all(engine)
    return engine


def _notes(engine):
    with engine.connect() as connection:
        return [row.text for row in connection.execute(select(Note.text))]


def test_the_write_is_committed_when_the_block_ends(engine):
    with side_session(engine) as session:
        session.add(Note(text="kept"))

    assert _notes(engine) == ["kept"]


def test_an_error_in_the_block_rolls_back_and_is_raised(engine):
    with pytest.raises(ValueError):
        with side_session(engine) as session:
            session.add(Note(text="lost"))
            session.flush()
            raise ValueError("boom")

    assert _notes(engine) == []


def test_a_failing_commit_is_raised_too(engine):
    with side_session(engine) as session:
        session.add(Note(id=1, text="first"))

    with pytest.raises(Exception):
        with side_session(engine) as session:
            session.add(Note(id=1, text="duplicate"))

    assert _notes(engine) == ["first"]
