import pytest
from unittest.mock import patch, MagicMock, AsyncMock

from models.schemas import User


@pytest.mark.asyncio
async def test_auth_me_keeps_mobile_page_access_in_sync_with_login():
    from routers.auth import _build_token_response, get_me

    staff = User(
        id="housekeeper", tenant_id="test-hotel", email="housekeeper@example.com",
        name="Housekeeper", role="housekeeping", module_scopes=["housekeeping"],
        hashed_password="must-not-appear",
    )
    login = _build_token_response(staff.model_copy(), None).user
    current = await get_me(staff)
    assert current.page_access == login.page_access
    assert current.module_scopes == login.module_scopes == ["housekeeping"]
    assert current.effective_permissions == login.effective_permissions
    assert current.page_access["housekeeping"] is True
    assert current.page_access["finance"] is False
    assert "hashed_password" not in current.model_dump()

def test_login_cookie_attributes():
    from routers.auth import COOKIE_SECURE, _build_token_response
    from fastapi import Response
    
    user = User(id="user123", tenant_id="tenantA", email="a@b.com", name="Test", role="admin", is_active=True)
    
    mock_response = MagicMock(spec=Response)
    
    result = _build_token_response(user, None, mock_response)
    
    assert mock_response.set_cookie.call_count == 2
    
    call_args_list = mock_response.set_cookie.call_args_list
    access_cookie_args = [args[1] for args in call_args_list if args[1].get("key") == "access_token"][0]
    refresh_cookie_args = [args[1] for args in call_args_list if args[1].get("key") == "refresh_token"][0]
    
    assert access_cookie_args["httponly"] is True
    assert access_cookie_args["samesite"] == ("none" if COOKIE_SECURE else "lax")
    assert access_cookie_args["path"] == "/"
    
    assert refresh_cookie_args["httponly"] is True
    assert refresh_cookie_args["samesite"] == ("none" if COOKIE_SECURE else "lax")
    assert refresh_cookie_args["path"] == "/api/auth/refresh-token"

@pytest.mark.asyncio
async def test_logout_clears_cookies():
    from routers.auth import logout
    from fastapi import Request, Response
    from models.schemas import User
    from unittest.mock import AsyncMock
    
    request = Request({"type": "http", "headers": []})
    mock_response = MagicMock(spec=Response)
    user = User(id="user123", tenant_id="tenantA", email="a@b.com", name="Test", role="admin", is_active=True)
    
    mock_db = AsyncMock()
    
    with patch("routers.auth.revoke_jti", new_callable=AsyncMock), \
         patch("routers.auth.db", mock_db), \
         patch("routers.auth._decode_bearer_payload", return_value={"jti": "foo", "exp": 9999999999}):
         
        try:
            await logout(request=request, response=mock_response, body={}, current_user=user)
        except Exception:
            pass # We don't care if it errors after setting cookies. We just want to check cookies.
            
    # delete_cookie is called twice (access_token, refresh_token)
    # access_token(/), refresh_token(/api/auth/refresh-token), legacy refresh_token(/)
    assert mock_response.delete_cookie.call_count == 3
    
    call_args_list = mock_response.delete_cookie.call_args_list
    
    # check access_token
    access_cookie = [args[0][0] for args in call_args_list if args[0][0] == "access_token"]
    assert len(access_cookie) == 1
    
    # check refresh_token
    refresh_cookie = [args[0][0] for args in call_args_list if args[0][0] == "refresh_token"]
    assert len(refresh_cookie) == 2


@pytest.mark.asyncio
async def test_refresh_token_sets_tenant_context():
    from routers.auth import refresh_token
    from fastapi import Request, Response
    import jwt
    from core.security import JWT_SECRET, JWT_ALGORITHM
    from core.tenant_db import get_current_tenant_id
    
    # Create a mock refresh token payload
    payload = {
        "type": "refresh",
        "user_id": "user123",
        "tenant_id": "tenantABC",
        "jti": "jti123",
        "exp": 9999999999
    }
    token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
    
    # Mock request cookies
    mock_request = MagicMock(spec=Request)
    mock_request.cookies = {"refresh_token": token}
    mock_response = MagicMock(spec=Response)
    
    mock_db = AsyncMock()
    
    async def mock_find_one(*args, **kwargs):
        # Assert tenant context is set during the database lookup
        assert get_current_tenant_id() == "tenantABC"
        return {"id": "user123", "tenant_id": "tenantABC", "is_active": True}
        
    mock_db.users.find_one = AsyncMock(side_effect=mock_find_one)
    mock_db.audit_logs.insert_one = AsyncMock()
    
    with patch("routers.auth.db", mock_db), \
         patch("routers.auth.revoke_jti", return_value=True), \
         patch("routers.auth.create_token", return_value="access_token_val"), \
         patch("routers.auth.create_refresh_token", return_value=("refresh_token_val", None)):
         
        resp = await refresh_token(request=mock_request, response=mock_response, body={})
        
        # Verify that db.users.find_one was called
        assert mock_db.users.find_one.call_count == 1
        # Check that response was successfully generated
        assert resp["access_token"] == "access_token_val"
        assert resp["refresh_token"] == "refresh_token_val"
        
        # Assert tenant context is cleared after the request finishes
        assert get_current_tenant_id() is None


@pytest.mark.asyncio
async def test_refresh_token_missing_tenant_id():
    from routers.auth import refresh_token
    from fastapi import Request, Response, HTTPException
    import jwt
    from core.security import JWT_SECRET, JWT_ALGORITHM
    from core.tenant_db import get_current_tenant_id, clear_tenant_context
    
    # Ensure context is clear at start
    clear_tenant_context()
    
    # Create a mock refresh token payload MISSING tenant_id
    payload = {
        "type": "refresh",
        "user_id": "user123",
        "jti": "jti123",
        "exp": 9999999999
    }
    token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
    
    # Mock request cookies
    mock_request = MagicMock(spec=Request)
    mock_request.cookies = {"refresh_token": token}
    mock_response = MagicMock(spec=Response)
    
    with pytest.raises(HTTPException) as exc_info:
        await refresh_token(request=mock_request, response=mock_response, body={})
        
    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Malformed refresh token"
    
    # Assert tenant context remains unset
    assert get_current_tenant_id() is None

