"""邮件传输、成文、错误归类与配置段测试（L11 设计稿第 5.5 节）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import aiosmtplib
import pytest
from pydantic import ValidationError

from server.kernel.config_sections.notify import NotifySection, SmtpSection
from server.kernel.errors import SecretMissingError
from server.kernel.notify.email import (
    DeliveryError,
    EmailNotConfiguredError,
    EmailSendFailedError,
    SmtpTransactionalMail,
    SmtpTransport,
    classify,
    compose_mail,
    message_id,
)
from tests.fakes.secrets import MemorySecretVault

if TYPE_CHECKING:
    from email.message import EmailMessage

SECTION = SmtpSection(host="smtp.example.com", username="bot", password_secret="smtp-pw",  # noqa: S106
                      from_address="noreply@xuanpu.example")


class RecordingSend:
    """记下 ``aiosmtplib.send`` 的调用；可让它抛指定异常。"""

    def __init__(self, error: BaseException | None = None) -> None:
        """可选的异常。"""
        self.calls: list[tuple[EmailMessage, dict[str, Any]]] = []
        self.error = error

    async def __call__(self, message: EmailMessage, **kwargs: Any) -> None:
        """记下或抛出。"""
        self.calls.append((message, kwargs))
        if self.error is not None:
            raise self.error


class CountingVault(MemorySecretVault):
    """数一数口令被读了几次。"""

    def __init__(self) -> None:
        """空库，计数从 0 起。"""
        super().__init__()
        self.reads = 0

    async def get(self, tenant_id: str, name: str) -> str:
        """读一次记一次。"""
        self.reads += 1
        return await super().get(tenant_id, name)


async def test_smtp_builds_message_and_reads_password_at_send() -> None:
    """构造时不读口令；发送时从保管库运营方名下解出，按配置连 587 + STARTTLS。"""
    vault = CountingVault()
    await vault.put("operator", "smtp-pw", "pw", actor="test")
    send = RecordingSend()
    transport = SmtpTransport(SECTION, vault, send=send)
    assert vault.reads == 0
    await transport.send(to="a@example.com", subject="玄圃：标题", text="正文",
                         message_id="<ntf.email@xuanpu.example>")
    assert vault.reads == 1
    message, kwargs = send.calls[0]
    assert kwargs == {"hostname": "smtp.example.com", "port": 587, "username": "bot",
                      "password": "pw", "use_tls": False, "start_tls": True, "timeout": 10.0}
    assert (message["To"], message["From"], message["Subject"], message["Message-ID"]) == (
        "a@example.com", "noreply@xuanpu.example", "玄圃：标题", "<ntf.email@xuanpu.example>")
    assert message.get_content().strip() == "正文"


async def test_missing_password_secret_is_not_retryable() -> None:
    """口令名配了但保管库里没有：不可重试的 secret_missing。"""
    transport = SmtpTransport(SECTION, MemorySecretVault(), send=RecordingSend())
    with pytest.raises(DeliveryError) as caught:
        await transport.send(to="a@example.com", subject="s", text="t", message_id="<x@y>")
    assert (caught.value.code, caught.value.retryable) == ("secret_missing", False)


async def test_transport_wraps_errors_with_chain() -> None:
    """连接断了：可重试的 unavailable，原异常留在链上。"""
    vault = MemorySecretVault()
    await vault.put("operator", "smtp-pw", "pw", actor="test")
    error = aiosmtplib.SMTPServerDisconnected("gone")
    transport = SmtpTransport(SECTION, vault, send=RecordingSend(error))
    with pytest.raises(DeliveryError) as caught:
        await transport.send(to="a@example.com", subject="s", text="t", message_id="<x@y>")
    assert (caught.value.code, caught.value.retryable) == ("unavailable", True)
    assert caught.value.__cause__ is error


@pytest.mark.parametrize(("exc", "code", "retryable"), [
    (SecretMissingError("x"), "secret_missing", False),
    (aiosmtplib.SMTPAuthenticationError(535, "bad"), "auth", False),
    (aiosmtplib.SMTPRecipientsRefused([aiosmtplib.SMTPRecipientRefused(550, "no", "a@b")]),
     "rejected", False),
    (aiosmtplib.SMTPRecipientsRefused([aiosmtplib.SMTPRecipientRefused(450, "busy", "a@b")]),
     "temporary", True),
    (aiosmtplib.SMTPSenderRefused(553, "no", "x@y"), "rejected", False),
    (aiosmtplib.SMTPDataError(451, "later"), "temporary", True),
    (aiosmtplib.SMTPDataError(554, "spam"), "rejected", False),
    (aiosmtplib.SMTPConnectError("refused"), "unavailable", True),
    (aiosmtplib.SMTPTimeoutError("slow"), "unavailable", True),
    (aiosmtplib.SMTPServerDisconnected("gone"), "unavailable", True),
    (OSError("net"), "unavailable", True),
    (TimeoutError(), "unavailable", True),
    (aiosmtplib.SMTPNotSupported("no starttls"), "unsupported", False),
    (aiosmtplib.SMTPException("odd"), "smtp_error", False),
])
def test_error_mapping(exc: BaseException, code: str, retryable: bool) -> None:
    """每类异常归成短码与能否重试。"""
    err = classify(exc)
    assert (err.code, err.retryable) == (code, retryable)


async def test_implicit_tls_disables_starttls() -> None:
    """465 端口：use_tls 时不再 STARTTLS；没配口令名就不登录、不读保管库。"""
    section = SmtpSection(host="h", port=465, use_tls=True, from_address="a@b.c")
    send = RecordingSend()
    vault = CountingVault()
    await SmtpTransport(section, vault, send=send).send(
        to="a@example.com", subject="s", text="t", message_id="<x@b.c>")
    kwargs = send.calls[0][1]
    assert (kwargs["use_tls"], kwargs["start_tls"], kwargs["password"]) == (True, False, None)
    assert vault.reads == 0


def test_compose_mail_locales_and_truncation() -> None:
    """一条：主题是标题，正文截到 2,000 字；英文主人用英文；多条列出件数。"""
    subject, text = compose_mail(locale="zh-CN", items=[("标题", "字" * 3000)],
                                 link="http://x/")
    assert subject == "玄圃：标题"
    assert text.count("字") == 2000 and text.endswith("回到玄圃：http://x/")
    subject_en, text_en = compose_mail(locale="en", items=[("A", "b"), ("C", "d")],
                                       link="http://x/")
    assert subject_en == "Xuanpu: 2 things while you were away"
    assert "A\nb" in text_en and text_en.endswith("Back to Xuanpu: http://x/")
    assert compose_mail(locale="zh-CN", items=[("a", ""), ("b", ""), ("c", "")],
                        link="l")[0] == "玄圃：静默时段里有 3 件事"
    with pytest.raises(ValueError, match="没有"):
        compose_mail(locale="zh-CN", items=[], link="l")


def test_message_id_sanitized() -> None:
    """key 里的冒号等换成点，域名取发件人的。"""
    assert message_id("ntf_01:email", "noreply@xuanpu.example") == (
        "<ntf_01.email@xuanpu.example>")


async def test_transactional_not_configured_raises() -> None:
    """没配发信：事务邮件抛 EmailNotConfiguredError（503），不悄悄丢。"""
    mail = SmtpTransactionalMail(None, from_address="noreply@xuanpu.example")
    with pytest.raises(EmailNotConfiguredError):
        await mail.send("a@example.com", "s", "b", purpose="verify_email")


async def test_transactional_send_failure_is_platform_error() -> None:
    """发信失败：事务邮件抛 EmailSendFailedError（503，保留投递错误），不成 500。"""
    vault = MemorySecretVault()
    await vault.put("operator", "smtp-pw", "pw", actor="test")
    transport = SmtpTransport(SECTION, vault,
                              send=RecordingSend(aiosmtplib.SMTPServerDisconnected("down")))
    mail = SmtpTransactionalMail(transport, from_address="noreply@xuanpu.example")
    with pytest.raises(EmailSendFailedError) as caught:
        await mail.send("a@example.com", "s", "b", purpose="reset_password")
    assert caught.value.status == 503
    assert isinstance(caught.value.__cause__, DeliveryError)


def test_section_defaults_and_forbid_extra() -> None:
    """默认不配发信；拼错的键报错；发件人要像邮箱。"""
    assert NotifySection().smtp is None
    assert NotifySection().public_base_url == "http://localhost:8000"
    assert (SECTION.port, SECTION.starttls, SECTION.password_tenant, SECTION.timeout_seconds) == (
        587, True, "operator", 10.0)
    with pytest.raises(ValidationError):
        NotifySection.model_validate({"smpt": {}})
    with pytest.raises(ValidationError):
        SmtpSection(host="h", from_address="not-an-address")
