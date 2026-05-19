import base64
import hashlib
import io
import logging
import psycopg2
from typing import Optional
from fastapi import APIRouter, HTTPException, Depends, UploadFile, File, Form
from PIL import Image
from celery.result import AsyncResult

from models.schemas import MemberUpdateRequest, BulkMemberUpdateRequest
from services.auth import get_current_user, require_admin
from services.db import get_conn
from celery_worker import process_photocard_task, celery_app

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_FILE_SIZE = 10 * 1024 * 1024


@router.get("/admin/cards", dependencies=[Depends(require_admin)])
async def get_cards():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, idol, member_name, image_url FROM photocard ORDER BY id DESC")
    cards = [{"id": r[0], "idol": r[1], "member": r[2], "image": r[3]} for r in cur.fetchall()]
    cur.close()
    conn.close()
    return cards


# bulk_member는 반드시 {card_id} 라우트보다 먼저 등록해야 FastAPI가 올바르게 라우팅함
@router.put("/admin/cards/bulk_member", dependencies=[Depends(require_admin)])
async def bulk_update_member(req: BulkMemberUpdateRequest):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE photocard SET member_name = %s WHERE id = ANY(%s)",
        (req.member_name, req.card_ids)
    )
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "success", "updated": len(req.card_ids)}


@router.put("/admin/cards/{card_id}", dependencies=[Depends(require_admin)])
async def update_member(card_id: int, req: MemberUpdateRequest):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("UPDATE photocard SET member_name = %s WHERE id = %s", (req.member_name, card_id))
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "success"}


@router.delete("/admin/cards/{card_id}", dependencies=[Depends(require_admin)])
async def delete_card(card_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM photocard WHERE id = %s", (card_id,))
    conn.commit()
    cur.close()
    conn.close()
    return {"status": "success"}


@router.post("/admin/upload_card", dependencies=[Depends(require_admin)])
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

        conn = get_conn()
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


@router.post("/upload_card", dependencies=[Depends(get_current_user)])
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


@router.get("/status/{task_id}", dependencies=[Depends(get_current_user)])
async def get_status(task_id: str):
    task_result = AsyncResult(task_id, app=celery_app)
    if task_result.ready():
        return {"status": "완료", "result": task_result.result}
    return {"status": "분석 중"}
