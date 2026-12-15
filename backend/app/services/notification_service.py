"""
通知渠道配置与发送（V3 P4，计划 5.6）

- 渠道类型：dingtalk / feishu / wecom / email / webhook。
- 配置存储：alert_channel.config JSON；敏感字段（webhook URL、加签 secret、SMTP 密码、HMAC secret）
  用 core.crypto.encrypt_text 加密，接口只返回脱敏值（mask_channel_config）与 has_secret / has_password。
- 发送：钉钉（webhook + 加签）、飞书（webhook + 签名）、企微（webhook markdown）、
  通用 webhook（POST JSON + HMAC 签名头）、邮件（smtplib，STARTTLS / SSL）。
- 旧 webhook_url 列兼容：config 为空时按旧列（明文或已加密）读取。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import smtplib
import time
import urllib.parse
import urllib.request
from datetime import datetime
from email.header import Header
from email.mime.text import MIMEText
from typing import Any, Dict, List, Optional, Tuple

from app.core.crypto import decrypt_text, encrypt_text
from app.core.time_utils import cn_now

logger = logging.getLogger(__name__)

VALID_CHANNEL_TYPES = ("dingtalk", "feishu", "wecom", "email", "webhook")

CHANNEL_TYPE_ALIASES = {
    "dingtalk": "dingtalk", "DINGTALK": "dingtalk",
    "feishu": "feishu", "FEISHU": "feishu",
    "wecom": "wecom", "WECHAT": "wecom", "wechat": "wecom", "weixin": "wecom",
    "email": "email", "mail": "email", "smtp": "email",
    "webhook": "webhook", "custom": "webhook", "CUSTOM": "webhook",
}

# 每个渠道类型中需要加密存储的字段
ENCRYPTED_FIELDS = {
    "dingtalk": ("webhook_url", "secret"),
    "feishu": ("webhook_url", "secret"),
    "wecom": ("webhook_url",),
    "webhook": ("url", "secret"),
    "email": ("password",),
}


class ChannelConfigError(ValueError):
    """渠道配置不合法"""


class ChannelSendError(RuntimeError):
    """渠道发送失败"""


def normalize_channel_type(value: Any) -> str:
    raw = str(value or "").strip()
    if raw in CHANNEL_TYPE_ALIASES:
        result = CHANNEL_TYPE_ALIASES[raw]
    else:
        result = raw.lower()
        result = CHANNEL_TYPE_ALIASES.get(result, result)
    if result not in VALID_CHANNEL_TYPES:
        raise ChannelConfigError(f"不支持的通道类型: {value}，可选: {', '.join(VALID_CHANNEL_TYPES)}")
    return result


# ==================== 配置加密 / 解密 / 脱敏 ====================

def _to_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_bool(value, default=False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _to_recipients(value) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        items = [str(v).strip() for v in value]
    else:
        items = [x.strip() for x in str(value).replace(";", ",").split(",")]
    return [x for x in items if x]


def _normalize_plain_config(channel_type: str, incoming: Dict[str, Any]) -> Dict[str, Any]:
    """把各种别名键归一为标准键（仅处理 incoming 中出现的键）。"""
    data = dict(incoming or {})
    out: Dict[str, Any] = {}
    if channel_type in ("dingtalk", "feishu", "wecom"):
        if "webhook_url" in data or "url" in data:
            out["webhook_url"] = data.get("webhook_url") if data.get("webhook_url") not in (None, "") else data.get("url")
        if "secret" in data:
            out["secret"] = data.get("secret")
        if "sign_secret" in data and "secret" not in out:
            out["secret"] = data.get("sign_secret")
    elif channel_type == "webhook":
        if "url" in data or "webhook_url" in data:
            out["url"] = data.get("url") if data.get("url") not in (None, "") else data.get("webhook_url")
        if "secret" in data:
            out["secret"] = data.get("secret")
        if "hmac_secret" in data and "secret" not in out:
            out["secret"] = data.get("hmac_secret")
    elif channel_type == "email":
        if "host" in data:
            out["host"] = data.get("host")
        if "port" in data:
            out["port"] = _to_int(data.get("port"), 25)
        if "username" in data or "user" in data:
            out["username"] = data.get("username") if data.get("username") is not None else data.get("user")
        if "password" in data:
            out["password"] = data.get("password")
        if "from_addr" in data or "from" in data:
            out["from_addr"] = data.get("from_addr") if data.get("from_addr") not in (None, "") else data.get("from")
        if "to_addrs" in data or "to" in data:
            if data.get("to_addrs") not in (None, "", []):
                out["to_addrs"] = data.get("to_addrs")
            else:
                out["to_addrs"] = data.get("to")
        if "use_ssl" in data or "ssl" in data:
            out["use_ssl"] = _to_bool(data.get("use_ssl") if "use_ssl" in data else data.get("ssl"), False)
        if "use_starttls" in data or "starttls" in data:
            out["use_starttls"] = _to_bool(
                data.get("use_starttls") if "use_starttls" in data else data.get("starttls"), False)
        if "timeout" in data:
            out["timeout"] = _to_int(data.get("timeout"), 10)
    return out


def _validate_config(channel_type: str, plain: Dict[str, Any]) -> None:
    if channel_type in ("dingtalk", "feishu", "wecom"):
        if not plain.get("webhook_url"):
            raise ChannelConfigError("必须提供 webhook_url（或 url）")
    elif channel_type == "webhook":
        if not plain.get("url"):
            raise ChannelConfigError("必须提供 url（或 webhook_url）")
    elif channel_type == "email":
        if not plain.get("host"):
            raise ChannelConfigError("邮件渠道必须提供 host")
        if not _to_recipients(plain.get("to_addrs")):
            raise ChannelConfigError("邮件渠道必须提供收件人 to_addrs（或 to）")
        if not plain.get("from_addr"):
            raise ChannelConfigError("邮件渠道必须提供发件人 from_addr（或 from）")


def pack_channel_config(channel_type: str, incoming: Optional[Dict[str, Any]],
                        existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """把接口传入的明文配置打包为落库格式（敏感字段加密）。

    existing 为已解密的旧配置（明文 dict）；更新时未提供或空的秘密字段沿用旧值，实现"只写不读"。
    """
    channel_type = normalize_channel_type(channel_type)
    incoming = dict(incoming or {})
    old_plain = dict(existing or {})
    norm = _normalize_plain_config(channel_type, incoming)
    packed: Dict[str, Any] = {}
    # 保留旧配置中的非标准字段（避免丢数据）
    for k, v in old_plain.items():
        if k not in ENCRYPTED_FIELDS[channel_type]:
            packed[k] = v

    if channel_type == "email":
        # 非秘密字段合并
        for key in ("host", "port", "username", "from_addr", "to_addrs", "use_ssl", "use_starttls", "timeout"):
            if key in norm and norm[key] not in (None, ""):
                packed[key] = norm[key]
            elif key in old_plain and key not in packed:
                packed[key] = old_plain[key]
        if not packed.get("port"):
            packed["port"] = 465 if packed.get("use_ssl") else (587 if packed.get("use_starttls") else 25)
        if "to_addrs" in packed:
            packed["to_addrs"] = _to_recipients(packed["to_addrs"])
        if "use_ssl" not in packed:
            packed["use_ssl"] = False
        if "use_starttls" not in packed:
            packed["use_starttls"] = False
        # password 秘密
        if norm.get("password"):
            packed["password"] = encrypt_text(str(norm["password"]))
        elif old_plain.get("password"):
            old_pw = str(old_plain["password"])
            packed["password"] = old_pw if old_pw.startswith("gAAAA") else encrypt_text(old_pw)
    else:
        url_key = "url" if channel_type == "webhook" else "webhook_url"
        new_url = norm.get(url_key)
        if new_url:
            packed[url_key] = encrypt_text(str(new_url))
        elif old_plain.get(url_key):
            old_val = str(old_plain[url_key])
            packed[url_key] = old_val if old_val.startswith("gAAAA") else encrypt_text(old_val)
        new_secret = norm.get("secret")
        if new_secret:
            packed["secret"] = encrypt_text(str(new_secret))
        elif old_plain.get("secret"):
            old_secret = str(old_plain["secret"])
            packed["secret"] = old_secret if old_secret.startswith("gAAAA") else encrypt_text(old_secret)

    plain_check = {
        "webhook_url": decrypt_text(packed.get("webhook_url")) if packed.get("webhook_url") else None,
        "url": decrypt_text(packed.get("url")) if packed.get("url") else None,
        "secret": packed.get("secret"),
        "host": packed.get("host"),
        "from_addr": packed.get("from_addr"),
        "to_addrs": packed.get("to_addrs"),
    }
    _validate_config(channel_type, plain_check)
    return packed


def _decrypt_value(value):
    if value is None or value == "":
        return value
    if isinstance(value, str) and value.startswith("gAAAA"):
        return decrypt_text(value)
    return value


def decrypt_channel_config(channel) -> Dict[str, Any]:
    """解密渠道配置为明文 dict（仅供发送与脱敏判断，不直接返回接口）"""
    ch_type = normalize_channel_type(getattr(channel, "channel_type", channel))
    raw = getattr(channel, "config", None)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    cfg = dict(raw) if isinstance(raw, dict) else {}
    # 兼容旧 webhook_url 列
    legacy_url = getattr(channel, "webhook_url", None)
    if legacy_url and ch_type != "email":
        url_key = "url" if ch_type == "webhook" else "webhook_url"
        if not cfg.get(url_key):
            cfg[url_key] = legacy_url
    for key in ENCRYPTED_FIELDS.get(ch_type, ()):
        if key in cfg:
            cfg[key] = _decrypt_value(cfg[key])
    # 别名归一
    if ch_type in ("dingtalk", "feishu", "wecom"):
        url = cfg.get("webhook_url") or cfg.get("url")
        return {"webhook_url": url, "url": url, "secret": cfg.get("secret")}
    if ch_type == "webhook":
        url = cfg.get("url") or cfg.get("webhook_url")
        return {"url": url, "webhook_url": url, "secret": cfg.get("secret")}
    if ch_type == "email":
        return {
            "host": cfg.get("host"),
            "port": _to_int(cfg.get("port"), 25),
            "username": cfg.get("username") or cfg.get("user"),
            "password": _decrypt_value(cfg.get("password")),
            "from_addr": cfg.get("from_addr") or cfg.get("from"),
            "to_addrs": _to_recipients(cfg.get("to_addrs") or cfg.get("to")),
            "use_ssl": _to_bool(cfg.get("use_ssl"), False),
            "use_starttls": _to_bool(cfg.get("use_starttls"), False),
            "timeout": _to_int(cfg.get("timeout"), 10),
        }
    return cfg


def mask_url(url: Optional[str]) -> Optional[str]:
    """只保留协议与主机，路径和查询串（含令牌）替换为 ***"""
    if not url:
        return url
    try:
        parts = urllib.parse.urlsplit(str(url))
    except ValueError:
        return "***"
    if not parts.scheme or not parts.hostname:
        return "***"
    return f"{parts.scheme}://{parts.hostname}/***"


def mask_channel_config(channel) -> Tuple[Dict[str, Any], Dict[str, bool]]:
    """返回 (脱敏后的 config, 秘密标记)。秘密值（明文与密文）永远不会出现在返回值里。"""
    ch_type = normalize_channel_type(getattr(channel, "channel_type", channel))
    plain = decrypt_channel_config(channel)
    if ch_type == "email":
        masked = {
            "host": plain.get("host"),
            "port": plain.get("port"),
            "username": plain.get("username"),
            "from_addr": plain.get("from_addr"),
            "to_addrs": plain.get("to_addrs") or [],
            "use_ssl": bool(plain.get("use_ssl")),
            "use_starttls": bool(plain.get("use_starttls")),
        }
        return masked, {"has_secret": False, "has_password": bool(plain.get("password"))}
    if ch_type == "webhook":
        masked = {"url": mask_url(plain.get("url"))}
    else:
        masked = {"webhook_url": mask_url(plain.get("webhook_url"))}
    return masked, {"has_secret": bool(plain.get("secret")), "has_password": False}


# ==================== 签名算法 ====================

def dingtalk_timestamp_ms(now: Optional[float] = None) -> str:
    return str(int((time.time() if now is None else now) * 1000))


def dingtalk_sign(secret: str, timestamp_ms: str) -> str:
    """钉钉加签：HmacSHA256(timestamp + "\\n" + secret, key=secret)，Base64 后 URL 编码。"""
    string_to_sign = f"{timestamp_ms}\n{secret}"
    digest = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256).digest()
    return urllib.parse.quote_plus(base64.b64encode(digest).decode("ascii"))


def sign_dingtalk_url(webhook_url: str, secret: str, timestamp_ms: Optional[str] = None) -> str:
    ts = timestamp_ms or dingtalk_timestamp_ms()
    sign = dingtalk_sign(secret, ts)
    sep = "&" if "?" in webhook_url else "?"
    return f"{webhook_url}{sep}timestamp={ts}&sign={sign}"


def feishu_timestamp(now: Optional[float] = None) -> str:
    return str(int(time.time() if now is None else now))


def feishu_sign(secret: str, timestamp: str) -> str:
    """飞书自定义机器人签名：HmacSHA256("", key=timestamp + "\\n" + secret)，Base64。"""
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def webhook_signature(body: bytes, secret: str) -> str:
    """通用 webhook HMAC-SHA256（十六进制）"""
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


# ==================== 消息格式 ====================

def _fv(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _event_label(payload: Dict[str, Any]) -> str:
    event = str(payload.get("event") or "firing").lower()
    return {"firing": "触发", "resolved": "已恢复", "test": "测试"}.get(event, event)


def _message_title(payload: Dict[str, Any]) -> str:
    rule_name = payload.get("rule_name") or payload.get("name") or "告警"
    return f"[CrawloPilot 告警][{_event_label(payload)}] {rule_name}"


def _message_lines(payload: Dict[str, Any]) -> List[str]:
    severity = payload.get("severity") or "warning"
    status = payload.get("status") or ("resolved" if payload.get("event") == "resolved" else "firing")
    status_label = "已恢复" if status == "resolved" else "触发中"
    lines = [
        f"规则：{payload.get('rule_name') or '-'}（{payload.get('rule_type') or '-'}）",
        f"级别：{severity}",
        f"状态：{status_label}",
        f"对象：{payload.get('target_name') or '-'}",
        f"消息：{payload.get('message') or '-'}",
    ]
    if payload.get("occurrence_count"):
        lines.append(f"命中次数：{payload.get('occurrence_count')}")
    if payload.get("first_seen_at"):
        lines.append(f"首次时间：{_fv(payload.get('first_seen_at'))}")
    if payload.get("last_seen_at"):
        lines.append(f"最近时间：{_fv(payload.get('last_seen_at'))}")
    if payload.get("resolved_at"):
        lines.append(f"恢复时间：{_fv(payload.get('resolved_at'))}")
    lines.append(f"时间：{_fv(payload.get('occurred_at'))}")
    return lines


def _message_text(payload: Dict[str, Any]) -> str:
    return _message_title(payload) + "\n" + "\n".join(_message_lines(payload))


def format_dingtalk_message(payload: Dict[str, Any]) -> Dict[str, Any]:
    title = _message_title(payload)
    lines = _message_lines(payload)
    return {
        "msgtype": "markdown",
        "markdown": {
            "title": title,
            "text": f"## {title}\n\n" + "\n".join(f"- {line}" for line in lines),
        },
    }


def format_feishu_message(payload: Dict[str, Any]) -> Dict[str, Any]:
    return {"msg_type": "text", "content": {"text": _message_text(payload)}}


def format_wecom_message(payload: Dict[str, Any]) -> Dict[str, Any]:
    title = _message_title(payload)
    lines = _message_lines(payload)
    return {
        "msgtype": "markdown",
        "markdown": {"content": f"## {title}\n" + "\n".join(f"> {line}" for line in lines)},
    }


def format_webhook_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    event = str(payload.get("event") or "firing").lower()
    record = {
        "id": payload.get("record_id"),
        "rule_id": payload.get("rule_id"),
        "rule_name": payload.get("rule_name"),
        "rule_type": payload.get("rule_type"),
        "event_type": payload.get("event_type") or payload.get("rule_type"),
        "severity": payload.get("severity"),
        "status": payload.get("status") or ("resolved" if event == "resolved" else "firing"),
        "target_id": payload.get("target_id"),
        "target_name": payload.get("target_name"),
        "message": payload.get("message"),
        "occurrence_count": payload.get("occurrence_count"),
        "first_seen_at": _fv(payload.get("first_seen_at")) if payload.get("first_seen_at") else None,
        "last_seen_at": _fv(payload.get("last_seen_at")) if payload.get("last_seen_at") else None,
        "resolved_at": _fv(payload.get("resolved_at")) if payload.get("resolved_at") else None,
        "created_at": _fv(payload.get("created_at")) if payload.get("created_at") else None,
    }
    return {
        "event": f"alert.{event}",
        "source": "crawlopilot",
        "sent_at": _fv(payload.get("occurred_at") or cn_now()),
        "record": record,
        "rule_snapshot": payload.get("rule_snapshot"),
    }


def format_email_message(payload: Dict[str, Any], from_addr: str, to_addrs: List[str]) -> MIMEText:
    subject = _message_title(payload)
    msg = MIMEText(_message_text(payload), "plain", "utf-8")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = from_addr
    msg["To"] = ", ".join(to_addrs)
    return msg


# ==================== HTTP / SMTP 发送 ====================

def _check_messenger_response(text: str, channel_type: str) -> None:
    if not text:
        return
    try:
        data = json.loads(text)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    code = None
    if channel_type in ("dingtalk", "wecom"):
        code = data.get("errcode")
    elif channel_type == "feishu":
        code = data.get("StatusCode", data.get("code"))
    if code not in (None, 0, "0"):
        msg = data.get("errmsg") or data.get("StatusMessage") or data.get("msg") or data
        raise ChannelSendError(f"渠道返回错误 code={code}: {msg}")


def _post_json(url: str, body: Dict[str, Any], headers: Optional[Dict[str, str]] = None,
               timeout: float = 10, channel_type: str = "") -> str:
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    hdrs = {"Content-Type": "application/json; charset=utf-8"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=raw, headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            text = resp.read().decode("utf-8", errors="replace")
            if status and int(status) >= 400:
                raise ChannelSendError(f"HTTP {status}: {text[:300]}")
    except ChannelSendError:
        raise
    except Exception as e:
        raise ChannelSendError(f"HTTP 请求失败: {e}") from e
    if channel_type:
        _check_messenger_response(text, channel_type)
    return text


def _send_dingtalk(cfg: Dict[str, Any], payload: Dict[str, Any], timeout: float) -> None:
    url = cfg.get("webhook_url")
    if not url:
        raise ChannelSendError("钉钉渠道缺少 webhook_url")
    if cfg.get("secret"):
        url = sign_dingtalk_url(url, str(cfg["secret"]))
    body = format_dingtalk_message(payload)
    _post_json(url, body, timeout=timeout, channel_type="dingtalk")


def _send_feishu(cfg: Dict[str, Any], payload: Dict[str, Any], timeout: float) -> None:
    url = cfg.get("webhook_url")
    if not url:
        raise ChannelSendError("飞书渠道缺少 webhook_url")
    body = format_feishu_message(payload)
    if cfg.get("secret"):
        ts = feishu_timestamp()
        body["timestamp"] = ts
        body["sign"] = feishu_sign(str(cfg["secret"]), ts)
    _post_json(url, body, timeout=timeout, channel_type="feishu")


def _send_wecom(cfg: Dict[str, Any], payload: Dict[str, Any], timeout: float) -> None:
    url = cfg.get("webhook_url")
    if not url:
        raise ChannelSendError("企微渠道缺少 webhook_url")
    body = format_wecom_message(payload)
    _post_json(url, body, timeout=timeout, channel_type="wecom")


def _send_webhook(cfg: Dict[str, Any], payload: Dict[str, Any], timeout: float) -> None:
    url = cfg.get("url")
    if not url:
        raise ChannelSendError("webhook 渠道缺少 url")
    body = format_webhook_payload(payload)
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers: Dict[str, str] = {}
    secret = cfg.get("secret")
    if secret:
        ts = str(int(time.time()))
        headers["X-CrawloPilot-Timestamp"] = ts
        headers["X-CrawloPilot-Signature"] = "sha256=" + webhook_signature(raw, str(secret))
    req = urllib.request.Request(
        url, data=raw, method="POST",
        headers={"Content-Type": "application/json; charset=utf-8", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status and int(status) >= 400:
                text = resp.read().decode("utf-8", errors="replace")
                raise ChannelSendError(f"HTTP {status}: {text[:300]}")
    except ChannelSendError:
        raise
    except Exception as e:
        raise ChannelSendError(f"HTTP 请求失败: {e}") from e


def _send_email(cfg: Dict[str, Any], payload: Dict[str, Any], timeout: float) -> None:
    host = cfg.get("host")
    port = int(cfg.get("port") or 25)
    from_addr = cfg.get("from_addr") or cfg.get("username") or "crawlopilot@localhost"
    to_addrs = cfg.get("to_addrs") or []
    if not host or not to_addrs:
        raise ChannelSendError("邮件渠道配置不完整（host / to_addrs）")
    msg = format_email_message(payload, from_addr, to_addrs)
    use_ssl = bool(cfg.get("use_ssl"))
    use_starttls = bool(cfg.get("use_starttls"))
    smtp = None
    try:
        if use_ssl:
            smtp = smtplib.SMTP_SSL(host, port, timeout=timeout)
        else:
            smtp = smtplib.SMTP(host, port, timeout=timeout)
        if use_starttls and not use_ssl:
            try:
                smtp.ehlo()
            except Exception:
                pass
            smtp.starttls()
            try:
                smtp.ehlo()
            except Exception:
                pass
        if cfg.get("username"):
            smtp.login(cfg.get("username"), cfg.get("password") or "")
        smtp.sendmail(from_addr, list(to_addrs), msg.as_string())
    except ChannelSendError:
        raise
    except Exception as e:
        raise ChannelSendError(f"SMTP 发送失败: {e}") from e
    finally:
        if smtp is not None:
            try:
                smtp.quit()
            except Exception:
                try:
                    smtp.close()
                except Exception:
                    pass


def send_channel_payload(channel, payload: Dict[str, Any], timeout: Optional[float] = None) -> None:
    """按渠道类型发送一条通知；失败抛 ChannelSendError（由 outbox 重试或测试接口返回）。"""
    ch_type = normalize_channel_type(getattr(channel, "channel_type", channel))
    cfg = decrypt_channel_config(channel)
    t = timeout if timeout is not None else float(cfg.get("timeout") or 10)
    if ch_type == "dingtalk":
        _send_dingtalk(cfg, payload, t)
    elif ch_type == "feishu":
        _send_feishu(cfg, payload, t)
    elif ch_type == "wecom":
        _send_wecom(cfg, payload, t)
    elif ch_type == "email":
        _send_email(cfg, payload, t)
    elif ch_type == "webhook":
        _send_webhook(cfg, payload, t)
    else:  # pragma: no cover
        raise ChannelSendError(f"不支持的通道类型: {ch_type}")


def build_test_payload(channel) -> Dict[str, Any]:
    now = cn_now()
    return {
        "event": "test",
        "record_id": None,
        "rule_id": None,
        "rule_name": f"测试通知（{getattr(channel, 'name', '')}）",
        "rule_type": "test",
        "event_type": "test",
        "severity": "info",
        "status": "firing",
        "target_id": None,
        "target_name": "-",
        "message": "这是一条来自 CrawloPilot 的渠道测试通知",
        "occurrence_count": 1,
        "first_seen_at": now,
        "last_seen_at": now,
        "resolved_at": None,
        "created_at": now,
        "occurred_at": now,
        "rule_snapshot": {"name": "测试通知", "severity": "info"},
    }
