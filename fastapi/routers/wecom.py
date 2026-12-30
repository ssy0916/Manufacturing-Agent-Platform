"""
企业微信开放 API 路由：客户消息回调验签/解密/自动捕获，以及管理员本地回放入口。

- GET  /wecom/callback：企微服务器验证（验签 + 解密 echostr 并原样回显）；
- POST /wecom/callback：接收外部客户消息（文本/图片/文件/事件），自动入库询价单并尝试 AI 识别；
- POST /agent/wecom/inbound：管理员回放/模拟企微消息，走完全相同的捕获与解析链路（无需企微凭证）；
- GET  /agent/wecom/status：查看企微接入配置状态（不泄露密钥）。
"""

import json
import logging

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from core.automation import capture_inbound_message
from core.config import settings
from core.database import engine
from core.deps import LoginUserDep
from core.exceptions import ForbiddenError
from core.response import fail, ok, table
from core.wecom import WecomError, normalize_inbound_message, parse_message_xml, status, verify_and_decrypt

logger = logging.getLogger("wms.wecom")

router = APIRouter(tags=["企业微信接入"])


def _require_admin(login_user) -> None:
    if login_user.role != "admin":
        raise ForbiddenError("企微消息回放与询价捕获仅管理员可用")


@router.get("/wecom/callback")
def wecom_verify(
    msg_signature: str = Query(default=""),
    timestamp: str = Query(default=""),
    nonce: str = Query(default=""),
    echostr: str = Query(default=""),
):
    """企微服务器地址验证：校验签名后解密 echostr 并原样返回。"""
    if not settings.wecom_enabled:
        return JSONResponse(status_code=200, content={"code": 0, "msg": "企业微信接入未启用（WECOM_ENABLED=false）"})
    try:
        plain = verify_and_decrypt(timestamp, nonce, msg_signature, echostr, echostr=echostr, check_time=False)
    except WecomError as exc:
        return JSONResponse(status_code=403, content={"code": 403, "msg": str(exc)})
    return PlainTextResponse(plain)


@router.post("/wecom/callback")
async def wecom_callback(
    request: Request,
    msg_signature: str = Query(default=""),
    timestamp: str = Query(default=""),
    nonce: str = Query(default=""),
):
    """接收企微加密回调：验签 → 解密 → XML 解析 → 自动捕获询价资料。"""
    if not settings.wecom_enabled:
        return JSONResponse(status_code=200, content={"code": 0, "msg": "企业微信接入未启用（WECOM_ENABLED=false）"})
    raw = await request.body()
    try:
        body = json.loads(raw) if raw.startswith(b"{") else {}
        encrypted = str(body.get("Encrypt") or "")
        plain = verify_and_decrypt(timestamp, nonce, msg_signature, encrypted)
        msg = normalize_inbound_message(parse_message_xml(plain))
    except (WecomError, ValueError) as exc:
        return JSONResponse(status_code=403, content={"code": 403, "msg": str(exc)})
    except Exception as exc:
        logger.exception("企微回调解析异常")
        return JSONResponse(status_code=400, content={"code": 400, "msg": f"企微回调解析失败: {exc}"})

    if msg["msg_type"] == "event":
        return PlainTextResponse("success")
    try:
        with engine.begin() as conn:
            capture_inbound_message(
                conn,
                external_user_id=msg["external_user_id"],
                customer_id=None,
                msg_type=msg["msg_type"],
                content=msg["content"],
                media_id=msg["media_id"],
                file_name=msg["file_name"],
                wecom_msg_id=msg["msg_id"],
                raw_json=plain,
            )
    except Exception as exc:
        logger.exception("企微询价捕获失败")
        return PlainTextResponse("success")  # 企微要求及时回执，避免重推风暴；异常落服务端日志
    return PlainTextResponse("success")


class InboundMessage(BaseModel):
    externalUserId: str | None = Field(default=None, max_length=64)
    customerId: int | None = None
    msgType: str = Field(default="text", pattern="^(text|image|file|link)$")
    content: str = Field(default="", max_length=10000)
    fileName: str | None = Field(default=None, max_length=255)
    contentBase64: str | None = Field(default=None, description="图片/PDF 的 base64 内容")
    ocrText: str = Field(default="", max_length=10000)
    wecomMsgId: str | None = Field(default=None, max_length=128)


@router.post("/agent/wecom/inbound")
def replay_inbound(body: InboundMessage, login_user: LoginUserDep):
    """管理员回放企微客户消息：与真实回调共用捕获、AI 识别与入库链路。"""
    _require_admin(login_user)
    operator = str(login_user.userId)
    try:
        with engine.begin() as conn:
            result = capture_inbound_message(
                conn,
                external_user_id=body.externalUserId,
                customer_id=body.customerId,
                msg_type=body.msgType,
                content=body.content or body.ocrText,
                file_name=body.fileName,
                wecom_msg_id=body.wecomMsgId,
                content_base64=body.contentBase64,
                ocr_text=body.ocrText,
                operator=operator,
            )
    except Exception as exc:
        return fail(400, f"企微消息回放失败: {exc}")
    return ok(result, "消息已捕获并进入询价流程")


@router.get("/agent/wecom/status")
def wecom_status(_: LoginUserDep):
    """查看企微回调与消息推送配置状态（不暴露密钥）。"""
    return ok(status())


@router.get("/agent/wecom/messages")
def list_wecom_messages(_: LoginUserDep, limit: int = Query(default=50, ge=1, le=200)):
    """查询捕获到的企微客户消息（时间倒序）。"""
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT msg_id AS msgId, external_user_id AS externalUserId, customer_id AS customerId,
                       msg_type AS msgType, content, file_name AS fileName, inquiry_id AS inquiryId,
                       status, create_time AS createTime
                FROM wecom_message ORDER BY msg_id DESC LIMIT :limit
            """),
            {"limit": limit},
        ).fetchall()
    return table([dict(r._mapping) for r in rows])
