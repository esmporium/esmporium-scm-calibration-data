"""
Sending the daily email

Ported from CMIP-Output-Tracking's `local.notifications`, with one change: the body is
HTML first (the tables are HTML tables), with a plain-text alternative for clients
which prefer it.
"""

from __future__ import annotations

import os
import smtplib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from email.message import EmailMessage

from local.settings import MissingSettingError

DEFAULT_SMTP_PORT = 587
"""The submission port, i.e. the one to use with STARTTLS"""

SUBJECT_STEM = "scm-calibration-data"
"""
What every subject starts with

**This is what a mail filter matches on**, so changing it means fixing the filter.
"""


class EmailAuthenticationError(RuntimeError):
    """Raised when the mail server would not accept our credentials"""

    def __init__(self, settings: EmailSettings, cause: Exception) -> None:
        """
        Initialise the error

        Parameters
        ----------
        settings
            The settings which were refused. Only the password's shape is reported.

        cause
            What `smtplib` raised
        """
        self.cause = cause
        """What `smtplib` raised"""

        reasons = [
            "the password is not an app password "
            "(for Gmail, your ordinary account password will not work)",
            "two-factor authentication is not on for the account, "
            "so app passwords cannot be issued",
            f"the account does not match SMTP_USERNAME ({settings.username})",
        ]
        if " " in (settings.password or ""):
            # Gmail shows app passwords in groups of four with spaces between.
            reasons.insert(
                0,
                "the password contains spaces: an app password is shown as "
                "'abcd efgh ijkl mnop' but must be entered as 16 characters, no spaces",
            )

        listed = "\n".join(f"  - {reason}" for reason in reasons)
        super().__init__(
            f"{settings.host} refused the login for {settings.username}.\n"
            f"The likely causes, in order:\n{listed}\n"
            f"({type(cause).__name__}: {cause})"
        )


@dataclass(frozen=True)
class EmailSettings:
    """How to reach the mail server, and who mail is from"""

    host: str
    """Host name of the SMTP server"""

    sender: str
    """Address mail is sent from"""

    port: int = DEFAULT_SMTP_PORT
    """Port to connect on"""

    username: str | None = None
    """User to authenticate as, or `None` not to (a relay on localhost)"""

    password: str | None = None
    """Password, ignored when `username` is `None`"""

    use_starttls: bool = True
    """Whether to upgrade to TLS. Turn off only for a relay on localhost."""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> EmailSettings:
        """
        Read the settings from the environment

        Parameters
        ----------
        env
            Environment to read, or `None` for the process's own

        Returns
        -------
        :
            The settings

        Raises
        ------
        MissingSettingError
            `SMTP_HOST` or `EMAIL_SENDER` is not set
        """
        source = os.environ if env is None else env

        def required(name: str) -> str:
            value = source.get(name, "").strip()
            if not value:
                raise MissingSettingError(name, "needed to send email")
            return value

        username = source.get("SMTP_USERNAME", "").strip()
        # Stripped because a value in `.env` picks up a trailing space invisibly.
        password = source.get("SMTP_PASSWORD", "").strip()

        return cls(
            host=required("SMTP_HOST"),
            sender=required("EMAIL_SENDER"),
            port=int(source.get("SMTP_PORT", "").strip() or DEFAULT_SMTP_PORT),
            username=username or None,
            password=password or None,
            # Anything but an explicit "false" leaves TLS on, so a typo cannot send
            # the password in clear.
            use_starttls=source.get("SMTP_STARTTLS", "true").strip().lower() != "false",
        )


def build_message(
    settings: EmailSettings,
    *,
    recipients: Sequence[str],
    subject: str,
    html: str,
    text: str,
) -> EmailMessage:
    """
    Build an email with an HTML body and a plain-text alternative

    Parameters
    ----------
    settings
        Who the mail is from

    recipients
        Who it is to; all are put in `To`

    subject
        The subject, which gets [SUBJECT_STEM][(m).SUBJECT_STEM] in front

    html
        The body as a complete HTML document

    text
        The same content as plain text

    Returns
    -------
    :
        The message

    Raises
    ------
    ValueError
        `recipients` is empty
    """
    if not recipients:
        msg = "No recipients given, so there is nobody to send to"
        raise ValueError(msg)

    message = EmailMessage()
    message["From"] = settings.sender
    message["To"] = ", ".join(recipients)
    message["Subject"] = f"{SUBJECT_STEM}: {subject}"
    # base64 rather than quoted-printable, which soft-wraps long lines at 76
    # characters and so breaks plain-text tables.
    message.set_content(text, cte="base64")
    message.add_alternative(html, subtype="html", cte="base64")

    return message


def send_message(settings: EmailSettings, message: EmailMessage) -> None:
    """
    Send a message

    Parameters
    ----------
    settings
        How to reach the mail server

    message
        What to send

    Raises
    ------
    EmailAuthenticationError
        The server would not accept the credentials
    """
    with smtplib.SMTP(settings.host, settings.port, timeout=60) as server:
        if settings.use_starttls:
            server.starttls()

        if settings.username is not None:
            try:
                server.login(settings.username, settings.password or "")
            except (
                smtplib.SMTPAuthenticationError,
                smtplib.SMTPServerDisconnected,
                smtplib.SMTPNotSupportedError,
            ) as exc:
                raise EmailAuthenticationError(settings, exc) from exc

        server.send_message(message)
