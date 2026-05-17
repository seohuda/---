import os
import io
import base64
import psycopg2
from celery import Celery
from PIL import Image
from sentence_transformers import SentenceTransformer

REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379/0")
DATABASE_URL = os.environ.get("DATABASE_URL")

celery_app = Celery("worker", broker=REDIS_URL, backend=REDIS_URL)

print("AI 모델 로딩 중 (clip-ViT-B-32)...")
model = SentenceTransformer('clip-ViT-B-32')


def encode_image(img: Image.Image):
    return model.encode(img)


SIMILARITY_THRESHOLD = 0.75


@celery_app.task
def process_photocard_task(image_base64: str, target_idol: str = None):
    try:
        img_bytes = base64.b64decode(image_base64)
        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")

        vec = model.encode(img).flatten().tolist()
        vec_str = '[' + ','.join(map(str, vec)) + ']'

        conn = psycopg2.connect(DATABASE_URL)
        cur = conn.cursor()

        if target_idol and target_idol != "전체":
            cur.execute("""
                SELECT id, image_url, idol, member_name,
                       1 - (feature_vector <=> %s::vector) AS similarity
                FROM photocard
                WHERE idol = %s
                ORDER BY feature_vector <=> %s::vector
                LIMIT 1
            """, (vec_str, target_idol, vec_str))
        else:
            cur.execute("""
                SELECT id, image_url, idol, member_name,
                       1 - (feature_vector <=> %s::vector) AS similarity
                FROM photocard
                ORDER BY feature_vector <=> %s::vector
                LIMIT 1
            """, (vec_str, vec_str))

        row = cur.fetchone()
        cur.close()
        conn.close()

        if row is None:
            return {"status": "실패", "message": "등록된 포카가 없습니다."}

        card_id, image_url, idol, member_name, similarity = row
        print(f"[CLIP] 최고 유사도: {similarity:.3f} (아이돌: {idol}, 멤버: {member_name})")

        if similarity >= SIMILARITY_THRESHOLD:
            return {
                "status": "성공",
                "matched_card_id": card_id,
                "image_url": image_url,
                "idol": idol,
                "member_name": member_name,
                "similarity": round(float(similarity), 3),
            }

        return {"status": "실패", "message": "등록되지 않은 포카이거나 인식이 어렵습니다. 다시 찍어주세요!"}

    except Exception as e:
        print(f"에러 발생: {e}")
        return {"status": "에러", "message": "서버 분석 중 오류가 났습니다."}
