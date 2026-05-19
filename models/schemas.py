import re
from pydantic import BaseModel, Field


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
