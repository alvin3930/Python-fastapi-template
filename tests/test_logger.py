from utils.logger.logger import _redact


def test_secret_redaction() -> None:
    value = _redact("password=hunter2 Authorization: Bearer abc.def.ghi")
    assert "hunter2" not in value
    assert "abc.def.ghi" not in value
    url = _redact("postgresql://app:topsecret@db.internal/app")
    assert "topsecret" not in url
