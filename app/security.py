# -*- coding: utf-8 -*-
"""安全与审计：登录、RBAC 权限校验、业务异常、审计日志、幂等控制。

本模块是"异常与审计"要求的落地：
- 重复提交 / 并发冲突 / 超时 / 越权 / 数据不存在 统一封装为 BusinessError；
- 关键操作写审计日志（成功与失败都记录）；
- 幂等键保证同一请求重复提交只生效一次。
"""
from __future__ import annotations

import hashlib
import os
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any

from . import config, db

# ---------------------------------------------------------------- 错误码
E_DUPLICATE = "DUPLICATE"        # 重复提交
E_CONFLICT = "CONFLICT"          # 并发冲突（乐观锁）
E_TIMEOUT = "TIMEOUT"            # 超时
E_PERMISSION = "PERMISSION"      # 越权
E_NOT_FOUND = "NOT_FOUND"        # 数据不存在
E_VALIDATION = "VALIDATION"      # 校验不通过
E_IDEMPOTENT = "IDEMPOTENT"      # 重复请求被幂等拦截
E_DEPENDENCY = "DEPENDENCY"      # 业务依赖不满足（如异常未处理不能结案）
E_SYSTEM = "SYSTEM"              # 系统异常


class BusinessError(Exception):
    """业务异常基类：界面层捕获后弹出明确提示。"""

    def __init__(self, code: str, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    def __str__(self) -> str:  # pragma: no cover - 展示用
        return f"[{self.code}] {self.message}" + (f"（{self.detail}）" if self.detail else "")


def duplicate(message: str, detail: str = "") -> BusinessError:
    return BusinessError(E_DUPLICATE, message, detail)


def conflict(message: str, detail: str = "") -> BusinessError:
    return BusinessError(E_CONFLICT, message, detail)


def timeout(message: str, detail: str = "") -> BusinessError:
    return BusinessError(E_TIMEOUT, message, detail)


def permission_denied(message: str, detail: str = "") -> BusinessError:
    return BusinessError(E_PERMISSION, message, detail)


def not_found(message: str, detail: str = "") -> BusinessError:
    return BusinessError(E_NOT_FOUND, message, detail)


def validation(message: str, detail: str = "") -> BusinessError:
    return BusinessError(E_VALIDATION, message, detail)


def dependency(message: str, detail: str = "") -> BusinessError:
    return BusinessError(E_DEPENDENCY, message, detail)


# ---------------------------------------------------------------- 密码
def hash_password(password: str, salt: str | None = None) -> str:
    """PBKDF2 哈希存储密码（演示级安全，避免明文落库）。"""
    salt = salt or os.urandom(8).hex()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                             salt.encode("ascii"), 120_000)
    return f"pbkdf2$120000${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt, digest = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 salt.encode("ascii"), int(iters))
        return dk.hex() == digest
    except Exception:
        return False


# ---------------------------------------------------------------- 会话
@dataclass
class UserSession:
    """当前登录用户上下文。"""

    user_id: int = 0
    username: str = ""
    real_name: str = ""
    role: str = ""
    tenant: str = "*"

    @property
    def display_name(self) -> str:
        return f"{self.real_name or self.username}({self.role})"

    @property
    def permissions(self) -> set[str]:
        return set(config.ROLE_PERMISSIONS.get(self.role, set()))

    @property
    def tenant_scope(self) -> str:
        scope = config.ROLE_TENANT_SCOPE.get(self.role, "*")
        if scope == "own":
            return self.tenant
        return "*"

    def can(self, perm: str) -> bool:
        return perm in self.permissions

    def can_access_tenant(self, tenant: str | None) -> bool:
        scope = self.tenant_scope
        return scope == "*" or (tenant is not None and tenant == scope)


_session = UserSession()
_session_lock = threading.RLock()


def get_session() -> UserSession:
    with _session_lock:
        return _session


def set_session(user: UserSession | None) -> None:
    global _session
    with _session_lock:
        _session = user or UserSession()


