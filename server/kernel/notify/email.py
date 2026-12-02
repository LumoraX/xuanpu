"""邮件：传输协议、SMTP 实现、成文与事务邮件（L11 设计稿第 5.5 节）。

- ``EmailTransport``：发一封纯文本信，失败抛 ``DeliveryError(code, retryable)``；错误码是短码，
  不存供应商原文（异常链里保留原异常，日志里看得到，不进文档与事件）。
- ``SmtpTransport``：``aiosmtplib``；口令只以 ``SecretVault`` 里的名字出现在配置里，
  发送那一刻才解出。
- ``SmtpTransactionalMail``：注册验证、找回口令这类事务邮件（``TransactionalMail``）。它没有作用域
  （收信人可能还不是主人），所以不经主人的闸门、不计数；没配发信时抛 ``EmailNotConfiguredError``。
"""

from __future__ import annotations

import logging
import re
from email.message import EmailMessage
from email.utils import getaddresses
from typing import TYPE_CHECKING, Any, Literal, Protocol

import aiosmtplib
from ulid import ULID

from server.kernel.errors import PlatformError, SecretMissingError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.kernel.config_sections.notify import SmtpSection
    from server.kernel.notify.ports import TransactionalMail
    from server.kernel.secrets import SecretVault

logger = logging.getLogger(__name__)

BODY_LIMIT = 2000
"""邮件里每条正文最多多少字。"""
_ID_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")


class DeliveryError(Exception):
    """一次投递失败：短错误码、能不能重试、结果是否不明。

    ``outcome_unknown`` 为真表示信的正文已经交给了服务器才出错（超时、断线）：服务器可能已经收下，
    不能重发，投递按结果不明收口。
    """

    def __init__(self, code: str, *, retryable: bool, outcome_unknown: bool = False) -> None:
        """记下错误码、是否可重试、结果是否不明（不明的一定不可重试）。"""
        super().__init__(code)
        self.code = code
        self.retryable = retryable and not outcome_unknown
        self.outcome_unknown = outcome_unknown


class TransactionalMailError(PlatformError):
    """事务邮件没发出去的总类：调用方（如找回口令）只认这一类，存储等别的错误照常上抛。"""

    code = "email_send_failed"
    status = 503


class EmailNotConfiguredError(TransactionalMailError):
    """没配发信（``v1.notify.smtp``）。"""

    code = "email_not_configured"


class EmailSendFailedError(TransactionalMailError):
    """事务邮件没发出去（SMTP 连不上、拒收、结果不明等）。"""

    code = "email_send_failed"


class EmailAddressRejectedError(EmailSendFailedError, ValueError):
    """收件人不是恰好一个合格的邮箱地址；同时是 ``ValueError``（事务邮件契约要求）。"""

    code = "email_address_rejected"
    status = 400


_ADDRESS_FORBIDDEN = frozenset(',;<>"')


def check_recipient(to: str) -> str:
    """收件人必须恰好是一个裸地址：不含 ``,;<>"`` 与空白，``getaddresses`` 解出恰好一个且就是它。

    不合格抛不可重试的 ``DeliveryError("bad_address")``，免得一个字段在 SMTP 里变成几个收件人。
    """
    parsed = getaddresses([to])
    if (not to or any(c in _ADDRESS_FORBIDDEN or c.isspace() for c in to)
            or len(parsed) != 1 or parsed[0][1] != to or "@" not in to.strip("@")):
        raise DeliveryError("bad_address", retryable=False)
    return to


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


class SmtpClient(Protocol):
    """``aiosmtplib.SMTP`` 里本模块用到的那几步（测试换成假的，逐步摆布失败点）。"""

    async def connect(self) -> Any:
        """连上（含 EHLO 与按配置的 STARTTLS）。"""
        ...

    async def login(self, username: str, password: str) -> Any:
        """登录。"""
        ...

    async def mail(self, sender: str, /) -> Any:
        """``MAIL FROM``。"""
        ...

    async def rcpt(self, recipient: str, /) -> Any:
        """``RCPT TO``。"""
        ...

    async def data(self, message: bytes, /) -> Any:
        """``DATA`` 与正文。"""
        ...

    async def quit(self) -> Any:
        """``QUIT``。"""
        ...

    def close(self) -> None:
        """断开。"""
        ...


def build_message(*, sender: str, to: str, subject: str, text: str, message_id: str) -> bytes:
    """成信：主题里的回车换行换成空格；头部不合法（``ValueError``）归成不可重试的 ``bad_message``。"""
    message = EmailMessage()
    try:
        message["From"] = sender
        message["To"] = to
        message["Subject"] = " ".join(subject.splitlines())
        message["Message-ID"] = message_id
        message.set_content(text, charset="utf-8")
        return message.as_bytes()
    except ValueError as exc:
        raise DeliveryError("bad_message", retryable=False) from exc


