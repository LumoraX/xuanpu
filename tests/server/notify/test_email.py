"""邮件传输、成文、错误归类与配置段测试（L11 设计稿第 5.5 节）。"""

from __future__ import annotations

from email import message_from_bytes
from email.policy import default
from typing import TYPE_CHECKING, Any, cast

import aiosmtplib
import pytest
from pydantic import ValidationError

from server.kernel.config_sections.notify import NotifySection, SmtpSection
from server.kernel.errors import SecretMissingError
from server.kernel.notify.email import (
    DeliveryError,
    EmailAddressRejectedError,
    EmailNotConfiguredError,
    EmailSendFailedError,
    SmtpTransactionalMail,
    SmtpTransport,
    build_message,
    check_recipient,
    classify,
    compose_mail,
    message_id,
)
from tests.fakes.secrets import MemorySecretVault

if TYPE_CHECKING:
    from email.message import EmailMessage

SECTION = SmtpSection(host="smtp.example.com", username="bot", password_secret="smtp-pw",  # noqa: S106
                      from_address="noreply@xuanpu.example")


class FakeSmtp:
    """逐步记下 SMTP 会话的假客户端；``fail`` 指定在哪一步抛什么。"""

    def __init__(self, fail: dict[str, BaseException] | None = None, **kwargs: Any) -> None:
        """记下构造参数与要失败的步骤。"""
        self.kwargs = kwargs
        self.fail = fail or {}
        self.steps: list[tuple[str, Any]] = []
        self.closed = False

    def _step(self, name: str, arg: Any = None) -> None:
        """记一步；该失败就抛。"""
        self.steps.append((name, arg))
        if name in self.fail:
            raise self.fail[name]

    async def connect(self) -> None:
        """连上。"""
        self._step("connect")

    async def login(self, username: str, password: str) -> None:
        """登录。"""
        self._step("login", (username, password))

    async def mail(self, sender: str, /) -> None:
        """MAIL FROM。"""
        self._step("mail", sender)

    async def rcpt(self, recipient: str, /) -> None:
        """RCPT TO。"""
        self._step("rcpt", recipient)

    async def data(self, message: bytes, /) -> None:
        """DATA。"""
        self._step("data", message)

    async def quit(self) -> None:
        """QUIT。"""
        self._step("quit")

    def close(self) -> None:
        """断开。"""
        self.closed = True


class SmtpFactory:
    """造 ``FakeSmtp`` 并记下造过的。"""

    def __init__(self, fail: dict[str, BaseException] | None = None) -> None:
        """可选的失败点。"""
        self.fail = fail
        self.clients: list[FakeSmtp] = []

    def __call__(self, **kwargs: Any) -> FakeSmtp:
        """造一个。"""
        client = FakeSmtp(self.fail, **kwargs)
        self.clients.append(client)
        return client

    def message(self) -> EmailMessage:
        """第一个客户端 DATA 交出的信。"""
        raw = next(arg for name, arg in self.clients[0].steps if name == "data")
        return cast("EmailMessage", message_from_bytes(raw, policy=default))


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
    """构造时不读口令；发送时从保管库运营方名下解出，按配置连 587 + STARTTLS，逐步发。"""
    vault = CountingVault()
    await vault.put("operator", "smtp-pw", "pw", actor="test")
    factory = SmtpFactory()
    transport = SmtpTransport(SECTION, vault, client=factory)
    assert vault.reads == 0
    await transport.send(to="a@example.com", subject="玄圃：标题", text="正文",
                         message_id="<ntf.email@xuanpu.example>")
    assert vault.reads == 1
    client = factory.clients[0]
    assert client.kwargs == {"hostname": "smtp.example.com", "port": 587, "use_tls": False,
                             "start_tls": True, "timeout": 10.0}
    assert [name for name, _ in client.steps] == ["connect", "login", "mail", "rcpt", "data",
                                                  "quit"]
    assert client.steps[1][1] == ("bot", "pw")
    assert [arg for name, arg in client.steps if name == "rcpt"] == ["a@example.com"]
    message = factory.message()
    assert (message["To"], message["From"], message["Subject"], message["Message-ID"]) == (
        "a@example.com", "noreply@xuanpu.example", "玄圃：标题", "<ntf.email@xuanpu.example>")
    assert message.get_content().strip() == "正文"


