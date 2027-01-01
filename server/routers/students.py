"""学生名册（固定学生）管理路由。"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..auth import require_password_changed
from ..scoping import creator_filter_for, current_username
from ..db import (
    get_student_by_id, import_students_csv, list_student_class_names, list_students,
    upsert_student, delete_student, delete_students_batch, rename_student_class,
    rename_student_id, set_student_memberships, list_student_memberships,
    set_student_password, clear_student_password, batch_init_student_passwords,
    list_student_login_logs,
)
from ..db.crud import set_student_grade, set_students_grade
from ..db.aio import run_db
from ..db.crud import list_group_names_for_teacher, list_own_student_class_names

router = APIRouter(prefix="/api/students", tags=["学生名册"])


def _assigned_class_names(current_user: dict) -> list[str]:
    """teacher → 本人所分配班级（device_groups）名列表；admin/其他 → 空列表。

    班级分配给教师后，该班学生对其可见（哪怕是 admin/其他教师创建的）。
    """
    if str(current_user.get("role") or "") != "teacher":
        return []
    user_id = current_user.get("user_id")
    if user_id is None:
        return []
    try:
        return list_group_names_for_teacher(int(user_id))
    except Exception:
        return []


def _student_visible_to(row: dict, own: str, assigned: list[str]) -> bool:
    """教师可见性：自己创建的 OR 主班/附加班命中已分配班级。"""
    if str(row.get("created_by") or "") == own:
        return True
    if not assigned:
        return False
    aset = set(assigned)
    if str(row.get("class_name") or "") in aset:
        return True
    return any(str(c or "") in aset for c in (row.get("extra_classes") or []))


def _public_student(row: dict) -> dict:
    """剥离密码哈希等敏感字段，补充 ``has_password`` 派生字段。

    保留 ``extra_classes`` 列表（CRUD 已挂上），前端凭它显示"附加班"标签 / 编辑。
    """
    d = dict(row or {})
    has_pwd = bool(str(d.pop("password_hash", "") or ""))
    d.pop("password_set_at", None)
    d.pop("account_uid", None)
    d.pop("auth_version", None)
    d["has_password"] = has_pwd
    d["must_change_password"] = bool(d.get("must_change_password") or 0)
    if "extra_classes" not in d or d["extra_classes"] is None:
        d["extra_classes"] = []
    return d

try:  # pragma: no cover
    import multipart  # type: ignore

    _HAS_MULTIPART = True
except Exception:  # pragma: no cover
    _HAS_MULTIPART = False


class StudentUpsertRequest(BaseModel):
    student_id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=100)
    class_name: str = Field("", max_length=100)
    status: str = Field("active", max_length=16)
    # "skip"：学号已存在时不修改，返回 created=False + 已有学生（前端据此询问用户是否覆盖）
    on_conflict: str = Field("overwrite", max_length=16)
    # 年级编码：0=未设置，1-6 小学，7-9 初中，10-12 高中，13-16 大学；None=不修改
    grade: Optional[int] = Field(None, ge=0, le=16)


class SetGradeRequest(BaseModel):
    student_ids: list[str] = Field(default_factory=list)
    class_name: str = ""
    grade: int = Field(..., ge=0, le=16)


class DeleteStudentsRequest(BaseModel):
    student_ids: list[str] = Field(..., min_length=1)


class RenameClassRequest(BaseModel):
    old_class: str = Field(..., min_length=1, max_length=100)
    new_class: str = Field(..., min_length=1, max_length=100)


class SetMembershipsRequest(BaseModel):
    """附加班整体替换语义：传啥就是啥（去重、去空、去掉与主班同名的项）。"""
    extra_classes: list[str] = Field(default_factory=list)


class RenameStudentIdRequest(BaseModel):
    """改学号：把学生主键迁到一个新的字面，并把所有引用一起迁过去。"""
    new_student_id: str = Field(..., min_length=1, max_length=64)


class SetPasswordRequest(BaseModel):
    password: str = Field(..., min_length=4, max_length=128)
    must_change: bool = True


class BatchInitPasswordRequest(BaseModel):
    class_name: str = Field("", max_length=100)
    student_ids: list[str] = []
    mode: str = Field("random", max_length=16)
    # 默认保留旧行为：要求学生首登改密；前端"提示改密"勾选传 True、不勾传 False
    must_change: bool = True


@router.get("")
async def list_students_api(
    class_name: str = Query("", max_length=100),
    status: str = Query("", max_length=16),
    limit: int = Query(1000, ge=1, le=5000),
    with_balance: bool = Query(False),
    currency: str = Query("default", max_length=32),
    current_user: dict = Depends(require_password_changed),
):
    """教师看「自己导入/创建的 + 已分配班级的」学生; admin 看全部。

    ``with_balance=true`` 时,每行附带指定 ``currency`` 的积分余额, 给合并后的
    "学生管理"页一次性拿齐学生 + 余额, 减少前端 N+1。
    """
    def _work():
        return list_students(
            class_name=class_name,
            status=status,
            limit=limit,
            created_by=creator_filter_for(current_user),
            visible_classes=_assigned_class_names(current_user),
            with_balance=bool(with_balance),
            currency=currency,
        )

    rows = await run_db(_work)
    return {"ok": True, "students": [_public_student(r) for r in rows]}


@router.get("/classes")
async def list_student_classes_api(
    limit: int = Query(2000, ge=1, le=5000),
    current_user: dict = Depends(require_password_changed),
):
    """返回班级名列表（用于前端筛选/填充）。

    admin 全量；teacher 只看「已分配班级 ∪ 自己学生所在班级」，
    避免全校班级名单泄露给未分配教师。
    """
    def _work():
        classes = list_student_class_names(limit=int(limit))
        own = creator_filter_for(current_user)
        if own is not None:
            allowed = set(_assigned_class_names(current_user))
            allowed.update(list_own_student_class_names(own))
            classes = [c for c in classes if c in allowed]
        return classes

    classes = await run_db(_work)
    return {"ok": True, "classes": classes}


@router.get("/login-logs")
async def list_student_login_logs_api(
    student_id: str = Query("", max_length=64),
    class_name: str = Query("", max_length=100),
    limit: int = Query(500, ge=1, le=5000),
    current_user: dict = Depends(require_password_changed),
):
    """学生门户(/hw)登录记录。教师只看自己创建学生的记录; admin 看全部。

    可选 ``student_id`` / ``class_name`` 过滤，按登录时间倒序返回。
    """
    logs = list_student_login_logs(
        student_id=student_id,
        class_name=class_name,
        limit=int(limit),
        created_by=creator_filter_for(current_user),
    )
    return {"ok": True, "logs": logs}


@router.get("/{student_id}")
async def get_student_api(student_id: str, current_user: dict = Depends(require_password_changed)):
    row = get_student_by_id(student_id)
    if row is None:
        raise HTTPException(status_code=404, detail="student not found")
    # 教师可见：自己创建的 OR 已分配班级的学生（主班/附加班）；越权一律 404 防探测
    own = creator_filter_for(current_user)
    if own is not None:
        d = dict(row)
        if "extra_classes" not in d or d.get("extra_classes") is None:
            try:
                d["extra_classes"] = list_student_memberships(student_id)
            except Exception:
                d["extra_classes"] = []
        if not _student_visible_to(d, own, _assigned_class_names(current_user)):
            raise HTTPException(status_code=404, detail="student not found")
    return {"ok": True, "student": _public_student(row)}


@router.post("")
async def upsert_student_api(req: StudentUpsertRequest, current_user: dict = Depends(require_password_changed)):
    """教师创建的学生归属自己; 教师不能编辑别人的学生 (走 created_by 校验)。

    ``on_conflict="skip"``：学号已存在时不写入,响应 ``created=False`` 并带回
    已有学生（含姓名/班级）——前端用于"已存在,是否覆盖?"确认;默认 overwrite
    保持旧行为（编辑学生场景直接覆盖）。
    """
    actor = current_username(current_user)
    own = creator_filter_for(current_user)
    existing = get_student_by_id(req.student_id)
    # 若该学生已存在且属于别人, 拒绝
    if own is not None and existing is not None and str(existing.get("created_by") or "") != own:
        raise HTTPException(status_code=403, detail="该学号已被其他用户创建, 不能修改")
    if existing is not None and req.on_conflict == "skip":
        return {"ok": True, "created": False, "student": _public_student(existing)}
    try:
        row = upsert_student(
            student_id=req.student_id,
            name=req.name,
            class_name=req.class_name,
            status=req.status,
            created_by=actor,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if req.grade is not None:
        try:
            await run_db(set_student_grade, req.student_id, req.grade)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        row = get_student_by_id(req.student_id) or row
    return {"ok": True, "created": existing is None, "student": _public_student(row)}


@router.post("/grade/batch")
async def set_grade_batch_api(req: SetGradeRequest,
                              current_user: dict = Depends(require_password_changed)):
    """批量设置学生年级（按选中学生或按班级）。教师仅能改可见学生。"""
    own = creator_filter_for(current_user)
    assigned = _assigned_class_names(current_user)
    target_ids = {str(s) for s in (req.student_ids or []) if str(s or "").strip()}

    def _work():
        rows = list_students(limit=5000)
        ids = []
        for row in rows:
            if own is not None and not _student_visible_to(row, own, assigned):
                continue
            if target_ids:
                if row.get("student_id") in target_ids:
                    ids.append(row["student_id"])
            elif req.class_name:
                classes = [row.get("class_name")] + list(row.get("extra_classes") or [])
                if req.class_name in classes:
                    ids.append(row["student_id"])
        if not ids:
            return 0
        return set_students_grade(ids, req.grade)

    count = await run_db(_work)
    return {"ok": True, "updated": count}


@router.delete("/{student_id}")
async def delete_student_api(student_id: str, current_user: dict = Depends(require_password_changed)):
    """删除单个学生。教师只能删除自己创建的。"""
    try:
        found = delete_student(student_id=student_id, created_by=creator_filter_for(current_user))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not found:
        raise HTTPException(status_code=404, detail="student not found")
    return {"ok": True}


@router.post("/delete")
async def delete_students_api(req: DeleteStudentsRequest, current_user: dict = Depends(require_password_changed)):
    """批量删除学生。教师只能删除自己创建的;未匹配的静默跳过。"""
    try:
        count = delete_students_batch(
            student_ids=req.student_ids,
            created_by=creator_filter_for(current_user),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "deleted_count": count}


@router.post("/rename-class")
async def rename_student_class_api(req: RenameClassRequest, current_user: dict = Depends(require_password_changed)):
    """将某班级下所有学生批量改为新班级名 (教师范围内, 不影响别的老师的学生)。"""
    try:
        count = rename_student_class(
            old_class=req.old_class,
            new_class=req.new_class,
            created_by=creator_filter_for(current_user),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "updated_count": count}


@router.put("/{student_id}/memberships")
async def set_student_memberships_api(
    student_id: str,
    req: SetMembershipsRequest,
    current_user: dict = Depends(require_password_changed),
):
    """整体替换学生的"附加班"列表（去重、忽略主班、忽略空串）。

    主班仍然由 ``POST /api/students`` 的 ``class_name`` 字段控制，本接口只动
    ``student_class_memberships``。教师只能改自己创建的学生（CRUD 内部已校验，
    越权时静默返回当前持久化列表）。
    """
    _assert_student_owned(student_id, current_user)
    try:
        final = set_student_memberships(
            student_id=student_id,
            extra_classes=list(req.extra_classes or []),
            created_by=creator_filter_for(current_user),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "extra_classes": final}


@router.get("/{student_id}/memberships")
async def get_student_memberships_api(
    student_id: str,
    current_user: dict = Depends(require_password_changed),
):
    """返回学生当前的附加班列表。"""
    _assert_student_owned(student_id, current_user)
    return {"ok": True, "extra_classes": list_student_memberships(student_id)}


@router.post("/{student_id}/rename")
async def rename_student_id_api(
    student_id: str,
    req: RenameStudentIdRequest,
    current_user: dict = Depends(require_password_changed),
):
    """把学号 ``student_id`` 改为 ``new_student_id``。

    学号是主键，所有引用学生的表（积分、宠物、商城、签到、作业、座位礼物等）都
    会在一个事务里同步迁过去。教师只能改自己创建的学生。
    """
    _assert_student_owned(student_id, current_user)
    new_sid = (req.new_student_id or "").strip()
    if not new_sid:
        raise HTTPException(status_code=400, detail="新学号不能为空")
    try:
        ok = rename_student_id(
            old_student_id=student_id,
            new_student_id=new_sid,
            created_by=creator_filter_for(current_user),
        )
    except ValueError as e:
        # student not found / 新学号已被占用
        msg = str(e)
        if msg == "student not found":
            raise HTTPException(status_code=404, detail=msg)
        raise HTTPException(status_code=400, detail=msg)
    if not ok:
        raise HTTPException(status_code=400, detail="新旧学号相同")
    return {"ok": True, "student_id": new_sid}


# ===== 课后作业门户登录密码 =====

def _assert_student_owned(student_id: str, current_user: dict) -> dict:
    row = get_student_by_id(student_id)
    if row is None:
        raise HTTPException(status_code=404, detail="student not found")
    own = creator_filter_for(current_user)
    if own is not None and str(row.get("created_by") or "") != own:
        raise HTTPException(status_code=404, detail="student not found")
    return row


@router.post("/password/batch-init")
async def batch_init_passwords_api(
    req: BatchInitPasswordRequest,
    current_user: dict = Depends(require_password_changed),
):
    """批量初始化学生课后作业登录密码，返回明文供教师分发（仅此一次可见）。"""
    mode = req.mode if req.mode in ("random", "student_id", "last6") else "random"
    results = batch_init_student_passwords(
        student_ids=req.student_ids or None,
        class_name=req.class_name,
        mode=mode,
        must_change_password=bool(req.must_change),
        created_by=creator_filter_for(current_user),
    )
    return {"ok": True, "count": len(results), "results": results}


@router.post("/{student_id}/password")
async def set_student_password_api(
    student_id: str,
    req: SetPasswordRequest,
    current_user: dict = Depends(require_password_changed),
):
    """为单个学生设置 / 重置课后作业登录密码。教师只能操作自己创建的学生。"""
    _assert_student_owned(student_id, current_user)
    try:
        ok = set_student_password(
            student_id=student_id,
            password=req.password,
            must_change=req.must_change,
            created_by=creator_filter_for(current_user),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail="student not found")
    return {"ok": True}


@router.post("/{student_id}/password/clear")
async def clear_student_password_api(
    student_id: str,
    current_user: dict = Depends(require_password_changed),
):
    """清除学生密码，回退到"密码 == 学号"。"""
    _assert_student_owned(student_id, current_user)
    try:
        ok = clear_student_password(
            student_id=student_id,
            created_by=creator_filter_for(current_user),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail="student not found")
    return {"ok": True}


if _HAS_MULTIPART:
    from fastapi import File, Form, UploadFile

    @router.post("/import")
    async def import_students_api(
        file: UploadFile = File(...),
        conflict: str = Form("skip"),
        update_name: bool = Form(True),
        update_class: bool = Form(True),
        update_status: bool = Form(True),
        current_user: dict = Depends(require_password_changed),
    ):
        """
        导入学生 CSV（P0）。

        表头建议：student_id,name,class_name,status（也兼容中文表头）

        重复学号策略（用户可选）：

        - ``conflict=skip``（默认）：已存在的学生跳过不动；
        - ``conflict=overwrite``：覆盖更新，且仅更新勾选字段
          （``update_name`` / ``update_class`` / ``update_status``）。

        教师 import 别人创建的学号一律计为失败行；admin 可覆盖任意学生。
        """
        actor = str(current_user.get("sub") or "")
        raw = await file.read()
        try:
            res = import_students_csv(
                content_bytes=raw,
                source_filename=str(file.filename or ""),
                imported_by=actor,
                conflict=conflict if conflict in ("skip", "overwrite") else "skip",
                update_name=bool(update_name),
                update_class=bool(update_class),
                update_status=bool(update_status),
                allow_cross_owner=str(current_user.get("role") or "") == "admin",
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True, **res}
