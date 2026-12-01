import os

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from auth_utils import decode_access_token
from crud import get_user_by_id
from db import get_db
from llm_client import reset_runtime_llm_config, set_runtime_llm_config
from services.llm_monitor import set_llm_call_context, reset_llm_call_context
from services.llm_settings import get_user_active_llm_runtime_config


security = HTTPBearer(auto_error=False)


def get_admin_usernames() -> set[str]:
    raw = os.getenv("ADMIN_USERNAMES", "")
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def is_admin_user(user) -> bool:
    if not user:
        return False
    return bool(getattr(user, "is_admin", False)) or (user.username or "").strip().lower() in get_admin_usernames()


def resolve_token_user(credentials: HTTPAuthorizationCredentials, db):
    try:
        payload = decode_access_token(credentials.credentials)
        user = get_user_by_id(db, int(payload["sub"]))
        if not user:
            raise ValueError("用户不存在")
        return user
    except (ValueError, KeyError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录已失效，请重新登录")


async def require_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    db=Depends(get_db),
):
    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录")
    user = resolve_token_user(credentials, db)
    active_llm_config = get_user_active_llm_runtime_config(db, user.id)
    context_token = set_llm_call_context(user_id=user.id)
    token = set_runtime_llm_config(active_llm_config) if active_llm_config else None
    try:
        yield user
    finally:
        if token is not None:
            reset_runtime_llm_config(token)
        reset_llm_call_context(context_token)


async def get_optional_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    db=Depends(get_db),
):
    if not credentials:
        yield None
        return
    if credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证格式无效")
    user = resolve_token_user(credentials, db)
    active_llm_config = get_user_active_llm_runtime_config(db, user.id)
    context_token = set_llm_call_context(user_id=user.id)
    token = set_runtime_llm_config(active_llm_config) if active_llm_config else None
    try:
        yield user
    finally:
        if token is not None:
            reset_runtime_llm_config(token)
        reset_llm_call_context(context_token)


def require_admin_user(current_user=Depends(require_current_user)):
    if not is_admin_user(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="仅管理员可执行此操作",
        )
    return current_user
