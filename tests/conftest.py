import pytest

from civicscope.config import Settings
from civicscope.db import connect
from civicscope.refresh import install_region, refresh

from .helpers import REGION, TODAY, Script


@pytest.fixture
def settings(tmp_path, monkeypatch):
    for name in ("CIVICSCOPE_EDITOR_KEY", "CIVICSCOPE_ALLOWED_HOSTS", "CIVICSCOPE_CONTACT", "SOCRATA_APP_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    return Settings(db_path=tmp_path / "test.db")


@pytest.fixture
def conn(settings):
    connection = connect(settings.db_path)
    install_region(connection, REGION)
    yield connection
    connection.close()


@pytest.fixture
def run(conn, settings):
    """run(doc, doc, today=..., errors=...) performs one refresh over those documents."""
    def go(*documents, today=TODAY, errors=None):
        return refresh(conn, settings, connectors=[Script(documents, errors)], today=today)
    return go
