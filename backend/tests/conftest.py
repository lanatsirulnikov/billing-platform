import os
import sys
from pathlib import Path

import pytest
from app.api.customers import get_db as customers_get_db
from app.api.invoice_items import get_db as invoice_items_get_db
from app.api.invoices import get_db as invoices_get_db
from app.api.plans import get_db as plans_get_db
from app.api.subscriptions import get_db as subscriptions_get_db
from app.api.usage_records import get_db as usage_records_get_db
from app.core.settings import get_settings
from app.db.session import Base
from app.main import app
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


@pytest.fixture(scope="session")
def test_engine(tmp_path_factory):
    db_dir = tmp_path_factory.mktemp("billing-tests")
    db_file = db_dir / "test_billing.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def testing_session_factory(test_engine):
    return sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=test_engine,
    )


@pytest.fixture
def postgres_session_factory():
    database_url = os.getenv("TEST_DATABASE_URL")

    if not database_url:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL integration tests")

    parsed_url = make_url(database_url)

    if parsed_url.get_backend_name() != "postgresql":
        pytest.fail("TEST_DATABASE_URL must use PostgreSQL")

    if not parsed_url.database or not parsed_url.database.endswith("_test"):
        pytest.fail("TEST_DATABASE_URL must point to a database ending in '_test'")

    engine = create_engine(database_url, pool_pre_ping=True)

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    factory = sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=engine,
    )

    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def setup_database(test_engine):
    Base.metadata.create_all(bind=test_engine)
    yield
    Base.metadata.drop_all(bind=test_engine)


@pytest.fixture
def db_session(test_engine, testing_session_factory):
    Base.metadata.drop_all(bind=test_engine)
    Base.metadata.create_all(bind=test_engine)

    session = testing_session_factory()

    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=test_engine)
        Base.metadata.create_all(bind=test_engine)


@pytest.fixture
def client(db_session):
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[customers_get_db] = override_get_db
    app.dependency_overrides[plans_get_db] = override_get_db
    app.dependency_overrides[subscriptions_get_db] = override_get_db
    app.dependency_overrides[invoices_get_db] = override_get_db
    app.dependency_overrides[invoice_items_get_db] = override_get_db
    app.dependency_overrides[usage_records_get_db] = override_get_db

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def disable_billing_ai_by_default(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "billing_ai_enabled", False)
    monkeypatch.setattr(settings, "openai_api_key", None)
