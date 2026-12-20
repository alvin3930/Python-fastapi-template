from sqlalchemy import create_engine, inspect

from app.database.base import Base
from app.database import entities  # noqa: F401 - register ORM entities


def test_all_entities_register_metadata() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    names = set(inspect(engine).get_table_names())
    assert {"users", "auth_identities"} <= names
    engine.dispose()
