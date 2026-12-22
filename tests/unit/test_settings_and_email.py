"""
Tests of settings and building the email, all offline
"""

from pathlib import Path

import pytest

from local.cli import main
from local.emailing import SUBJECT_STEM, EmailSettings, build_message
from local.settings import DEFAULT_DB_PATH, MissingSettingError, Settings

MAIL_ENV = {
    "SMTP_HOST": "smtp.example.com",
    "EMAIL_SENDER": "sender@example.com",
    "SMTP_USERNAME": "sender@example.com",
    "SMTP_PASSWORD": "abcdefghijklmnop ",
}


def test_settings_defaults():
    settings = Settings.from_env({})
    assert settings.db_path == DEFAULT_DB_PATH
    assert settings.download_roots == {}
    assert settings.recipients == ()
    with pytest.raises(MissingSettingError, match="DOWNLOAD_ROOT_CMIP6"):
        settings.require_download_root("CMIP6")
    with pytest.raises(MissingSettingError, match="EMAIL_RECIPIENTS"):
        settings.require_recipients()


def test_settings_from_env():
    settings = Settings.from_env(
        {
            "DB_PATH": "/x/db.sqlite",
            "DOWNLOAD_ROOT_CMIP5": "/data/esmporium/data/cmip5-scratch",
            "DOWNLOAD_ROOT_CMIP6": "/data/esmporium/data/cmip6-scratch",
            "DOWNLOAD_ROOT_CMIP7": " /data/esmporium/data/cmip7-scratch ",
            "EMAIL_RECIPIENTS": " a@example.com, b@example.com ,",
        }
    )
    assert settings.db_path == Path("/x/db.sqlite")
    assert settings.require_download_root("CMIP5") == Path(
        "/data/esmporium/data/cmip5-scratch"
    )
    assert settings.require_download_root("CMIP7") == Path(
        "/data/esmporium/data/cmip7-scratch"
    )
    assert settings.recipients == ("a@example.com", "b@example.com")


def test_email_settings():
    settings = EmailSettings.from_env(MAIL_ENV)
    assert settings.port == 587
    assert settings.password == "abcdefghijklmnop"
    assert settings.use_starttls
    assert not EmailSettings.from_env(
        {**MAIL_ENV, "SMTP_STARTTLS": "False"}
    ).use_starttls
    with pytest.raises(MissingSettingError, match="SMTP_HOST"):
        EmailSettings.from_env({})


def test_build_message():
    message = build_message(
        EmailSettings.from_env(MAIL_ENV),
        recipients=("a@example.com", "b@example.com"),
        subject="hello",
        html="<html><body><table><tr><td>1</td></tr></table></body></html>",
        text="1",
    )
    assert message["Subject"] == f"{SUBJECT_STEM}: hello"
    assert message["To"] == "a@example.com, b@example.com"
    assert "<table>" in message.get_body(("html",)).get_content()
    assert message.get_body(("plain",)).get_content().strip() == "1"

    with pytest.raises(ValueError, match="No recipients"):
        build_message(
            EmailSettings.from_env(MAIL_ENV),
            recipients=(),
            subject="",
            html="",
            text="",
        )


def test_test_email_dry_run_goes_to_first_recipient_only(monkeypatch, capsys):
    for name, value in {
        **MAIL_ENV,
        "EMAIL_RECIPIENTS": "first@example.com,second@example.com",
    }.items():
        monkeypatch.setenv(name, value)

    assert main(["test-email", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would send to first@example.com" in out
    assert "second@example.com" not in out


def test_password_from_the_private_file(tmp_path, monkeypatch):
    from local import settings  # noqa: PLC0415

    (tmp_path / ".env").write_text("EMAIL_SENDER=a@example.org\nSMTP_PASSWORD=\n")
    (tmp_path / ".env.secret").write_text("SMTP_PASSWORD=abcdabcdabcdabcd\n")
    monkeypatch.setattr(settings, "REPO_ROOT", tmp_path)
    monkeypatch.delenv("EMAIL_SENDER", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)

    settings.load_env()

    import os  # noqa: PLC0415

    assert os.environ["EMAIL_SENDER"] == "a@example.org"
    # The empty SMTP_PASSWORD= left in .env does not hide the secret file's.
    assert os.environ["SMTP_PASSWORD"] == "abcdabcdabcdabcd"


def test_an_unreadable_secret_file_is_skipped(tmp_path, monkeypatch):
    from local import settings  # noqa: PLC0415

    (tmp_path / ".env").write_text("EMAIL_SENDER=b@example.org\n")
    (tmp_path / ".env.secret").mkdir()  # opening it fails, as another user's would
    monkeypatch.setattr(settings, "REPO_ROOT", tmp_path)
    monkeypatch.delenv("EMAIL_SENDER", raising=False)

    settings.load_env()  # no error

    import os  # noqa: PLC0415

    assert os.environ["EMAIL_SENDER"] == "b@example.org"
