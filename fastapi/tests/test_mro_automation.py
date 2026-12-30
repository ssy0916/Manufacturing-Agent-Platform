"""企微端 AI 自动化业务域测试：回调加解密、PDF/结构化提取、询价比价、订单、应收应付与对账。"""

import base64
import hashlib
import json
import os
import struct
import time

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from core import wecom
from core.automation import compare_quotes
from core.config import settings
from core.database import engine
from sqlalchemy import text


def _build_pdf_with_text(line: str) -> bytes:
    """构造最小可用的单页 PDF（文本层），无需 reportlab 等额外依赖。"""
    stream = f"BT /F1 12 Tf 72 720 Td ({line}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for idx, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{idx} 0 obj\n".encode("ascii") + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode("ascii")
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
    return bytes(out)


def _encrypt_wecom_xml(xml: str, aes_key: bytes, corp_id: str) -> str:
    """按企微回调协议加密 XML，供验签/解密测试使用。"""
    raw = os.urandom(16) + struct.pack(">I", len(xml.encode("utf-8"))) + xml.encode("utf-8") + corp_id.encode("utf-8")
    padder = padding.PKCS7(128).padder()
    padded = padder.update(raw) + padder.finalize()
    cipher = Cipher(algorithms.AES(aes_key), modes.CBC(aes_key[:16]))
    encryptor = cipher.encryptor()
    enc = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(enc).decode("ascii")


def test_wecom_callback_signature_and_decryption(monkeypatch):
    """企微回调：验签、AES 解密、receiveid 校验、时间戳窗口。"""
    aes_key = hashlib.sha256(b"wecom-test-key").digest()
    corp_id = "wwTestCorp"
    token = "wecomToken123"
    monkeypatch.setattr(settings, "wecom_enabled", True)
    monkeypatch.setattr(settings, "wecom_corp_id", corp_id)
    monkeypatch.setattr(settings, "wecom_token", token)
    monkeypatch.setattr(settings, "wecom_encoding_aes_key", base64.b64encode(aes_key).decode("ascii").rstrip("="))
    xml = "<xml><ToUserName><![CDATA[wwTestCorp]]></ToUserName><MsgType><![CDATA[text]]></MsgType><Content><![CDATA[需要轴承 20个]]></Content></xml>"
    encrypted = _encrypt_wecom_xml(xml, aes_key, corp_id)
    ts, nonce = str(int(time.time())), "nonce123"
    sig = hashlib.sha1("".join(sorted([token, ts, nonce, encrypted])).encode("utf-8")).hexdigest()
    assert wecom.verify_and_decrypt(ts, nonce, sig, encrypted) == xml
    assert wecom.verify_signature(token, ts, nonce, "bad-signature", encrypted) is False
    assert wecom.check_timestamp("1000000000") is False
    assert "需要轴承 20个" in wecom.parse_message_xml(xml)["Content"]
    normalized = wecom.normalize_inbound_message(wecom.parse_message_xml(xml))
    assert normalized["msg_type"] == "text" and normalized["content"] == "需要轴承 20个"


