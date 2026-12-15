#!/usr/bin/env python
"""
Fail if the database lacks a table, column or ENUM value that the models use.

The deploy script (ops running/api/restart.sh) runs this before switching
traffic, so code whose migration was never run does not go live: on 27 Oct
2026 the WordReport.outcome column was deployed without
26-10-25-c--word_report_outcome.sql and every exercise issue report failed.

Only missing tables and columns count. Extra ones in the database are fine:
migrations run before the deploy, and some columns stay unused until a later
migration drops them. Types are not compared, except the values of an ENUM:
a value the models write and the column does not list fails every insert of
it, and where the failure is swallowed (the LLM failure ledger, ADR 054) the
rows are lost without a sign. Extra values in the database are fine, as
extra columns are.

Deliberately does not use create_app_for_scripts(): it calls db.create_all(),
which would build a missing table from the model before we could see it is
missing.

Usage:
    python -m tools.check_schema

Exit code 0 when the schema has everything the models need, 1 otherwise.
"""

import os
import re
import sys

MIGRATIONS_FOLDER = os.path.join(os.path.dirname(__file__), "migrations")


def missing_from_database(metadata, inspector):
    """
    Returns (missing_tables, missing_columns): table names, and
    (table, column) pairs, that the metadata has and the database doesn't.
    """
    # MySQL on Linux compares table names case-sensitively, but a model
    # declaring "User" for a table created as "user" is not what we hunt here
    db_tables = {name.lower(): name for name in inspector.get_table_names()}

    missing_tables = []
    missing_columns = []
    for table in sorted(metadata.tables.values(), key=lambda t: t.name):
        db_name = db_tables.get(table.name.lower())
        if db_name is None:
            missing_tables.append(table.name)
            continue
        db_columns = {c["name"].lower() for c in inspector.get_columns(db_name)}
        for column in table.columns:
            if column.name.lower() not in db_columns:
                missing_columns.append((table.name, column.name))

    return missing_tables, missing_columns


def database_enums(inspector):
    """{(table, column): the values the column allows}, for the database's
    ENUM columns, names in lower case as missing_from_database compares them."""
    enums = {}
    for table in inspector.get_table_names():
        for column in inspector.get_columns(table):
            values = getattr(column["type"], "enums", None)
            if values is not None:
                enums[(table.lower(), column["name"].lower())] = set(values)
    return enums


def missing_enum_values(metadata, db_enums):
    """
    (table, column, value) for each value a model's ENUM column can write and
    the database's ENUM does not list. db_enums: as database_enums returns.

    Compared as written, case and all: SQLAlchemy writes an Enum's values
    (with values_callable) or its member names, and reads back only those.
    A column the database does not have as an ENUM is skipped: a missing one
    is reported by missing_from_database, and any other type takes any value.
    """
    from sqlalchemy import Enum

    missing = []
    for table in sorted(metadata.tables.values(), key=lambda t: t.name):
        for column in table.columns:
            if not isinstance(column.type, Enum) or not column.type.native_enum:
                continue
            allowed = db_enums.get((table.name.lower(), column.name.lower()))
            if allowed is None:
                continue
            missing += [(table.name, column.name, v) for v in column.type.enums if v not in allowed]
    return missing


def migrations_matching(*patterns):
    """The migration files that match all the given regexes; a hint, not a proof."""
    found = []
    for file_name in sorted(os.listdir(MIGRATIONS_FOLDER)):
        if not file_name.endswith(".sql"):
            continue
        with open(os.path.join(MIGRATIONS_FOLDER, file_name), errors="replace") as f:
            content = f.read()
        if all(re.search(p, content, re.IGNORECASE) for p in patterns):
            found.append(file_name)
    return found


def creating_table(table):
    # CREATE TABLE [IF NOT EXISTS] [`]table[`]
    return rf"CREATE\s+TABLE\s+(IF\s+NOT\s+EXISTS\s+)?`?{re.escape(table)}`?[\s(]"


def adding_column(table, column):
    return [rf"ALTER\s+TABLE\s+`?{re.escape(table)}`?\s", rf"ADD\s+(COLUMN\s+)?`?{re.escape(column)}\b"]


def adding_enum_value(table, value):
    return [rf"`?{re.escape(table)}`?", rf"'{re.escape(value)}'"]


def main():
    from flask import Flask
    from sqlalchemy import create_engine, inspect

    from zeeguu.config.loader import load_configuration_or_abort

    # Importing the packages registers every model with db.metadata
    import zeeguu.core.model  # noqa: F401
    import zeeguu.core.word_scheduling  # noqa: F401
    from zeeguu.core.model.db import db

    app = Flask("Zeeguu-SchemaCheck")
    load_configuration_or_abort(app, "ZEEGUU_CONFIG", ["SQLALCHEMY_DATABASE_URI"])

    engine = create_engine(app.config["SQLALCHEMY_DATABASE_URI"])
    try:
        inspector = inspect(engine)
        missing_tables, missing_columns = missing_from_database(db.metadata, inspector)
        missing_values = missing_enum_values(db.metadata, database_enums(inspector))
    finally:
        engine.dispose()

    if not missing_tables and not missing_columns and not missing_values:
        print(
            f"Schema OK: the database has all {len(db.metadata.tables)} model tables, "
            "their columns and their ENUM values."
        )
        return 0

    print("The database lacks what the models use. Run the migration first:")
    for table in missing_tables:
        hint = migrations_matching(creating_table(table))
        print(f"  table {table}" + (f"  (see {', '.join(hint)})" if hint else ""))
    for table, column in missing_columns:
        hint = migrations_matching(*adding_column(table, column))
        print(f"  column {table}.{column}" + (f"  (see {', '.join(hint)})" if hint else ""))
    for table, column, value in missing_values:
        hint = migrations_matching(*adding_enum_value(table, value))
        print(f"  value '{value}' of {table}.{column}" + (f"  (see {', '.join(hint)})" if hint else ""))
    return 1


if __name__ == "__main__":
    sys.exit(main())