async def test_missing_password_secret_is_not_retryable() -> None:
    """口令名配了但保管库里没有：不可重试的 secret_missing。"""
    transport = SmtpTransport(SECTION, MemorySecretVault(), client=SmtpFactory())
    with pytest.raises(DeliveryError) as caught:
        await transport.send(to="a@example.com", subject="s", text="t", message_id="<x@y>")
    assert (caught.value.code, caught.value.retryable) == ("secret_missing", False)


async def test_transport_wraps_errors_with_chain() -> None:
    """连接断了：可重试的 unavailable，原异常留在链上。"""
    vault = MemorySecretVault()
    await vault.put("operator", "smtp-pw", "pw", actor="test")
    error = aiosmtplib.SMTPServerDisconnected("gone")
    transport = SmtpTransport(SECTION, vault, client=SmtpFactory({"connect": error}))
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
    factory = SmtpFactory()
    vault = CountingVault()
    await SmtpTransport(section, vault, client=factory).send(
        to="a@example.com", subject="s", text="t", message_id="<x@b.c>")
    client = factory.clients[0]
    assert (client.kwargs["use_tls"], client.kwargs["start_tls"]) == (True, False)
    assert "login" not in [name for name, _ in client.steps]
    assert vault.reads == 0


async def _vaulted() -> MemorySecretVault:
    """存好 SMTP 口令的保管库。"""
    vault = MemorySecretVault()
    await vault.put("operator", "smtp-pw", "pw", actor="test")
    return vault


@pytest.mark.parametrize("step", ["connect", "login", "mail", "rcpt"])
async def test_failure_before_data_stays_retryable(step: str) -> None:
    """连接、登录、MAIL、RCPT 时超时或断线：信还没交出去，可重试的 unavailable。"""
    factory = SmtpFactory({step: aiosmtplib.SMTPTimeoutError("slow")})
    transport = SmtpTransport(SECTION, await _vaulted(), client=factory)
    with pytest.raises(DeliveryError) as caught:
        await transport.send(to="a@example.com", subject="s", text="t", message_id="<x@y>")
    assert (caught.value.code, caught.value.retryable, caught.value.outcome_unknown) == (
        "unavailable", True, False)
    assert factory.clients[0].closed


@pytest.mark.parametrize("error", [aiosmtplib.SMTPReadTimeoutError("slow"),
                                   aiosmtplib.SMTPServerDisconnected("gone"),
                                   TimeoutError(), OSError("reset")])
async def test_failure_after_data_is_unknown(error: BaseException) -> None:
    """DATA 交出去之后超时或断线：结果不明、不可重试。"""
    transport = SmtpTransport(SECTION, await _vaulted(), client=SmtpFactory({"data": error}))
    with pytest.raises(DeliveryError) as caught:
        await transport.send(to="a@example.com", subject="s", text="t", message_id="<x@y>")
    assert (caught.value.code, caught.value.retryable, caught.value.outcome_unknown) == (
        "after_data", False, True)
    assert caught.value.__cause__ is error


async def test_data_rejected_with_code_is_classified() -> None:
    """DATA 时服务器带应答码拒收：照常归类（4xx 可重试），结果是明确的。"""
    factory = SmtpFactory({"data": aiosmtplib.SMTPDataError(451, "later")})
    transport = SmtpTransport(SECTION, await _vaulted(), client=factory)
    with pytest.raises(DeliveryError) as caught:
        await transport.send(to="a@example.com", subject="s", text="t", message_id="<x@y>")
    assert (caught.value.code, caught.value.retryable, caught.value.outcome_unknown) == (
        "temporary", True, False)


