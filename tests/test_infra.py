import logging
import subprocess
import sys

import pytest
from sqlalchemy import inspect

from app.config import ForbiddenSecretError, Settings, assert_no_api_keys
from app.db.models import Base
from app.db.session import make_engine
from app.logging_setup import SecretMaskingFilter, mask


def test_api_key_forbidden():
    with pytest.raises(ForbiddenSecretError):
        assert_no_api_keys({"ANTHROPIC_API_KEY": "sk-ant-xxx"})
    assert_no_api_keys({"CLAUDE_CODE_OAUTH_TOKEN": "tok"})


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("postgres://u:p@h/db", "postgresql+psycopg://u:p@h/db"),
        ("postgresql://u:p@h/db", "postgresql+psycopg://u:p@h/db"),
        ("sqlite:///x.db", "sqlite:///x.db"),
    ],
)
def test_db_url(raw, expected, monkeypatch):
    s = Settings(ozon_client_id="1", ozon_api_key="k", database_url=raw)
    assert s.database_url == expected


def test_user_ids_parse():
    s = Settings(ozon_client_id="1", ozon_api_key="k", telegram_allowed_user_ids="1, 2")
    assert s.telegram_allowed_user_ids == [1, 2]


def test_mask_secrets_and_headers():
    key = "abcd-1234-secret-key"
    out = mask(f'headers={{"Api-Key": "{key}", "Client-Id": "998877"}} body', [key])
    assert key not in out and "998877" not in out


def test_logging_filter_masks(caplog):
    key = "super-secret-ozon-key"
    log = logging.getLogger("t")
    log.addFilter(SecretMaskingFilter([key]))
    with caplog.at_level(logging.INFO):
        log.info("request failed with key %s", key)
    assert key not in caplog.text


def test_migrations_match_models(tmp_path):
    url = f"sqlite:///{tmp_path}/m.db"
    r = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        env={"ALEMBIC_DATABASE_URL": url, "PATH": ""},
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    tables = set(inspect(make_engine(url)).get_table_names())
    assert set(Base.metadata.tables) <= tables


def test_allowed_ids_from_env_single_and_list(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "689158475")
    assert Settings().telegram_allowed_user_ids == [689158475]
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "1, 2")
    assert Settings().telegram_allowed_user_ids == [1, 2]


def test_pasted_secrets_are_stripped(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc\n")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "  sk-ant-oat01-x \r\n")
    s = Settings()
    assert s.telegram_bot_token.get_secret_value() == "123:abc"
    assert s.claude_code_oauth_token.get_secret_value() == "sk-ant-oat01-x"