def login(username: str, password: str) -> UserSession:
    """登录并写入审计日志。"""
    row = db.query_one("SELECT * FROM app_user WHERE username=? AND enabled=1",
                       (username.strip(),))
    if row is None:
        audit("登录", "app_user", 0, f"用户不存在或已停用: {username}", result="失败")
        raise permission_denied("登录失败：用户名或密码错误")
    if not verify_password(password, row["password"]):
        audit("登录", "app_user", row["id"], f"密码错误: {username}", result="失败")
        raise permission_denied("登录失败：用户名或密码错误")
    session = UserSession(
        user_id=row["id"], username=row["username"], real_name=row["real_name"] or row["username"],
        role=row["role"], tenant=row["tenant"] or "*",
    )
    set_session(session)
    db.execute("UPDATE app_user SET last_login_at=? WHERE id=?", (db.now_str(), row["id"]))
    audit("登录", "app_user", row["id"], f"用户 {username} 登录成功")
    return session


def logout() -> None:
    s = get_session()
    if s.username:
        audit("注销", "app_user", s.user_id, f"用户 {s.username} 注销")
    set_session(None)


def check_permission(perm: str, action: str = "") -> None:
    """权限校验，越权立即拦截并写审计日志。"""
    s = get_session()
    if not s.username:
        raise permission_denied("尚未登录或会话已过期，请重新登录")
    if not s.can(perm):
        audit(action or perm, "permission", 0,
              f"角色[{s.role}]缺少权限[{perm}]", result="失败")
        raise permission_denied(
            f"越权操作：当前角色「{s.role}」没有「{perm}」权限，操作已被拦截")


def ensure_tenant(tenant: str | None) -> None:
    """数据范围校验：商家只能访问本租户数据。"""
    s = get_session()
    if not s.can_access_tenant(tenant):
        raise permission_denied(
            f"越权操作：当前账号仅可访问租户「{s.tenant}」的数据，访问「{tenant}」已被拦截")


# ---------------------------------------------------------------- 审计日志
def audit(action: str, entity: str, entity_id: Any = 0, detail: str = "",
          result: str = "成功") -> None:
    """写审计日志。关键操作（新增/修改/撤回/导入/导出/处理异常等）均调用此函数。"""
    s = get_session()
    try:
        db.insert("audit_log", {
            "ts": db.now_str(),
            "user": s.username or "anonymous",
            "role": s.role or "-",
            "action": action,
            "entity": entity,
            "entity_id": int(entity_id or 0),
            "detail": detail,
            "result": result,
            "thread": threading.current_thread().name,
        })
    except Exception:  # 审计失败不应阻断主流程
        pass


def log_status_change(entity: str, entity_id: int, entity_no: str, action: str,
                      from_status: str | None, to_status: str | None,
                      opinion: str = "") -> None:
    """记录业务节点状态变更（操作人 / 时间 / 意见）。"""
    s = get_session()
    db.insert("status_change", {
        "entity": entity, "entity_id": entity_id, "entity_no": entity_no,
        "action": action, "from_status": from_status, "to_status": to_status,
        "operator": s.username or "system", "role": s.role or "-",
        "opinion": opinion, "created_at": db.now_str(),
    })


# ---------------------------------------------------------------- 幂等
def idempotent(scope: str, key: str | None = None) -> str:
    """幂等控制：同一 scope+key 重复提交时返回已有结果标识，第二次调用被拦截。

    使用方式::

        token = idempotent("import_waybill", req_id)   # 首次返回 token
        ...执行...
        finish_idempotent(token, "batch_no=xxx")
    """
    key = key or uuid.uuid4().hex
    full = f"{scope}:{key}"
    row = db.query_one("SELECT * FROM idem_key WHERE key=?", (full,))
    if row is not None:
        raise BusinessError(
            E_IDEMPOTENT,
            "重复提交已被拦截：相同的请求已处理过，请勿重复提交",
            f"幂等键 {full}，上次结果 {row['result'] or '-'}")
    db.insert("idem_key", {"key": full, "scope": scope, "result": None,
                           "created_at": db.now_str()})
    return full


def finish_idempotent(full_key: str, result: str = "") -> None:
    db.update("idem_key", {"result": result}, "key=?", (full_key,))


def release_idempotent(full_key: str) -> None:
    """执行失败时释放幂等键，允许用户修正后重新提交。"""
    db.execute("DELETE FROM idem_key WHERE key=?", (full_key,))


def new_no(prefix: str) -> str:
    """生成业务单号，例如 TASK20261105120000A1B2C3。"""
    from datetime import datetime
    return f"{prefix}{datetime.now().strftime('%Y%m%d%H%M%S')}{uuid.uuid4().hex[:6].upper()}"
