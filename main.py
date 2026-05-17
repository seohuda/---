import os
import base64
import psycopg2
import io
import re
import logging
import hashlib
from datetime import datetime, timedelta, timezone
from typing import Optional
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from fastapi.middleware.cors import CORSMiddleware
from jose import JWTError, jwt
from passlib.context import CryptContext
from PIL import Image
from slowapi import Limiter
from slowapi.util import get_remote_address

from celery_worker import process_photocard_task, celery_app
from celery.result import AsyncResult

logger = logging.getLogger(__name__)

app = FastAPI()
limiter = Limiter(key_func=get_remote_address)
app.state.limiter = limiter

_allowed_origins = os.environ.get("ALLOWED_ORIGINS", "http://localhost:8000").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)

DATABASE_URL = os.environ.get("DATABASE_URL")
ADMIN_USER = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASS = os.environ.get("ADMIN_PASSWORD")
SECRET_KEY = os.environ.get("SECRET_KEY")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30
MAX_FILE_SIZE = 10 * 1024 * 1024

if not SECRET_KEY:
    raise ValueError("SECRET_KEY environment variable must be set")

if not ADMIN_PASS:
    raise ValueError("ADMIN_PASSWORD environment variable must be set")

pwd_context = None
security = HTTPBearer()
ADMIN_PASSWORD_HASH = None

def get_pwd_context():
    global pwd_context
    if pwd_context is None:
        pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
    return pwd_context

def get_admin_password_hash():
    global ADMIN_PASSWORD_HASH
    if ADMIN_PASSWORD_HASH is None:
        ADMIN_PASSWORD_HASH = hash_password(ADMIN_PASS)
    return ADMIN_PASSWORD_HASH


def hash_password(pw: str) -> str:
    return hashlib.sha256(pw.encode()).hexdigest()


def verify_password(pw: str, hashed: str) -> bool:
    return hashlib.sha256(pw.encode()).hexdigest() == hashed


def create_access_token(data: dict) -> str:
    payload = data.copy()
    payload["exp"] = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")


def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)) -> dict:
    return decode_token(credentials.credentials)


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="관리자 권한이 필요합니다.")
    return user


class LoginRequest(BaseModel):
    username: str
    password: str


class RegisterRequest(BaseModel):
    username: str
    password: str = Field(..., min_length=1)
    password_confirm: str
    nickname: str


class MemberUpdateRequest(BaseModel):
    member_name: str


class CollectRequest(BaseModel):
    photocard_id: int


class BulkMemberUpdateRequest(BaseModel):
    card_ids: list[int]
    member_name: str


class IdolRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)

    @staticmethod
    def validate_name(v):
        if not re.match(r'^[\w\s\-\(\)가-힣]+$', v):
            raise ValueError('이름에 유효하지 않은 문자가 포함되어 있습니다.')
        return v


class MemberRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)

    @staticmethod
    def validate_name(v):
        if not re.match(r'^[\w\s\-\(\)가-힣]+$', v):
            raise ValueError('이름에 유효하지 않은 문자가 포함되어 있습니다.')
        return v


