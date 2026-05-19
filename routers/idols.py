import psycopg2
from fastapi import APIRouter, HTTPException, Depends

from models.schemas import IdolRequest, MemberRequest
from services.auth import get_current_user, require_admin
from services.db import get_conn

router = APIRouter()


@router.get("/idols", dependencies=[Depends(get_current_user)])
async def list_idols(user: dict = Depends(get_current_user)):
    conn = get_conn()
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


@router.post("/admin/idols", dependencies=[Depends(require_admin)])
async def add_idol(req: IdolRequest):
    conn = get_conn()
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


@router.delete("/admin/idols/{idol_name}", dependencies=[Depends(require_admin)])
async def delete_idol(idol_name: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM photocard WHERE idol = %s", (idol_name,))
    cur.execute("DELETE FROM idols WHERE name = %s", (idol_name,))
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "success"}


@router.post("/admin/idols/{idol_name}/members", dependencies=[Depends(require_admin)])
async def add_member(idol_name: str, req: MemberRequest):
    conn = get_conn()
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


@router.delete("/admin/idols/{idol_name}/members/{member_name}", dependencies=[Depends(require_admin)])
async def delete_member(idol_name: str, member_name: str):
    conn = get_conn()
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
