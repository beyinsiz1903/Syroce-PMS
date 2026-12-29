"""Super-admin break-glass tool: create, diagnose and repair without storing secrets.

Runs against mongomock when it is installed (fast, local) and otherwise
against the real MongoDB at MONGO_URL, in a throwaway database, which is
what CI provides. Each asyncio.run gets its own client so the motor client
is never reused across event loops.
"""

import asyncio
import os
import uuid

import pytest

try:
    import mongomock_motor
except ImportError:  # CI uses the real MongoDB service instead
    mongomock_motor = None

from scripts import bootstrap_superadmin as bs

EMAIL = "Owner@Example-Hotel.test"
PASSWORD = "correct horse battery staple"


@pytest.fixture
def mock_db(monkeypatch):
    """Yield run(fn): runs the coroutine fn(db) against the test database."""
    if mongomock_motor is not None:
        shared = mongomock_motor.AsyncMongoMockClient()
        monkeypatch.setattr(shared, "close", lambda: None, raising=False)

        def make():
            return shared, shared["bootstrap_test"]

        real = False
    else:
        url = os.environ.get("MONGO_URL", "mongodb://localhost:27017")
        from motor.motor_asyncio import AsyncIOMotorClient

        name = f"bootstrap_test_{uuid.uuid4().hex[:10]}"

        def make():
            client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=5000)
            return client, client[name]

        real = True

    async def _fake_connect():
        return make()

    monkeypatch.setattr(bs, "_connect", _fake_connect)

    def run(fn):
        async def go():
            client, db = make()
            try:
                return await fn(db)
            finally:
                if real:
                    client.close()

        return asyncio.run(go())

    yield run
    if real:
        run(lambda db: db.client.drop_database(db.name))


def _run(monkeypatch, argv, password=PASSWORD):
    if password is not None:
        monkeypatch.setenv("SYROCE_ADMIN_PASSWORD", password)
    else:
        monkeypatch.delenv("SYROCE_ADMIN_PASSWORD", raising=False)
    return bs.main(argv)


async def _user(db):
    from security.encrypted_lookup import build_user_email_query

    return await db.users.find_one(build_user_email_query(EMAIL.lower()))


def test_create_on_empty_database_encrypts_email_and_hashes_password(mock_db, monkeypatch):
    assert _run(monkeypatch, ["create", "--email", EMAIL, "--create-tenant", "Test Otel"]) == 0
    user = mock_db(_user)
    assert user is not None
    assert user["role"] == "super_admin"
    assert user["email"] != EMAIL.lower()  # stored encrypted
    assert PASSWORD not in str(user)

    from core._pwd import BcryptContext

    verify_password = BcryptContext().verify

    assert verify_password(PASSWORD, user["hashed_password"])
    assert mock_db(lambda db: db.tenants.count_documents({})) == 1


def test_create_refuses_duplicate_and_public_passwords(mock_db, monkeypatch):
    assert _run(monkeypatch, ["create", "--email", EMAIL, "--create-tenant", "Test Otel"]) == 0
    assert _run(monkeypatch, ["create", "--email", EMAIL, "--create-tenant", "Diğer"]) == 5
    with pytest.raises(SystemExit):
        _run(monkeypatch, ["create", "--email", "second@example-hotel.test"], password="demo123")
    with pytest.raises(SystemExit):
        _run(monkeypatch, ["create", "--email", "second@example-hotel.test"], password="short")


def test_rejected_password_does_not_leave_a_half_created_hotel(mock_db, monkeypatch):
    with pytest.raises(SystemExit):
        _run(monkeypatch, ["create", "--email", EMAIL, "--create-tenant", "Test Otel"], password="short")
    assert mock_db(lambda db: db.tenants.count_documents({})) == 0
    assert mock_db(_user) is None


def test_failed_user_write_rolls_back_the_new_hotel(mock_db, monkeypatch):
    import security.encrypted_lookup as lookup

    def _boom(doc):
        raise RuntimeError("yazılamadı")

    monkeypatch.setattr(lookup, "encrypt_user_doc", _boom)
    with pytest.raises(RuntimeError):
        _run(monkeypatch, ["create", "--email", EMAIL, "--create-tenant", "Test Otel"])
    assert mock_db(lambda db: db.tenants.count_documents({})) == 0


def test_reset_repairs_index_written_with_another_pepper(mock_db, monkeypatch):
    assert _run(monkeypatch, ["create", "--email", EMAIL, "--create-tenant", "Test Otel"]) == 0
    mock_db(lambda db: db.users.update_one({}, {"$set": {"_hash_email": "0" * 64}}))
    assert mock_db(_user) is None  # what the login route sees

    assert _run(monkeypatch, ["check", "--email", EMAIL], password=None) == 0
    new_password = "another long passphrase 42"
    assert _run(monkeypatch, ["reset-password", "--email", EMAIL, "--clear-2fa"], password=new_password) == 0

    user = mock_db(_user)
    assert user is not None
    from core._pwd import BcryptContext

    verify_password = BcryptContext().verify

    assert verify_password(new_password, user["hashed_password"])
    assert user["two_factor_enabled"] is False
    assert user["tokens_invalid_before"] > 0


def test_check_reports_missing_account(mock_db, monkeypatch):
    assert _run(monkeypatch, ["check", "--email", EMAIL], password=None) == 4
