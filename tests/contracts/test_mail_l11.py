"""事务邮件契约：假实现 ``FakeTransactionalMail`` 与 L11 的 ``SmtpTransactionalMail`` 都过。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.notify.email import SmtpTransactionalMail
from tests.contracts.mail_suite import TransactionalMailContract
from tests.fakes.notify import FakeTransactionalMail

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.notify.ports import TransactionalMail
    from tests.contracts.mail_suite import Sent


class RecordingTransport:
    """只记下来的邮件传输。"""

    def __init__(self) -> None:
        """空记录。"""
        self.sent: list[dict[str, str]] = []

    async def send(self, *, to: str, subject: str, text: str, message_id: str) -> None:
        """记下一封。"""
        self.sent.append({"to": to, "subject": subject, "text": text, "message_id": message_id})


class TestFakeTransactionalMail(TransactionalMailContract):
    """假实现过事务邮件契约。"""

    def make_mail(self) -> tuple[TransactionalMail, Callable[[], Sent]]:
        """记录型假实现。"""
        mail = FakeTransactionalMail()
        return mail, lambda: [(m.to, m.subject, m.body) for m in mail.sent]


class TestSmtpTransactionalMail(TransactionalMailContract):
    """``SmtpTransactionalMail``（记录型传输）过事务邮件契约。"""

    def make_mail(self) -> tuple[TransactionalMail, Callable[[], Sent]]:
        """真事务邮件，传输换成记录型。"""
        transport = RecordingTransport()
        mail = SmtpTransactionalMail(transport, from_address="noreply@xuanpu.example")
        return mail, lambda: [(m["to"], m["subject"], m["text"]) for m in transport.sent]