class SmtpTransport:
    """满足 ``EmailTransport``：经 ``aiosmtplib.SMTP`` 逐步发；``client`` 可注入（测试不开网络）。

    连接、登录、``MAIL``、``RCPT`` 出错时信还没交出去，按 ``classify`` 归类（连不上可重试）；
    ``DATA`` 之后出错，服务器明确拒收（带应答码）照样归类，超时、断线等则结果不明、不重发。
    """

    def __init__(self, section: SmtpSection, vault: SecretVault, *,
                 client: Callable[..., SmtpClient] = aiosmtplib.SMTP) -> None:
        """记下配置、保管库与造客户端的函数；构造时不读口令。"""
        self._section = section
        self._vault = vault
        self._client = client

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
        """发一封纯文本信给恰好一个收件人；失败都归成 ``DeliveryError``（保留异常链）。"""
        section = self._section
        address = check_recipient(to)
        payload = build_message(sender=section.from_address, to=address, subject=subject,
                                text=text, message_id=message_id)
        smtp = self._client(hostname=section.host, port=section.port, use_tls=section.use_tls,
                            start_tls=False if section.use_tls else section.starttls,
                            timeout=section.timeout_seconds)
        try:
            await self._envelope(smtp, address)
        except Exception as exc:
            smtp.close()
            raise classify(exc) from exc
        try:
            await smtp.data(payload)
        except aiosmtplib.SMTPResponseException as exc:
            smtp.close()
            raise classify(exc) from exc  # 服务器明确答了拒收：没收下
        except Exception as exc:
            smtp.close()
            # 正文已经交出去才出错：服务器可能已经收下，不重发
            raise DeliveryError("after_data", retryable=False, outcome_unknown=True) from exc
        await self._quit(smtp)

    async def _envelope(self, smtp: SmtpClient, address: str) -> None:
        """连上、登录（配了口令名时）、``MAIL FROM``、``RCPT TO``（只有这一个收件人）。"""
        await smtp.connect()
        username, password = self._section.username, await self._password()
        if username is not None and password is not None:
            await smtp.login(username, password)
        await smtp.mail(self._section.from_address)
        await smtp.rcpt(address)

    async def _quit(self, smtp: SmtpClient) -> None:
        """信已收下，礼貌地 ``QUIT``；这一步出错不影响结果，只记一条日志并断开。"""
        try:
            await smtp.quit()
        except Exception:
            logger.warning("信已发出，SMTP QUIT 出错，直接断开", exc_info=True)
            smtp.close()


class SmtpTransactionalMail:
    """满足 ``TransactionalMail``：用同一套发信通道发事务邮件。"""

    def __init__(self, transport: EmailTransport | None, *, from_address: str) -> None:
        """``transport`` 为空表示没配发信。"""
        self._transport = transport
        self._from = from_address

    async def send(self, to: str, subject: str, body: str, *,
                   purpose: Literal["verify_email", "reset_password", "invite"]) -> None:
        """发一封；收件人不是恰好一个合格地址抛 ``EmailAddressRejectedError``（也是 ``ValueError``），
        没配发信抛 ``EmailNotConfiguredError``，发送失败抛 ``EmailSendFailedError``（保留异常链）；
        三者都是 ``TransactionalMailError``。
        """
        try:
            check_recipient(to)
        except DeliveryError as exc:
            raise EmailAddressRejectedError(f"收件人 {to!r} 不像邮箱") from exc
        if self._transport is None:
            raise EmailNotConfiguredError("没有配置发信（v1.notify.smtp），发不了邮件")
        try:
            await self._transport.send(to=to, subject=subject, text=body,
                                       message_id=message_id(f"{purpose}.{ULID()}", self._from))
        except DeliveryError as exc:
            if exc.code == "bad_address":
                raise EmailAddressRejectedError(f"收件人 {to!r} 不像邮箱") from exc
            raise EmailSendFailedError(f"事务邮件没发出去：{exc.code}") from exc


if TYPE_CHECKING:

    def _conforms_mail(mail: SmtpTransactionalMail) -> TransactionalMail:
        """静态检查：满足 ``TransactionalMail``。"""
        return mail

    def _conforms_transport(transport: SmtpTransport) -> EmailTransport:
        """静态检查：满足 ``EmailTransport``。"""
        return transport


__all__ = ["BODY_LIMIT", "DeliveryError", "EmailAddressRejectedError", "EmailNotConfiguredError",
           "EmailSendFailedError", "EmailTransport", "SmtpClient", "SmtpTransactionalMail",
           "SmtpTransport", "TransactionalMailError", "build_message", "check_recipient",
           "classify", "compose_mail", "message_id"]