async def test_quit_failure_after_accept_is_success() -> None:
    """信已收下、QUIT 出错：算发出，只断开。"""
    factory = SmtpFactory({"quit": aiosmtplib.SMTPServerDisconnected("bye")})
    await SmtpTransport(SECTION, await _vaulted(), client=factory).send(
        to="a@example.com", subject="s", text="t", message_id="<x@y>")
    assert factory.clients[0].closed


@pytest.mark.parametrize("to", ["a@x.com, evil@y.com", "a@x.com;evil@y.com", "A <a@x.com>",
                                "a @x.com", "a@x.com\nBcc: evil@y.com", '"a"@x.com', "",
                                "nobody"])
async def test_recipient_must_be_exactly_one_address(to: str) -> None:
    """收件人不是恰好一个裸地址：不可重试的 bad_address，连都不连。"""
    factory = SmtpFactory()
    transport = SmtpTransport(SECTION, await _vaulted(), client=factory)
    with pytest.raises(DeliveryError) as caught:
        await transport.send(to=to, subject="s", text="t", message_id="<x@y>")
    assert (caught.value.code, caught.value.retryable) == ("bad_address", False)
    assert factory.clients == []
    with pytest.raises(DeliveryError):
        check_recipient(to)


async def test_subject_crlf_stripped() -> None:
    """标题里的回车换行换成空格，不成「结果不明」。"""
    factory = SmtpFactory()
    await SmtpTransport(SECTION, await _vaulted(), client=factory).send(
        to="a@example.com", subject="玄圃：第一行\r\nBcc: evil@y.com", text="t",
        message_id="<x@y>")
    message = factory.message()
    assert message["Subject"] == "玄圃：第一行 Bcc: evil@y.com"
    assert message["Bcc"] is None


def test_bad_header_is_bad_message() -> None:
    """头部不合法（ValueError）：不可重试的 bad_message。"""
    with pytest.raises(DeliveryError) as caught:
        build_message(sender="a@b.c", to="a@example.com", subject="s", text="t",
                      message_id="<x\n@y>")
    assert (caught.value.code, caught.value.retryable) == ("bad_message", False)


async def test_transactional_rejects_multi_recipient_before_transport() -> None:
    """事务邮件：多个收件人拼成的字段被拒（EmailAddressRejectedError，也是 ValueError），不连 SMTP。"""
    factory = SmtpFactory()
    transport = SmtpTransport(SECTION, await _vaulted(), client=factory)
    mail = SmtpTransactionalMail(transport, from_address="noreply@xuanpu.example")
    for to in ("a@x.com, evil@y.com", "a@x.com evil@y.com"):
        with pytest.raises(EmailAddressRejectedError):
            await mail.send(to, "s", "b", purpose="reset_password")
        with pytest.raises(ValueError, match="邮箱"):
            await mail.send(to, "s", "b", purpose="reset_password")
    assert factory.clients == []
    await mail.send("a@example.com", "s", "b", purpose="reset_password")
    assert [arg for name, arg in factory.clients[0].steps if name == "rcpt"] == ["a@example.com"]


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
    transport = SmtpTransport(
        SECTION, vault, client=SmtpFactory({"connect": aiosmtplib.SMTPServerDisconnected("down")}))
    mail = SmtpTransactionalMail(transport, from_address="noreply@xuanpu.example")
    with pytest.raises(EmailSendFailedError) as caught:
        await mail.send("a@example.com", "s", "b", purpose="reset_password")
    assert caught.value.status == 503
    assert isinstance(caught.value.__cause__, DeliveryError)


def test_section_defaults_and_forbid_extra() -> None:
    """默认不配发信；拼错的键报错；发件人要像邮箱。"""
    assert NotifySection().smtp is None
    assert NotifySection().public_base_url is None
    assert (SECTION.port, SECTION.starttls, SECTION.password_tenant, SECTION.timeout_seconds) == (
        587, True, "operator", 10.0)
    with pytest.raises(ValidationError):
        NotifySection.model_validate({"smpt": {}})
    with pytest.raises(ValidationError):
        SmtpSection(host="h", from_address="not-an-address")
