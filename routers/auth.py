import os
import logging
import psycopg2
from fastapi import APIRouter, HTTPException, Request
from slowapi import Limiter
from slowapi.util import get_remote_address

from models.schemas import LoginRequest, RegisterRequest
from services.auth import hash_password, verify_password, create_access_token, get_admin_password_hash
from services.db import get_conn

logger = logging.getLogger(__name__)
router = APIRouter()
limiter = Limiter(key_func=get_remote_address)

ADMIN_USER = os.environ.get("ADMIN_USERNAME", "admin")


@router.post("/login")
@limiter.limit("5/minute")
async def login(request: Request, req: LoginRequest):
    admin_hash = get_admin_password_hash()
    if req.username == ADMIN_USER and admin_hash and verify_password(req.password, admin_hash):
        token = create_access_token({"sub": req.username, "role": "admin", "user_id": 0, "nickname": "관리자"})
        return {"status": "success", "access_token": token, "token_type": "bearer",
                "user_id": 0, "nickname": "관리자", "role": "admin"}

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, nickname, password FROM users WHERE username = %s", (req.username,))
    user = cur.fetchone()
    cur.close()
    conn.close()

    if user and verify_password(req.password, user[2]):
        token = create_access_token({"sub": req.username, "role": "user", "user_id": user[0], "nickname": user[1]})
        return {"status": "success", "access_token": token, "token_type": "bearer",
                "user_id": user[0], "nickname": user[1], "role": "user"}

    raise HTTPException(status_code=401, detail="아이디 또는 비밀번호를 확인해주세요.")


@router.post("/register")
@limiter.limit("30/minute")
async def register(request: Request, req: RegisterRequest):
    if req.password != req.password_confirm:
        raise HTTPException(status_code=400, detail="비밀번호가 일치하지 않습니다.")
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO users (username, password, nickname) VALUES (%s, %s, %s)",
            (req.username, hash_password(req.password), req.nickname)
        )
        conn.commit()
        return {"status": "success"}
    except psycopg2.IntegrityError:
        raise HTTPException(status_code=400, detail="이미 존재하는 아이디입니다.")
    except Exception as e:
        logger.error(f"Registration error: {str(e)}")
        raise HTTPException(status_code=500, detail="회원가입 중 오류가 발생했습니다.")
    finally:
        cur.close()
        conn.close()
