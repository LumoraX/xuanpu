"""邮件：传输协议、SMTP 实现、成文与事务邮件（L11 设计稿第 5.5 节）。

- ``EmailTransport``：发一封纯文本信，失败抛 ``DeliveryError(code, retryable)``；错误码是短码，
  不存供应商原文（异常链里保留原异常，日志里看得到，不进文档与事件）。
- ``SmtpTransport``：``aiosmtplib``；口令只以 ``SecretVault`` 里的名字出现在配置里，
  发送那一刻才解出。
- ``SmtpTransactionalMail``：注册验证、找回口令这类事务邮件（``TransactionalMail``）。它没有作用域
  （收信人可能还不是主人），所以不经主人的闸门、不计数；没配发信时抛 ``EmailNotConfiguredError``。
"""

from __future__ import annotations

import re
from email.message import EmailMessage
from typing import TYPE_CHECKING, Any, Literal, Protocol

import aiosmtplib
from ulid import ULID

from server.kernel.errors import PlatformError, SecretMissingError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from server.kernel.config_sections.notify import SmtpSection
    from server.kernel.notify.ports import TransactionalMail
    from server.kernel.secrets import SecretVault

BODY_LIMIT = 2000
"""邮件里每条正文最多多少字。"""
_ID_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")


class DeliveryError(Exception):
    """一次投递失败：短错误码与能不能重试。"""

    def __init__(self, code: str, *, retryable: bool) -> None:
        """记下错误码与是否可重试。"""
        super().__init__(code)
        self.code = code
        self.retryable = retryable


class EmailNotConfiguredError(PlatformError):
    """没配发信（``v1.notify.smtp``）。"""

    code = "email_not_configured"
    status = 503


class EmailSendFailedError(PlatformError):
    """事务邮件没发出去（SMTP 连不上、拒收等）；``reason`` 是投递错误的短码。"""

    code = "email_send_failed"
    status = 503


class EmailTransport(Protocol):
    """发一封纯文本邮件。"""

    async def send(self, *, to: str, subject: str, text: str, message_id: str) -> None:
        """发出；失败抛 ``DeliveryError``。"""
        ...


def message_id(key: str, from_address: str) -> str:
    """``Message-ID``：``<key@发件域>``，key 里不安全的字符换成点；同一投递重复可辨认。"""
    domain = from_address.rsplit("@", 1)[-1]
    return f"<{_ID_UNSAFE.sub('.', key)}@{domain}>"


def _english(locale: str) -> bool:
    """主人语言不是中文时用英文。"""
    return not locale.lower().startswith("zh")


def compose_mail(*, locale: str, items: Sequence[tuple[str, str]],
                 link: str) -> tuple[str, str]:
    """成文：``items`` 是（标题, 正文）；一条时主题是标题，多条时是「静默时段里有 N 件事」。

    正文每条截到 ``BODY_LIMIT`` 字，末尾附回到玄圃的链接。返回（主题, 正文）。
    """
    if not items:
        raise ValueError("没有要发的通知")
    en = _english(locale)
    if len(items) == 1:
        subject = f"{'Xuanpu: ' if en else '玄圃：'}{items[0][0]}"
    else:
        subject = (f"Xuanpu: {len(items)} things while you were away" if en
                   else f"玄圃：静默时段里有 {len(items)} 件事")
    parts = [f"{title}\n{body[:BODY_LIMIT]}" for title, body in items]
    back = f"Back to Xuanpu: {link}" if en else f"回到玄圃：{link}"
    return subject, "\n\n".join([*parts, back])


def classify(exc: BaseException) -> DeliveryError:
    """把发信时的异常归成短错误码（顺序要紧：先认登录、再认应答码、再认连接）。"""
    if isinstance(exc, SecretMissingError):
        return DeliveryError("secret_missing", retryable=False)
    if isinstance(exc, aiosmtplib.SMTPAuthenticationError):
        return DeliveryError("auth", retryable=False)
    if isinstance(exc, aiosmtplib.SMTPRecipientsRefused):
        codes = [r.code for r in exc.recipients]
        temporary = bool(codes) and all(400 <= c < 500 for c in codes)
        return _by_code(450 if temporary else 550)
    if isinstance(exc, aiosmtplib.SMTPResponseException):
        return _by_code(exc.code)
    if isinstance(exc, (aiosmtplib.SMTPTimeoutError, aiosmtplib.SMTPConnectError,
                        aiosmtplib.SMTPServerDisconnected, TimeoutError, OSError)):
        return DeliveryError("unavailable", retryable=True)
    if isinstance(exc, aiosmtplib.SMTPNotSupported):
        return DeliveryError("unsupported", retryable=False)
    return DeliveryError("smtp_error", retryable=False)


