"""
企业微信开放 API 接入：access_token 管理、回调验签与 AES 消息加解密、客户消息解析、询价推送。

==================== 能力边界与默认行为 ====================
- WECOM_ENABLED=false（默认）：不发起任何企微网络请求，回调接口返回明确的「未启用」提示，
  演示/测试通过管理员鉴权的 /agent/wecom/inbound 回放端点走同一条解析与入库链路，保证零回归；
- WECOM_ENABLED=true：按官方规范校验 msg_signature（SHA1）并解密 EncodingAESKey（AES-256-CBC），
  校验 corp_id 与时间戳漂移（默认 5 分钟），解密后解析 XML 消息并自动捕获客户询价资料；
- 供应商询价推送支持企微应用消息（touser）与群聊（chatid）；channel=mock 时只落库发送载荷，
  不伪造「已发送成功」的企微回执。
"""

from __future__ import annotations

import base64
import hashlib
import struct
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Any

import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from core.config import settings

MAX_CALLBACK_BYTES = 256 * 1024
MAX_TIMESTAMP_DRIFT = 300  # 秒，防回调重放


class WecomError(RuntimeError):
    """企微签名/加解密/API 调用失败。"""


class _TokenCache:
    """进程内 access_token 缓存（并发安全，提前 60 秒刷新）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires_at: float = 0.0

    def get(self) -> str:
        with self._lock:
            if self._token and time.time() < self._expires_at:
                return self._token
            self._token, expires_in = self._fetch()
            self._expires_at = time.time() + max(60, expires_in - 60)
            return self._token

    def invalidate(self) -> None:
        with self._lock:
            self._token = None
            self._expires_at = 0.0

    @staticmethod
    def _fetch() -> tuple[str, int]:
        corp_id = (settings.wecom_corp_id or "").strip()
        secret = (settings.wecom_corp_secret or "").strip()
        if not corp_id or not secret:
            raise WecomError("未配置 WECOM_CORP_ID / WECOM_CORP_SECRET")
        url = "https://qyapi.weixin.qq.com/cgi-bin/gettoken"
        try:
            with httpx.Client(timeout=settings.wecom_timeout_seconds) as client:
                resp = client.get(url, params={"corpid": corp_id, "corpsecret": secret})
                resp.raise_for_status()
                body = resp.json()
        except Exception as exc:
            raise WecomError(f"获取企微 access_token 失败: {exc}") from exc
        if body.get("errcode", 0) != 0 or not body.get("access_token"):
            raise WecomError(f"企微 gettoken 返回错误: {body.get('errcode')} {body.get('errmsg')}")
        return str(body["access_token"]), int(body.get("expires_in", 7200))


_token_cache = _TokenCache()


def get_access_token() -> str:
    """返回有效的企微 access_token（缓存命中时不发网络请求）。"""
    return _token_cache.get()


def verify_signature(token: str, timestamp: str, nonce: str, msg_signature: str, echostr: str = "") -> bool:
    """企微回调 SHA1 验签：sorted(token, timestamp, nonce, echostr或加密消息) 拼接后 SHA1。"""
    parts = sorted([token or "", timestamp or "", nonce or "", echostr or ""])
    digest = hashlib.sha1("".join(parts).encode("utf-8")).hexdigest()
    return digest == (msg_signature or "").lower()


def check_timestamp(timestamp: str, now: float | None = None) -> bool:
    """时间戳漂移检查，防止历史回调重放。"""
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    return abs((now if now is not None else time.time()) - ts) <= MAX_TIMESTAMP_DRIFT


def decrypt_callback(encrypted: str, receive_id: str | None = None) -> str:
    """按企微「加解密协议」解密回调 XML 明文。"""
    aes_key_b64 = (settings.wecom_encoding_aes_key or "").strip()
    if not aes_key_b64:
        raise WecomError("未配置 WECOM_ENCODING_AES_KEY")
    try:
        aes_key = base64.b64decode(aes_key_b64 + "=")
        if len(aes_key) != 32:
            raise WecomError("EncodingAESKey 长度非法")
        raw = base64.b64decode(encrypted, validate=True)
        cipher = Cipher(algorithms.AES(aes_key), modes.CBC(aes_key[:16]))
        decryptor = cipher.decryptor()
        padded = decryptor.update(raw) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        plain = unpadder.update(padded) + unpadder.finalize()
        # 16 字节随机前缀 + 4 字节大端消息长度 + 消息体 + receiveid
        msg_len = struct.unpack(">I", plain[16:20])[0]
        content = plain[20:20 + msg_len].decode("utf-8")
        from_id = plain[20 + msg_len:].decode("utf-8")
    except WecomError:
        raise
    except Exception as exc:
        raise WecomError(f"企微回调解密失败: {exc}") from exc
    expected = receive_id or (settings.wecom_corp_id or "")
    if expected and from_id != expected:
        raise WecomError("企微回调 receiveid 与 CorpID 不一致")
    return content


def verify_and_decrypt(
    timestamp: str,
    nonce: str,
    msg_signature: str,
    encrypted: str,
    *,
    echostr: str = "",
    check_time: bool = True,
) -> str:
    """回调统一入口：验签 → 时间戳漂移 → AES 解密，返回明文 XML 或 echostr。"""
    token = (settings.wecom_token or "").strip()
    if not token:
        raise WecomError("未配置 WECOM_TOKEN")
    if check_time and not check_timestamp(timestamp):
        raise WecomError("企微回调时间戳超出允许窗口")
    if not verify_signature(token, timestamp, nonce, msg_signature, echostr or encrypted):
        raise WecomError("企微回调签名校验失败")
    return decrypt_callback(echostr or encrypted, settings.wecom_corp_id)


def parse_message_xml(xml_text: str) -> dict[str, Any]:
    """解析企微回调 XML 为扁平字典（文本/图片/文件/链接/事件通用）。"""
    if len(xml_text.encode("utf-8")) > MAX_CALLBACK_BYTES:
        raise WecomError("企微回调报文超过大小限制")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise WecomError(f"企微回调 XML 解析失败: {exc}") from exc
    return {child.tag: (child.text or "").strip() for child in root}


def normalize_inbound_message(msg: dict[str, Any]) -> dict[str, Any]:
    """把企微 XML 字段归一化为询价捕获链路使用的结构。"""
    msg_type = (msg.get("MsgType") or "").lower()
    if msg_type == "event":
        return {
            "msg_type": "event",
            "external_user_id": msg.get("FromUserName") or msg.get("ExternalUserID"),
            "content": msg.get("Event") or "",
            "media_id": None,
            "file_name": None,
            "msg_id": msg.get("MsgId") or "",
        }
    content = msg.get("Content") or ""
    media_id = msg.get("MediaId") or msg.get("MediaId0") or None
    file_name = msg.get("FileName") or msg.get("Title") or None
    if msg_type == "image":
        content = content or "[图片]"
    elif msg_type == "file":
        content = content or f"[文件]{file_name or ''}"
    return {
        "msg_type": msg_type or "text",
        "external_user_id": msg.get("FromUserName") or msg.get("ExternalUserID"),
        "content": content,
        "media_id": media_id,
        "file_name": file_name,
        "msg_id": msg.get("MsgId") or "",
    }


def download_media(media_id: str) -> tuple[bytes, str]:
    """下载企微临时素材，返回 (二进制, 文件名)，用于 PDF/图片询价单解析。"""
    url = "https://qyapi.weixin.qq.com/cgi-bin/media/get"
    try:
        with httpx.Client(timeout=settings.wecom_timeout_seconds) as client:
            resp = client.get(url, params={"access_token": get_access_token(), "media_id": media_id})
            resp.raise_for_status()
            ctype = resp.headers.get("Content-Type", "")
            if "application/json" in ctype:
                body = resp.json()
                raise WecomError(f"企微素材下载失败: {body.get('errcode')} {body.get('errmsg')}")
            disposition = resp.headers.get("Content-Disposition", "")
            name = "media"
            if "filename=" in disposition:
                name = disposition.split("filename=", 1)[1].strip('"\'')
            return resp.content, name
    except WecomError:
        raise
    except Exception as exc:
        raise WecomError(f"企微素材下载失败: {exc}") from exc


def send_supplier_inquiry(supplier_name: str, text: str, target: str | None = None, channel: str = "mock") -> dict[str, Any]:
    """向供应商发起询价；channel=wecom 时调用企微应用/群聊消息 API，否则仅返回模拟发送载荷。"""
    payload: dict[str, Any] = {
        "supplierName": supplier_name,
        "content": text,
        "target": target or (settings.wecom_supplier_chat_id or ""),
        "channel": channel,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if channel != "wecom":
        return {"sent": False, "channel": "mock", "payload": payload}
    if not settings.wecom_enabled:
        raise WecomError("WECOM_ENABLED=false，禁止调用企微发送接口")
    target = str(payload["target"] or "")
    if not target:
        raise WecomError("未配置 WECOM_SUPPLIER_CHAT_ID 或 target")
    is_chat = target.startswith("wr_") or target.startswith("chat_")
    path = "/cgi-bin/appchat/send" if is_chat else "/cgi-bin/message/send"
    body: dict[str, Any] = {
        "msgtype": "text",
        "text": {"content": text},
        "safe": 0,
    }
    if is_chat:
        body["chatid"] = target
    else:
        body["touser"] = target
        body["agentid"] = settings.wecom_agent_id
    try:
        with httpx.Client(timeout=settings.wecom_timeout_seconds) as client:
            resp = client.post(
                f"https://qyapi.weixin.qq.com{path}",
                params={"access_token": get_access_token()},
                json=body,
            )
            resp.raise_for_status()
            result = resp.json()
    except Exception as exc:
        raise WecomError(f"企微询价推送失败: {exc}") from exc
    if result.get("errcode", 0) != 0:
        if result.get("errcode") in (40001, 42001):
            _token_cache.invalidate()
        raise WecomError(f"企微询价推送返回错误: {result.get('errcode')} {result.get('errmsg')}")
    return {"sent": True, "channel": "wecom", "payload": payload, "response": result}


def status() -> dict[str, Any]:
    """企微接入状态（不泄露密钥）。"""
    return {
        "enabled": bool(settings.wecom_enabled),
        "configured": bool(
            settings.wecom_corp_id and settings.wecom_corp_secret
            and settings.wecom_token and settings.wecom_encoding_aes_key
        ),
        "callbackPath": "/wecom/callback",
        "inboundReplayPath": "/agent/wecom/inbound",
    }
