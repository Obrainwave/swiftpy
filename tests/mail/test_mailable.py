from __future__ import annotations

from pathlib import Path

import pytest

from swiftpy.core.application import Application
from swiftpy.core.config import Config
from swiftpy.core.container import bind_container
from swiftpy.mail.facade import Mail
from swiftpy.mail.mailable import Mailable
from swiftpy.mail.manager import MailManager
from swiftpy.mail.message import MailMessage
from swiftpy.mail.templates.renderer import MailTemplateRenderer
from swiftpy.views.engine import ViewEngine, view


class UserWelcomeMailable(Mailable):
    def __init__(self, username: str, email: str) -> None:
        self.username = username
        self.email = email

    def build(self) -> MailMessage:
        return MailMessage(
            subject=f"Welcome {self.username}",
            to=[self.email],
            text_body=f"Hello {self.username}!",
        )


class AsyncBuildMailable(Mailable):
    async def build(self) -> MailMessage:
        return MailMessage(
            subject="Async Subject",
            to=["user@example.com"],
            text_body="Async Body",
        )


class InvalidReturnMailable(Mailable):
    def build(self) -> str:
        return "not a MailMessage"


@pytest.mark.asyncio
async def test_mailable_sync_build() -> None:
    mailable = UserWelcomeMailable("Charlie", "charlie@example.com")
    msg = await mailable.build_message()
    assert msg.subject == "Welcome Charlie"
    assert msg.to == ["charlie@example.com"]
    assert msg.text_body == "Hello Charlie!"


@pytest.mark.asyncio
async def test_mailable_async_build() -> None:
    mailable = AsyncBuildMailable()
    msg = await mailable.build_message()
    assert msg.subject == "Async Subject"
    assert msg.text_body == "Async Body"


@pytest.mark.asyncio
async def test_mailable_invalid_return_raises() -> None:
    mailable = InvalidReturnMailable()
    with pytest.raises(TypeError, match="must return MailMessage"):
        await mailable.build_message()


@pytest.mark.asyncio
async def test_mailable_with_template(tmp_path: Path) -> None:
    template_dir = tmp_path / "views"
    template_dir.mkdir()
    (template_dir / "notification.html").write_text(
        "<p>Hello {{ name }}</p>", encoding="utf-8"
    )

    # Set singleton template dir for test
    renderer = MailTemplateRenderer(template_dir=template_dir)
    MailTemplateRenderer._instance = renderer

    class TemplateMailable(Mailable):
        def build(self) -> MailMessage:
            return MailMessage(
                subject="Notice",
                to=["user@example.com"],
                template="notification",
                context={"name": "David"},
            )

    mailable = TemplateMailable()
    msg = await mailable.build_message()
    assert msg.html_body == "<p>Hello David</p>"
    MailTemplateRenderer._instance = None


@pytest.mark.asyncio
async def test_mail_with_view_helper_in_mailable_and_mail_send(tmp_path: Path) -> None:
    views_dir = tmp_path / "views"
    (views_dir / "mail").mkdir(parents=True)
    (views_dir / "mail" / "welcome.html").write_text(
        "<h1>Welcome {{ user }}</h1>", encoding="utf-8"
    )
    engine = ViewEngine(views_dir)

    class ViewMailable(Mailable):
        def build(self) -> MailMessage:
            return MailMessage(
                subject="View Mail",
                to=["ada@example.com"],
                view=view("mail.welcome", {"user": "Ada"}, engine=engine),
            )

    built = await ViewMailable().build_message()
    assert built.html_body == "<h1>Welcome Ada</h1>"

    direct_msg = MailMessage(
        subject="Direct View",
        to=["grace@example.com"],
        view=view("mail.welcome", {"user": "Grace"}, engine=engine),
    )
    with Mail.fake() as fake:
        await Mail.send(direct_msg)
        await Mail.send(ViewMailable())
        fake.assert_sent(count=2)
        assert fake.sent_messages[0].html_body == "<h1>Welcome Grace</h1>"
        assert fake.sent_messages[1].html_body == "<h1>Welcome Ada</h1>"
        assert direct_msg.html_body is None  # Caller's MailMessage was not mutated

    # MailManager.send() directly renders MailMessage.view too
    manager = MailManager()
    result = await manager.send(direct_msg, mailer="console")
    assert result.success is True


@pytest.mark.asyncio
async def test_mail_with_view_resolves_application_view_engine_without_http_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj_root = tmp_path / "mail_app"
    email_views = proj_root / "resources" / "views" / "emails"
    email_views.mkdir(parents=True)
    (email_views / "reset.html").write_text(
        "<p>Reset token for {{ recipient }}: {{ code }}</p>",
        encoding="utf-8",
    )

    app = Application(
        auto_discover_providers=False,
        project_root=proj_root,
        config={"views": {"path": "resources/views"}},
    )

    with bind_container(app.container), Mail.fake() as fake:
        await Mail.send(
            MailMessage(
                subject="Reset",
                to=["user@example.com"],
                view=view("emails.reset", {"recipient": "Ada", "code": "9988"}),
            )
        )
        fake.assert_sent(count=1)
        assert fake.sent_messages[0].html_body == "<p>Reset token for Ada: 9988</p>"

    # Empty-string View template renders exactly once across Mail.send() -> MailManager.send()
    (email_views / "empty.html").write_text("", encoding="utf-8")
    eng = ViewEngine(proj_root / "resources" / "views")
    render_calls = 0
    orig_render = eng.render

    async def _counted_render(name: str, data: dict[str, object] | None = None) -> str:
        nonlocal render_calls
        render_calls += 1
        return await orig_render(name, data)

    monkeypatch.setattr(eng, "render", _counted_render)
    console_manager = MailManager(
        config=Config(
            {
                "mail": {
                    "default": "console",
                    "mailers": {"console": {"transport": "console"}},
                }
            }
        )
    )
    monkeypatch.setattr(Mail, "_manager", classmethod(lambda _cls: console_manager))
    res = await Mail.send(
        MailMessage(
            subject="Empty",
            to=["user@example.com"],
            text_body="plain fallback",
            view=view("emails.empty", engine=eng),
        ),
        mailer="console",
    )
    assert res.success is True
    assert render_calls == 1