def _by_code(code: int) -> DeliveryError:
    """按 SMTP 应答码：4xx 暂时失败可重试，其余算拒收。"""
    if 400 <= code < 500:
        return DeliveryError("temporary", retryable=True)
    return DeliveryError("rejected", retryable=False)


class SmtpTransport:
    """满足 ``EmailTransport``：经 ``aiosmtplib`` 发；``send`` 可注入（测试不开网络）。"""

    def __init__(self, section: SmtpSection, vault: SecretVault, *,
                 send: Callable[..., Awaitable[Any]] = aiosmtplib.send) -> None:
        """记下配置、保管库与发送函数；构造时不读口令。"""
        self._section = section
        self._vault = vault
        self._send = send

    @property
    def from_address(self) -> str:
        """发件人地址。"""
        return self._section.from_address

    async def _password(self) -> str | None:
        """发送那一刻从保管库解出口令；没配口令名就不登录。"""
        name = self._section.password_secret
        if name is None:
            return None
        return await self._vault.get(self._section.password_tenant, name)

    async def send(self, *, to: str, subject: str, text: str, message_id: str) -> None:
        """发一封纯文本信；任何失败都归成 ``DeliveryError``（保留异常链）。"""
        section = self._section
        message = EmailMessage()
        message["From"] = section.from_address
        message["To"] = to
        message["Subject"] = subject
        message["Message-ID"] = message_id
        message.set_content(text, charset="utf-8")
        try:
            await self._send(
                message, hostname=section.host, port=section.port,
                username=section.username, password=await self._password(),
                use_tls=section.use_tls,
                start_tls=False if section.use_tls else section.starttls,
                timeout=section.timeout_seconds)
        except DeliveryError:
            raise
        except Exception as exc:
            raise classify(exc) from exc


class SmtpTransactionalMail:
    """满足 ``TransactionalMail``：用同一套发信通道发事务邮件。"""

    def __init__(self, transport: EmailTransport | None, *, from_address: str) -> None:
        """``transport`` 为空表示没配发信。"""
        self._transport = transport
        self._from = from_address

    async def send(self, to: str, subject: str, body: str, *,
                   purpose: Literal["verify_email", "reset_password", "invite"]) -> None:
        """发一封；收件人不像邮箱抛 ``ValueError``，没配发信抛 ``EmailNotConfiguredError``，
        发送失败抛 ``EmailSendFailedError``（503，保留异常链；调用方按平台错误处理，不会成 500）。
        """
        if "@" not in to.strip("@") or any(c.isspace() for c in to):
            raise ValueError(f"收件人 {to!r} 不像邮箱")
        if self._transport is None:
            raise EmailNotConfiguredError("没有配置发信（v1.notify.smtp），发不了邮件")
        try:
            await self._transport.send(to=to, subject=subject, text=body,
                                       message_id=message_id(f"{purpose}.{ULID()}", self._from))
        except DeliveryError as exc:
            raise EmailSendFailedError(f"事务邮件没发出去：{exc.code}") from exc


if TYPE_CHECKING:

    def _conforms_mail(mail: SmtpTransactionalMail) -> TransactionalMail:
        """静态检查：满足 ``TransactionalMail``。"""
        return mail

    def _conforms_transport(transport: SmtpTransport) -> EmailTransport:
        """静态检查：满足 ``EmailTransport``。"""
        return transport


__all__ = ["BODY_LIMIT", "DeliveryError", "EmailNotConfiguredError", "EmailTransport",
           "SmtpTransactionalMail", "SmtpTransport", "classify", "compose_mail", "message_id"]
