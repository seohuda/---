from fastapi import APIRouter, Depends

from models.schemas import CollectRequest
from services.auth import get_current_user
from services.db import get_conn

router = APIRouter()


@router.get("/my_collection")
async def my_collection(user: dict = Depends(get_current_user)):
    user_id = user["user_id"]
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, idol, member_name, image_url FROM photocard ORDER BY id DESC")
    all_cards = [{"id": r[0], "idol": r[1], "member": r[2], "image": r[3]} for r in cur.fetchall()]
    cur.execute("SELECT photocard_id FROM user_collection WHERE user_id = %s", (user_id,))
    collected_ids = [r[0] for r in cur.fetchall()]
    cur.close()
    conn.close()
    return {"cards": all_cards, "collected_ids": collected_ids}


@router.post("/collect")
async def collect_card(req: CollectRequest, user: dict = Depends(get_current_user)):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO user_collection (user_id, photocard_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (user["user_id"], req.photocard_id)
    )
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "success"}
