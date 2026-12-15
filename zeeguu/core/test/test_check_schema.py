"""tools/check_schema.py: the deploy fails on a table, column or ENUM value the models
use and the database lacks, and not on extra ones."""
import enum
from types import SimpleNamespace
from unittest import TestCase

from sqlalchemy import Column, Enum, Integer, MetaData, String, Table, create_engine, inspect

from tools.check_schema import (
    adding_column,
    adding_enum_value,
    creating_table,
    database_enums,
    migrations_matching,
    missing_enum_values,
    missing_from_database,
)


def _models():
    metadata = MetaData()
    Table("word_report", metadata, Column("id", Integer, primary_key=True), Column("outcome", String(20)))
    Table("feed", metadata, Column("id", Integer, primary_key=True))
    return metadata


class CheckSchemaTest(TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        with self.engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE word_report (id INTEGER PRIMARY KEY, reason TEXT)")

    def tearDown(self):
        self.engine.dispose()

    def test_reports_missing_table_and_column(self):
        tables, columns = missing_from_database(_models(), inspect(self.engine))

        assert tables == ["feed"]
        assert columns == [("word_report", "outcome")]

    def test_extra_columns_and_tables_in_the_database_are_fine(self):
        with self.engine.begin() as connection:
            connection.exec_driver_sql("ALTER TABLE word_report ADD COLUMN outcome TEXT")
            connection.exec_driver_sql("CREATE TABLE feed (id INTEGER PRIMARY KEY, unused TEXT)")
            connection.exec_driver_sql("CREATE TABLE legacy (id INTEGER PRIMARY KEY)")

        assert missing_from_database(_models(), inspect(self.engine)) == ([], [])

    def test_hints_at_the_migration_that_adds_the_column(self):
        assert migrations_matching(*adding_column("word_report", "outcome")) == [
            "26-10-25-c--word_report_outcome.sql"
        ]
        assert "26-10-25-b--word_report.sql" in migrations_matching(creating_table("word_report"))


class CheckSchemaAgainstTheModelsTest(TestCase):
    def test_a_database_built_from_the_models_passes(self):
        import zeeguu.core.model  # noqa: F401
        import zeeguu.core.word_scheduling  # noqa: F401
        from zeeguu.core.model.db import db

        engine = create_engine("sqlite://")
        db.metadata.create_all(engine)

        assert "word_report" in db.metadata.tables
        assert "basic_sr_schedule" in db.metadata.tables
        assert missing_from_database(db.metadata, inspect(engine)) == ([], [])
        engine.dispose()


class Outcome(enum.Enum):
    TIMED_OUT = "timed_out"
    PROVIDER_ERROR = "provider_error"


def _enum_models():
    metadata = MetaData()
    Table(
        "llm_failure",
        metadata,
        Column("id", Integer, primary_key=True),
        # written as the members' values, as the ledger's columns are
        Column("kind", Enum(Outcome, values_callable=lambda e: [m.value for m in e])),
        Column("legacy", Enum("a", "b", native_enum=False)),  # a VARCHAR: takes anything
    )
    return metadata


class CheckEnumValuesTest(TestCase):
    def test_a_value_the_models_write_and_the_database_lacks_is_reported(self):
        db_enums = {("llm_failure", "kind"): {"timed_out"}}

        assert missing_enum_values(_enum_models(), db_enums) == [("llm_failure", "kind", "provider_error")]

    def test_extra_values_in_the_database_are_fine(self):
        db_enums = {("llm_failure", "kind"): {"timed_out", "provider_error", "retired_value"}}

        assert missing_enum_values(_enum_models(), db_enums) == []

    def test_values_are_compared_as_written_not_as_member_names(self):
        db_enums = {("llm_failure", "kind"): {"TIMED_OUT", "PROVIDER_ERROR"}}

        assert len(missing_enum_values(_enum_models(), db_enums)) == 2

    def test_a_column_that_is_not_an_enum_in_the_database_is_skipped(self):
        assert missing_enum_values(_enum_models(), {}) == []

    def test_the_database_enums_are_read_from_the_inspector(self):
        inspector = SimpleNamespace(
            get_table_names=lambda: ["LLM_Failure"],
            get_columns=lambda table: [
                {"name": "Kind", "type": SimpleNamespace(enums=["timed_out"])},
                {"name": "id", "type": Integer()},
            ],
        )

        assert database_enums(inspector) == {("llm_failure", "kind"): {"timed_out"}}

    def test_hints_at_the_migration_that_adds_the_value(self):
        assert migrations_matching(*adding_enum_value("word_report", "not_judged")) == [
            "26-10-25-c--word_report_outcome.sql"
        ]
