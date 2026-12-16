"""
AI Model entity for tracking which AI models were used for various tasks.
"""

from datetime import datetime
from sqlalchemy import Column, Computed, Integer, String, Text, UniqueConstraint
from zeeguu.core.model.db import db
from zeeguu.core.llm_services import models


class AIGenerator(db.Model):
    """
    Tracks AI generators (model + prompt version combinations) used for classification and generation tasks.
    Allows us to know which generator created what data and update when needed.
    """

    __tablename__ = "ai_generator"
    __table_args__ = (
        # Added 2026-12-15 (ADR 054), after one duplicate had crept in: the LLM
        # ledger counts per generator id, and a duplicate splits its counts.
        # On prompt_version_key, not prompt_version: a unique key lets NULLs
        # repeat, and (model, NULL) is the generator of every unlabeled call.
        UniqueConstraint("model_name", "prompt_version_key", name="uq_ai_generator_model_prompt"),
        {"mysql_collate": "utf8mb4_unicode_ci"},
    )

    id = Column(Integer, primary_key=True)
    model_name = Column(String(100), nullable=False)
    prompt_version = Column(String(255), nullable=True)
    # prompt_version with NULL as '', for the unique key; MySQL computes it
    prompt_version_key = Column(
        String(255), Computed("IFNULL(prompt_version, '')", persisted=True), nullable=False
    )
    description = Column(Text, nullable=True)

    def __init__(self, model_name, prompt_version=None, description=None):
        self.model_name = model_name
        self.prompt_version = prompt_version
        self.description = description

    def __repr__(self):
        return f"<AIGenerator {self.model_name}:{self.prompt_version}>"

    @classmethod
    def find_or_create(cls, session, model_name, prompt_version=None, description=None):
        """
        Find existing model or create new one.

        Flushes rather than commits, so the generator belongs to whatever unit of
        work the caller is in. It is almost always looked up while building the
        row that will reference it — a lesson, a simplified article — and
        committing here made a lookup quietly commit that half-built work too,
        past the point any later failure could roll back. Flushing still emits
        the INSERT, so the id is available immediately and a bad value still
        fails here rather than somewhere later.

        Every caller commits shortly after. Two processes creating the same
        generator at once both try to insert it; the unique key lets one
        through, and the other gets its row back (race_safe), without
        disturbing what the caller has pending.

        Args:
            session: Database session
            model_name: Name of the AI model
            prompt_version: Version of the prompt used
            description: Optional description

        Returns:
            AIGenerator instance
        """
        # .first(), not .one() inside a bare except. Before the unique key,
        # duplicates were possible and .one() raised on them; the bare except
        # then treated that — and every genuine
        # database error — as "not found" and answered with another INSERT, on a
        # session that may already be unusable. It is also how the VARCHAR(50)
        # overflow came to surface from inside an exception handler rather than at
        # the lookup that caused it.
        # The session given, not cls.query (always db.session): the LLM ledger
        # looks generators up in a session of its own
        query = session.query(cls).filter_by(model_name=model_name)
        query = query.filter_by(prompt_version=prompt_version if prompt_version else None)
        model = query.first()

        if model is None:
            from zeeguu.core.model.race_safe import find_or_create

            return find_or_create(
                session,
                cls,
                {"model_name": model_name, "prompt_version": prompt_version or None},
                lambda: cls(model_name, prompt_version or None, description),
            )
        elif description and model.description != description:
            model.description = description
            session.add(model)
            session.flush()

        return model

    @classmethod
    def get_current_classification_model(cls):
        """Get the current model used for meaning frequency classification."""
        return cls.query.filter_by(model_name=models.MEANING_FREQUENCY).first()
