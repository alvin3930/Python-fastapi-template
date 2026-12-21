from sqlalchemy import create_engine, inspect

from app.database import entities  # noqa: F401 - register ORM entities
from app.database.base import Base


def test_all_entities_register_metadata() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    names = set(inspect(engine).get_table_names())
    assert {
        "users",
        "auth_identities",
        "password_credentials",
        "auth_sessions",
        "auth_tokens",
        "email_outbox",
    } <= names
    engine.dispose()