@app.on_event("startup")
def startup_event():
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS photocard (
            id SERIAL PRIMARY KEY,
            idol VARCHAR(50),
            member_name VARCHAR(50) DEFAULT '미분류',
            image_url TEXT,
            image_hash VARCHAR(64) UNIQUE,
            feature_vector vector(512)
        );
        CREATE TABLE IF NOT EXISTS users (
            id SERIAL PRIMARY KEY,
            username VARCHAR(50) UNIQUE,
            password VARCHAR(255),
            nickname VARCHAR(50)
        );
        CREATE TABLE IF NOT EXISTS user_collection (
            user_id INT,
            photocard_id INT,
            UNIQUE(user_id, photocard_id)
        );
        CREATE TABLE IF NOT EXISTS idols (
            id SERIAL PRIMARY KEY,
            name VARCHAR(50) UNIQUE NOT NULL
        );
        CREATE TABLE IF NOT EXISTS idol_members (
            id SERIAL PRIMARY KEY,
            idol_id INT REFERENCES idols(id) ON DELETE CASCADE,
            name VARCHAR(50) NOT NULL,
            UNIQUE(idol_id, name)
        );
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS photocard_vector_idx
        ON photocard USING ivfflat (feature_vector vector_cosine_ops)
        WITH (lists = 100);
    """)
    cur.execute("ALTER TABLE photocard DROP CONSTRAINT IF EXISTS photocard_image_url_key;")
    cur.execute("ALTER TABLE photocard ADD COLUMN IF NOT EXISTS image_hash VARCHAR(64) UNIQUE;")

    conn.commit()
    cur.close()
    conn.close()


@app.get("/", response_class=HTMLResponse)
async def serve_ui():
    with open("index.html", "r", encoding="utf-8") as f:
        return f.read()


@app.get("/idols", dependencies=[Depends(get_current_user)])
async def list_idols(user: dict = Depends(get_current_user)):
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute("SELECT id, name FROM idols ORDER BY name")
    idols = cur.fetchall()
    result = []
    for idol_id, idol_name in idols:
        cur.execute("SELECT name FROM idol_members WHERE idol_id = %s ORDER BY name", (idol_id,))
        members = [r[0] for r in cur.fetchall()]
        result.append({"name": idol_name, "members": members})
    cur.close()
    conn.close()
    return result


@app.post("/admin/idols", dependencies=[Depends(require_admin)])
async def add_idol(req: IdolRequest):
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    try:
        cur.execute("INSERT INTO idols (name) VALUES (%s)", (req.name,))
        conn.commit()
        return {"status": "success"}
    except psycopg2.IntegrityError:
        raise HTTPException(status_code=400, detail="이미 존재하는 아이돌입니다.")
    finally:
        cur.close()
        conn.close()


@app.delete("/admin/idols/{idol_name}", dependencies=[Depends(require_admin)])
async def delete_idol(idol_name: str):
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute("DELETE FROM photocard WHERE idol = %s", (idol_name,))
    cur.execute("DELETE FROM idols WHERE name = %s", (idol_name,))
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "success"}


@app.post("/admin/idols/{idol_name}/members", dependencies=[Depends(require_admin)])
async def add_member(idol_name: str, req: MemberRequest):
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute("SELECT id FROM idols WHERE name = %s", (idol_name,))
    idol = cur.fetchone()
    if not idol:
        cur.close()
        conn.close()
        raise HTTPException(status_code=404, detail="아이돌을 찾을 수 없습니다.")
    try:
        cur.execute("INSERT INTO idol_members (idol_id, name) VALUES (%s, %s)", (idol[0], req.name))
        conn.commit()
        return {"status": "success"}
    except psycopg2.IntegrityError:
        raise HTTPException(status_code=400, detail="이미 존재하는 멤버입니다.")
    finally:
        cur.close()
        conn.close()


@app.delete("/admin/idols/{idol_name}/members/{member_name}", dependencies=[Depends(require_admin)])
async def delete_member(idol_name: str, member_name: str):
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute("""
        DELETE FROM idol_members
        WHERE idol_id = (SELECT id FROM idols WHERE name = %s)
        AND name = %s
    """, (idol_name, member_name))
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "success"}


@app.post("/login")
@limiter.limit("5/minute")
async def login(request: Request, req: LoginRequest):
    admin_hash = get_admin_password_hash()
    if req.username == ADMIN_USER and admin_hash and verify_password(req.password, admin_hash):
        token = create_access_token({"sub": req.username, "role": "admin", "user_id": 0, "nickname": "관리자"})
        return {"status": "success", "access_token": token, "token_type": "bearer",
                "user_id": 0, "nickname": "관리자", "role": "admin"}

    conn = psycopg2.connect(DATABASE_URL)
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


@app.post("/register")
@limiter.limit("30/minute")
async def register(request: Request, req: RegisterRequest):
    if req.password != req.password_confirm:
        raise HTTPException(status_code=400, detail="비밀번호가 일치하지 않습니다.")
    conn = psycopg2.connect(DATABASE_URL)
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


@app.get("/admin/cards", dependencies=[Depends(require_admin)])
async def get_cards():
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute("SELECT id, idol, member_name, image_url FROM photocard ORDER BY id DESC")
    cards = [{"id": r[0], "idol": r[1], "member": r[2], "image": r[3]} for r in cur.fetchall()]
    cur.close()
    conn.close()
    return cards


# bulk_member는 반드시 {card_id} 라우트보다 먼저 등록해야 FastAPI가 올바르게 라우팅함
@app.put("/admin/cards/bulk_member", dependencies=[Depends(require_admin)])
async def bulk_update_member(req: BulkMemberUpdateRequest):
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute(
        "UPDATE photocard SET member_name = %s WHERE id = ANY(%s)",
        (req.member_name, req.card_ids)
    )
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "success", "updated": len(req.card_ids)}


@app.put("/admin/cards/{card_id}", dependencies=[Depends(require_admin)])
async def update_member(card_id: int, req: MemberUpdateRequest):
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute("UPDATE photocard SET member_name = %s WHERE id = %s", (req.member_name, card_id))
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "success"}


@app.delete("/admin/cards/{card_id}", dependencies=[Depends(require_admin)])
async def delete_card(card_id: int):
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute("DELETE FROM photocard WHERE id = %s", (card_id,))
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "success"}


@app.post("/admin/upload_card", dependencies=[Depends(require_admin)])
async def admin_upload_card(
    file: UploadFile = File(...),
    idol: str = Form(...),
    member_name: str = Form("미분류"),
):
    try:
        image_bytes = await file.read()

        if len(image_bytes) > MAX_FILE_SIZE:
            raise HTTPException(status_code=413, detail="파일 크기가 너무 큽니다 (최대 10MB)")

        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")

        from celery_worker import model as clip_model
        vector = clip_model.encode(img).flatten().tolist()
        vec_str = '[' + ','.join(map(str, vector)) + ']'

        image_hash = hashlib.md5(image_bytes).hexdigest()

        ext = (file.filename or "img.jpg").rsplit(".", 1)[-1].lower()
        mime = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}"
        b64 = base64.b64encode(image_bytes).decode()
        data_url = f"data:{mime};base64,{b64}"

        conn = psycopg2.connect(DATABASE_URL)
        cur = conn.cursor()
        try:
            cur.execute(
                "INSERT INTO photocard (idol, member_name, image_url, image_hash, feature_vector) VALUES (%s, %s, %s, %s, %s::vector)",
                (idol, member_name, data_url, image_hash, vec_str)
            )
            conn.commit()
            return {"status": "success", "message": "포카가 등록되었습니다."}
        except psycopg2.IntegrityError:
            raise HTTPException(status_code=400, detail="이미 등록된 이미지입니다.")
        except Exception as e:
            logger.error(f"Photocard insert error: {str(e)}")
            raise HTTPException(status_code=500, detail=f"DB 오류: {str(e)}")
        finally:
            cur.close()
            conn.close()
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Image upload error: {str(e)}")
        raise HTTPException(status_code=500, detail="이미지 처리 중 오류가 발생했습니다.")


@app.get("/my_collection")
async def my_collection(user: dict = Depends(get_current_user)):
    user_id = user["user_id"]
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute("SELECT id, idol, member_name, image_url FROM photocard ORDER BY id DESC")
    all_cards = [{"id": r[0], "idol": r[1], "member": r[2], "image": r[3]} for r in cur.fetchall()]
    cur.execute("SELECT photocard_id FROM user_collection WHERE user_id = %s", (user_id,))
    collected_ids = [r[0] for r in cur.fetchall()]
    cur.close()
    conn.close()
    return {"cards": all_cards, "collected_ids": collected_ids}


@app.post("/collect")
async def collect_card(req: CollectRequest, user: dict = Depends(get_current_user)):
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO user_collection (user_id, photocard_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (user["user_id"], req.photocard_id)
    )
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "success"}


@app.post("/upload_card", dependencies=[Depends(get_current_user)])
async def upload_card(file: UploadFile = File(...), idol: Optional[str] = Form(None)):
    try:
        image_bytes = await file.read()

        if len(image_bytes) > MAX_FILE_SIZE:
            raise HTTPException(status_code=413, detail="파일 크기가 너무 큽니다 (최대 10MB)")

        encoded_image = base64.b64encode(image_bytes).decode('utf-8')
        task = process_photocard_task.delay(encoded_image, idol)
        return {"task_id": task.id}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Card upload error: {str(e)}")
        raise HTTPException(status_code=500, detail="파일 처리 중 오류가 발생했습니다.")


@app.get("/status/{task_id}", dependencies=[Depends(get_current_user)])
async def get_status(task_id: str):
    task_result = AsyncResult(task_id, app=celery_app)
    if task_result.ready():
        return {"status": "완료", "result": task_result.result}
    return {"status": "분석 중"}