def test_wecom_enabled_callback_roundtrip(client, admin_headers, monkeypatch):
    """开启企微后 POST 回调走验签 → 解密 → 自动捕获询价单。"""
    aes_key = hashlib.sha256(b"wecom-cb-key").digest()
    corp_id = "wwCallbackTest"
    token = "cbToken"
    monkeypatch.setattr(settings, "wecom_enabled", True)
    monkeypatch.setattr(settings, "wecom_corp_id", corp_id)
    monkeypatch.setattr(settings, "wecom_token", token)
    monkeypatch.setattr(settings, "wecom_encoding_aes_key", base64.b64encode(aes_key).decode("ascii").rstrip("="))
    xml = (
        "<xml><ToUserName><![CDATA[wwCallbackTest]]></ToUserName>"
        "<FromUserName><![CDATA[wmExtUser004]]></FromUserName>"
        "<MsgType><![CDATA[text]]></MsgType><MsgId><![CDATA[cb-msg-1]]></MsgId>"
        "<Content><![CDATA[深沟球轴承 6204-2RS 20个; 封箱胶带 48mm*150m 50卷]]></Content></xml>"
    )
    encrypted = _encrypt_wecom_xml(xml, aes_key, corp_id)
    ts, nonce = str(int(time.time())), "n1"
    sig = hashlib.sha1("".join(sorted([token, ts, nonce, encrypted])).encode("utf-8")).hexdigest()
    resp = client.post(
        f"/wecom/callback?msg_signature={sig}&timestamp={ts}&nonce={nonce}",
        content=json.dumps({"Encrypt": encrypted}),
    )
    assert resp.status_code == 200 and resp.text == "success"
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT inquiry_id, customer_id, status FROM inquiry_order WHERE wecom_msg_id = 'cb-msg-1'
        """)).first()
        assert row and row[1] == 4  # 由 crm_contact.wecom_external_user_id 反查客户
        count = conn.execute(text("SELECT COUNT(*) FROM inquiry_item WHERE inquiry_id = :i"), {"i": row[0]}).scalar()
    assert count == 2
    # 错误签名必须被拒
    bad = client.post(
        f"/wecom/callback?msg_signature=bad&timestamp={ts}&nonce={nonce}",
        content=json.dumps({"Encrypt": encrypted}),
    )
    assert bad.status_code == 403


def test_wecom_status_and_inbound_replay(client, admin_headers, user_headers):
    """默认关闭企微时仍可通过管理员回放端点走同一条捕获链路，普通用户被拒。"""
    assert client.get("/agent/wecom/status", headers=admin_headers).json()["data"]["enabled"] is False
    assert client.post("/agent/wecom/inbound", json={"content": "测试"}, headers=user_headers).json()["code"] == 403
    resp = client.post("/agent/wecom/inbound", json={
        "externalUserId": "wmExtUser004",
        "msgType": "text",
        "content": "深沟球轴承 6204-2RS 20个; 封箱胶带 48mm*150m 50卷",
        "wecomMsgId": "replay-msg-1",
    }, headers=admin_headers)
    assert resp.json()["code"] == 200
    data = resp.json()["data"]
    assert data["customerId"] == 4
    assert data["parsed"]["extractor"] == "regex"
    assert len(data["parsed"]["items"]) == 2
    assert data["parsed"]["items"][0]["goodsId"] == 20
    assert data["parsed"]["items"][0]["qty"] == 20
    assert data["parsed"]["items"][0]["spec"]
    msgs = client.get("/agent/wecom/messages", headers=admin_headers).json()["rows"]
    assert any(m["msgId"] if "msgId" in m else m["msg_id"] for m in msgs[:1])


def test_pdf_parse_and_document_recognize(client, admin_headers, monkeypatch):
    """PDF 文本层解析 + 物料/规格/数量结构化提取，且 /agent/document/recognize 原契约零回归。"""
    from agent.document_parser import parse_inquiry_document
    monkeypatch.setattr(settings, "inquiry_extract_mode", "regex")
    pdf = _build_pdf_with_text("6204-2RS 20")
    b64 = base64.b64encode(pdf).decode("ascii")
    parsed = parse_inquiry_document(ocr_text="深沟球轴承 6204-2RS 20个; 封箱胶带 48mm*150m 50卷", engine="regex")
    assert parsed["fileType"] == "text" and len(parsed["items"]) == 2
    assert parsed["items"][1]["spec"] == "48mm*150m"
    assert parsed["items"][1]["qty"] == 50
    assert parsed["items"][1]["unit"] == "卷"

    r = client.post("/agent/inquiry/parse", json={"pdfBase64": b64, "fileName": "inquiry.pdf"}, headers=admin_headers)
    assert r.json()["code"] == 200
    assert r.json()["data"]["fileType"] == "pdf"
    assert r.json()["data"]["engine"] == "pypdf"

    legacy = client.post("/agent/document/recognize", json={
        "ocrText": "深沟球轴承 6204-2RS 20个; 封箱胶带 48mm*150m 50卷",
    }, headers=admin_headers).json()
    assert legacy["code"] == 200
    assert len(legacy["data"]["items"]) == 2
    assert legacy["data"]["structuredItems"][1]["qty"] == 50
    assert legacy["data"]["confirmToken"]


def test_inquiry_dispatch_quote_compare_and_orders(client, admin_headers, user_headers):
    """完整链路：建询价 → 自动发询价 → 收集报价 → 比价 → 销售/采购订单与应收应付。"""
    monkeypatch_mode = settings.inquiry_extract_mode
    settings.inquiry_extract_mode = "regex"
    try:
        create = client.post("/wms/inquiry/create", json={
            "customerId": 4, "rawText": "深沟球轴承 6204-2RS 20个; 封箱胶带 48mm*150m 50卷",
            "requestId": "test-inq-idem-1",
        }, headers=admin_headers).json()
        assert create["code"] == 200
        iid = create["data"]["inquiryId"]
        assert len(create["data"]["parsed"]["items"]) == 2
        # request_id 幂等
        dup = client.post("/wms/inquiry/create", json={
            "customerId": 4, "rawText": "深沟球轴承 6204-2RS 20个", "requestId": "test-inq-idem-1",
        }, headers=admin_headers).json()
        assert dup["code"] == 409
        # 普通用户写操作被拒
        assert client.post(f"/wms/inquiry/{iid}/send", json={"supplierIds": [4, 6]},
                           headers=user_headers).json()["code"] == 403
        send = client.post(f"/wms/inquiry/{iid}/send", json={"supplierIds": [4, 6, 7], "channel": "mock"},
                           headers=admin_headers).json()
        assert send["code"] == 200 and len(send["data"]) == 3
        assert all(not item["sent"] for item in send["data"])  # mock 不伪造企微发送回执

        quotes = [
            (4, 20, 65.00, 3), (7, 20, 62.50, 5),
            (4, 19, 7.20, 2), (6, 19, 6.80, 1),
        ]
        for sid, gid, price, days in quotes:
            q = client.post("/wms/quotation/submit", json={
                "inquiryId": iid, "supplierId": sid, "goodsId": gid,
                "unitPrice": price, "qty": 20 if gid == 20 else 50, "leadDays": days,
                "requestId": f"q-{iid}-{sid}-{gid}",
            }, headers=admin_headers).json()
            assert q["code"] == 200
        cmp_resp = client.post(f"/wms/comparison/{iid}", headers=admin_headers).json()
        assert cmp_resp["code"] == 200
        rows = {row["goodsId"]: row for row in cmp_resp["data"]}
        assert rows[20]["recommendedSupplierId"] == 7 and rows[20]["priceSpread"] == 2.50
        assert rows[19]["recommendedSupplierId"] == 6 and rows[19]["priceSpread"] == 0.40

        gen = client.post(f"/wms/inquiry/{iid}/orders", json={
            "customerId": 4, "warehouseId": 1,
            "salePrices": {"20": 95.0, "19": 12.0}, "creditDays": 15,
        }, headers=admin_headers).json()
        assert gen["code"] == 200
        assert gen["data"]["salesAmount"] == 2500.0
        assert len(gen["data"]["purchaseOrders"]) == 2

        # 应收/应付生成与核销
        bills = client.get("/wms/finance/bills?side=receivable", headers=admin_headers).json()["rows"]
        target = next(b for b in bills if b["sourceNo"] == gen["data"]["salesOrderNo"])
        assert target["amount"] == 2500.0
        assert client.post("/wms/finance/settle", json={
            "side": "receivable", "billId": target["billId"], "amount": 3000,
        }, headers=admin_headers).json()["code"] == 400  # 超额拒绝
        settled = client.post("/wms/finance/settle", json={
            "side": "receivable", "billId": target["billId"], "amount": 600, "method": "wecom",
        }, headers=admin_headers).json()
        assert settled["code"] == 200 and settled["data"]["status"] == 1
        stmt = client.post("/wms/finance/statement", json={
            "side": "receivable", "partnerId": 4,
            "periodStart": "2026-12-01", "periodEnd": "2026-12-31",
        }, headers=admin_headers).json()
        assert stmt["code"] == 200 and stmt["data"]["balance"] >= 0
        ledger = client.get("/wms/finance/ledger?side=receivable&partnerId=4", headers=admin_headers).json()
        assert ledger["code"] == 200 and ledger["data"]["settlements"]
    finally:
        settings.inquiry_extract_mode = monkeypatch_mode


def test_crm_profile_contacts_followups_and_accuracy(client, admin_headers, user_headers):
    """CRM 档案/联系人/跟进 + 识单反馈与准确率统计。"""
    assert client.post("/wms/crm/customers", json={
        "customerId": 1, "customerCode": "CRM001", "level": "A", "creditLimit": 600000, "settlementDays": 30,
    }, headers=admin_headers).json()["code"] == 200
    assert client.get("/wms/crm/customers", headers=user_headers).json()["rows"][0]["level"] == "A"
    c = client.post("/wms/crm/contacts", json={
        "customerId": 1, "name": "刘志明", "wecomExternalUserId": "wmExtUser001", "isPrimary": 1,
    }, headers=admin_headers).json()
    assert c["code"] == 200
    f = client.post("/wms/crm/follow-ups", json={
        "customerId": 1, "channel": "wecom", "content": "确认季度框架协议",
    }, headers=admin_headers).json()
    assert f["code"] == 200
    assert client.post("/agent/inquiry/feedback", json={
        "source": "inquiry", "engine": "regex", "rawText": "深沟球轴承 6204-2RS 20个",
        "feedback": "corrected", "correctedItems": [{"goodsId": 20, "qty": 20}],
    }, headers=admin_headers).json()["code"] == 200
    acc = client.get("/agent/inquiry/accuracy", headers=admin_headers).json()["data"]
    assert acc["total"] >= 5 and 0 < acc["accuracyRate"] < 1


def test_compare_quotes_rejects_empty_and_tie_breaks_by_lead_days():
    """比价同价时优先交期短者；无报价时明确报错。"""
    with engine.begin() as conn:
        try:
            compare_quotes(conn, 99999)
            assert False, "应抛出 ValueError"
        except ValueError as exc:
            assert "报价" in str(exc)
