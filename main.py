import os
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded

from services.db import get_conn
from routers import auth, idols, cards, collection

if not os.environ.get("SECRET_KEY"):
    raise ValueError("SECRET_KEY environment variable must be set")

if not os.environ.get("ADMIN_PASSWORD"):
    raise ValueError("ADMIN_PASSWORD environment variable must be set")

app = FastAPI()

limiter = Limiter(key_func=get_remote_address)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

_allowed_origins = os.environ.get("ALLOWED_ORIGINS", "http://localhost:8000").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)

app.include_router(auth.router)
app.include_router(idols.router)
app.include_router(cards.router)
app.include_router(collection.router)


@app.on_event("startup")
def startup_event():
    conn = get_conn()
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
