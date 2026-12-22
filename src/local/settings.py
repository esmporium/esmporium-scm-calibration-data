"""
Machine-specific settings and secrets, read from the environment (i.e. `.env`)

Everything about *what* we search for lives in [local.use_cases][]. What lives here
differs between a laptop and the server, or is secret: where the database and the
downloaded data go, how to reach the mail server, and who the mail goes to.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
"""The root of this repository, where `.env` is looked for"""

DOWNLOAD_PROJECTS = ("CMIP5", "CMIP6", "CMIP7")
"""The projects which each have their own download root"""

DEFAULT_DB_PATH = REPO_ROOT / "dbs" / "scm-calibration-data.sqlite"
"""Where the database goes if `DB_PATH` is not set (`dbs/` is git-ignored)"""


class MissingSettingError(ValueError):
    """Raised when a required setting is not in the environment"""

    def __init__(self, name: str, why: str = "") -> None:
        """
        Initialise the error

        Parameters
        ----------
        name
            The environment variable which is missing

        why
            What needs it, if worth saying
        """
        self.name = name
        """The environment variable which is missing"""

        super().__init__(
            f"{name} is not set{f' ({why})' if why else ''}. Put it in the .env file "
            "at the root of this repository (see .env.example), or export it."
        )


SECRET_ENV = ".env.secret"  # noqa: S105 - a file name, not a password
"""
The private half of the settings (the mail password), beside `.env`

So that `.env` can be readable by everyone who runs the live clone, while the
password stays its owner's (`chmod 600`). Someone who cannot read it runs everything
except sending mail. Optional: a `.env` holding the password works as before.
"""


def load_env(path: Path | None = None) -> None:
    """
    Load `.env.secret`, then `.env`, without overriding what is already set

    The secret file first, so its password wins over an empty `SMTP_PASSWORD=` left
    in `.env`. What is already in the environment wins over both.

    Parameters
    ----------
    path
        The file to load, or `None` for the `.env` at the repository root (and the
        `.env.secret` beside it, if there is one this user may read)
    """
    if path is not None:
        load_dotenv(path, override=False)
        return
    secret = REPO_ROOT / SECRET_ENV
    try:
        with secret.open() as handle:
            load_dotenv(stream=handle, override=False)
    except OSError:
        # Missing, or another user's: everything but sending mail still works.
        pass
    load_dotenv(REPO_ROOT / ".env", override=False)


@dataclass(frozen=True)
class Settings:
    """Where things go, and who is told about them"""

    db_path: Path
    """The SQLite database"""

    download_roots: Mapping[str, Path]
    """
    Where each project's downloaded data goes, e.g. `{"CMIP6": Path(...)}`

    Read from `DOWNLOAD_ROOT_<PROJECT>`, one per CMIP era, so each era has its own
    scratch directory. Only the download job needs these, which is why none is
    required here: see [require_download_root][(c).require_download_root].
    """

    recipients: tuple[str, ...]
    """Who the daily email goes to"""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """
        Read the settings from the environment

        Parameters
        ----------
        env
            Environment to read, or `None` for the process's own (call
            [load_env][(m).load_env] first to include `.env`)

        Returns
        -------
        :
            The settings
        """
        source = os.environ if env is None else env

        db_path = source.get("DB_PATH", "").strip()
        download_roots = {
            project: Path(value).expanduser()
            for project in DOWNLOAD_PROJECTS
            if (value := source.get(f"DOWNLOAD_ROOT_{project}", "").strip())
        }
        recipients = tuple(
            each.strip()
            for each in source.get("EMAIL_RECIPIENTS", "").split(",")
            if each.strip()
        )

        return cls(
            db_path=Path(db_path).expanduser() if db_path else DEFAULT_DB_PATH,
            download_roots=download_roots,
            recipients=recipients,
        )

    def require_download_root(self, project: str) -> Path:
        """
        Get where one project's data goes, refusing to guess

        There is deliberately no default: the only one available would be inside this
        repository, and the first sign of it would be a full disk.

        Parameters
        ----------
        project
            The project, e.g. `"CMIP6"`

        Returns
        -------
        :
            The download root for `project`

        Raises
        ------
        MissingSettingError
            `DOWNLOAD_ROOT_<project>` is not set
        """
        root = self.download_roots.get(project)
        if root is None:
            raise MissingSettingError(
                f"DOWNLOAD_ROOT_{project}", f"needed to download {project} data"
            )

        return root

    def require_recipients(self) -> tuple[str, ...]:
        """
        Get the recipients, refusing to send to nobody

        Returns
        -------
        :
            The recipients

        Raises
        ------
        MissingSettingError
            `EMAIL_RECIPIENTS` is not set
        """
        if not self.recipients:
            raise MissingSettingError("EMAIL_RECIPIENTS", "needed to send email")

        return self.recipients
