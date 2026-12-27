"""Super-admin break-glass tool: create, diagnose and repair without storing secrets."""

import pytest

mongomock_motor = pytest.importorskip("mongomock_motor")

from scripts import bootstrap_superadmin as bs  # noqa: E402

EMAIL = "Owner@Example-Hotel.test"
PASSWORD = "correct horse battery staple"


@pytest.fixture
def mock_db(monkeypatch):
    client = mongomock_motor.AsyncMongoMockClient()
    db = client["bootstrap_test"]

    async def _fake_connect():
        return client, db

    monkeypatch.setattr(bs, "_connect", _fake_connect)
    monkeypatch.setattr(client, "close", lambda: None, raising=False)
    return db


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
    import asyncio

    assert _run(monkeypatch, ["create", "--email", EMAIL, "--create-tenant", "Test Otel"]) == 0
    user = asyncio.run(_user(mock_db))
    assert user is not None
    assert user["role"] == "super_admin"
    assert user["email"] != EMAIL.lower()  # stored encrypted
    assert PASSWORD not in str(user)

    from core._pwd import BcryptContext

    verify_password = BcryptContext().verify

    assert verify_password(PASSWORD, user["hashed_password"])
    assert asyncio.run(mock_db.tenants.count_documents({})) == 1


def test_create_refuses_duplicate_and_public_passwords(mock_db, monkeypatch):
    assert _run(monkeypatch, ["create", "--email", EMAIL, "--create-tenant", "Test Otel"]) == 0
    assert _run(monkeypatch, ["create", "--email", EMAIL, "--create-tenant", "Diğer"]) == 5
    with pytest.raises(SystemExit):
        _run(monkeypatch, ["create", "--email", "second@example-hotel.test"], password="demo123")
    with pytest.raises(SystemExit):
        _run(monkeypatch, ["create", "--email", "second@example-hotel.test"], password="short")


def test_reset_repairs_index_written_with_another_pepper(mock_db, monkeypatch):
    import asyncio

    assert _run(monkeypatch, ["create", "--email", EMAIL, "--create-tenant", "Test Otel"]) == 0
    asyncio.run(mock_db.users.update_one({}, {"$set": {"_hash_email": "0" * 64}}))
    assert asyncio.run(_user(mock_db)) is None  # what the login route sees

    assert _run(monkeypatch, ["check", "--email", EMAIL], password=None) == 0
    new_password = "another long passphrase 42"
    assert _run(monkeypatch, ["reset-password", "--email", EMAIL, "--clear-2fa"], password=new_password) == 0

    user = asyncio.run(_user(mock_db))
    assert user is not None
    from core._pwd import BcryptContext

    verify_password = BcryptContext().verify

    assert verify_password(new_password, user["hashed_password"])
    assert user["two_factor_enabled"] is False
    assert user["tokens_invalid_before"] > 0


def test_check_reports_missing_account(mock_db, monkeypatch):
    assert _run(monkeypatch, ["check", "--email", EMAIL], password=None) == 4
