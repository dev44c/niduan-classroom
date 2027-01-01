"""学生认证路由（用于 BYOD 点名固定学生登录）。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from ..db import get_student_by_id
from ..student_auth import create_student_access_token

router = APIRouter(prefix="/api/student/auth", tags=["学生认证"])


class StudentLoginRequest(BaseModel):
    student_id: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=256)


class StudentLoginResponse(BaseModel):
    ok: bool = True
    token: str
    student_id: str
    name: str = ""
    class_name: str = ""


@router.post("/login", response_model=StudentLoginResponse)
async def login(req: StudentLoginRequest):
    """
    学生登录（最小可用）。

    Request 示例：
    {"student_id":"20260001","password":"20260001"}

    Response 示例：
    {"ok":true,"token":"...","student_id":"20260001","name":"张三","class_name":"高一(1)班"}
    """
    student_id = str(req.student_id or "").strip()
    password = str(req.password or "")

    student = get_student_by_id(student_id)
    if student is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="学号或密码错误",
        )
    if str(student.get("status") or "") != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="学生账号已停用",
        )

    # P0：最小可用密码规则。后续可演进为导入/重置密码等机制。
    if password != student_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="学号或密码错误",
        )

    token = create_student_access_token(student_id)
    return StudentLoginResponse(
        token=token,
        student_id=student_id,
        name=str(student.get("name") or ""),
        class_name=str(student.get("class_name") or ""),
    )

