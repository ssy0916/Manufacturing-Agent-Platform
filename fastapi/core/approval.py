"""
AI 草稿人工确认服务：把「触发 → 展示 → 确认/取消 → 状态同步 → 异常提示」落到服务端。

==================== 为什么前端弹窗不能是唯一防线 ====================
弹窗只负责呈现与收集用户意图，真正的授权证据是 ai_confirmation 表中的一次性令牌：
- 令牌绑定 user_id / session_id / capability / payload_hash / expires_at；
- 只有服务端签发的令牌才能把 Actor.confirmed 置真，模型或请求体无法伪造；
- 取消时令牌立即置为 2（cancelled），过期/已使用/他人令牌一律拒绝并给出可读原因。

==================== 与 LangGraph interrupt()/resume 的关系 ====================
plan 节点在需要审批时调用 issue_draft_approval 签发令牌并写入 AgentState.approval_request；
approval_gate 节点用 interrupt(approval_request) 挂起，本轮 SSE 下发 event: approval 帧；
前端携带 confirmations + resume 对同一 sessionId 再发 /agent/chat，恢复后由
approval_gate 校验决策与令牌，再决定继续 supervise 还是终止草稿操作。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text

from core.ai_confirm import issue_confirm_token

# 确认令牌状态码（与 ai_confirmation.status 一致）
TOKEN_ACTIVE = 0
TOKEN_CONSUMED = 1
TOKEN_CANCELLED = 2
TOKEN_EXPIRED = 3

DRAFT_CAPABILITIES = {
    "in_order_draft": "入库草稿",
    "out_order_draft": "出库草稿",
    "document_recognition": "识单草稿",
    "purchase_order_draft": "采购订单草稿",
    "production_order_draft": "生产工单草稿",
}


def issue_draft_approval(
    db,
    *,
    user_id: int,
    session_id: str,
    capability: str,
    question: str,
    payload: dict[str, Any] | None = None,
    title: str | None = None,
    items: list[dict] | None = None,
    summary: str | None = None,
    minutes: int = 15,
) -> dict[str, Any]:
    """签发草稿确认请求，返回可直接通过 SSE approval 帧下发给前端的字典。"""
    safe_payload = payload or {"question": question, "capability": capability}
    token = issue_confirm_token(
        db, user_id, session_id, capability, safe_payload, 0.9, minutes=minutes
    )
    expires = datetime.now() + timedelta(minutes=minutes)
    label = DRAFT_CAPABILITIES.get(capability, capability)
    return {
        "type": "draft_confirmation",
        "confirmToken": token,
        "approvalId": token,
        "sessionId": session_id,
        "capability": capability,
        "title": title or f"AI 拟创建{label}",
        "summary": summary or question,
        "items": items or [],
        "riskHint": "仅允许创建 status=0 草稿，不会直接扣减库存；正式执行仍需人工审核",
        "expiresAt": expires.strftime("%Y-%m-%d %H:%M:%S"),
        "status": "waiting_approval",
    }


def _row(db, token: str):
    return db.execute(
        text("""
            SELECT user_id, session_id, capability, status, expires_at
            FROM ai_confirmation WHERE confirm_token = :token
        """),
        {"token": str(token)},
    ).fetchone()


def mark_confirm_token(db, token: str, user_id: int, status: int) -> bool:
    """确认/取消/过期时更新令牌状态；仅允许当前用户操作有效令牌。"""
    row = _row(db, token)
    if row is None or row[0] != user_id or row[3] != TOKEN_ACTIVE:
        return False
    result = db.execute(
        text("""
            UPDATE ai_confirmation SET status = :status
            WHERE confirm_token = :token AND user_id = :uid AND status = 0
        """),
        {"status": status, "token": str(token), "uid": user_id},
    )
    db.commit()
    return result.rowcount == 1


def approval_error_message(db, token: str, user_id: int) -> str:
    """把令牌异常翻译成面向用户的中文提示，便于弹窗展示与重试引导。"""
    row = _row(db, token)
    if row is None:
        return "确认令牌不存在或已失效，请重新发起草稿操作"
    if row[0] != user_id:
        return "确认令牌不属于当前登录用户，已拒绝"
    status = row[3]
    if status == TOKEN_CONSUMED:
        return "该草稿已确认过，请勿重复提交"
    if status == TOKEN_CANCELLED:
        return "该草稿确认已取消，如需继续请重新发起"
    expires_at = row[4]
    if isinstance(expires_at, str):
        expires_at = datetime.fromisoformat(expires_at)
    if expires_at <= datetime.now():
        return "确认令牌已过期，请重新发起草稿操作"
    return "确认令牌校验失败，请重新发起草稿操作"
