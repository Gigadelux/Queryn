import os
import stat

import pytest

from core import providers, secrets


def test_put_get_mask_and_permissions(settings):
    secrets.put("REF_A", "sk-or-v1-abcdefghijklmnop")
    assert secrets.get("REF_A") == "sk-or-v1-abcdefghijklmnop"
    mode = stat.S_IMODE(os.stat(settings.secrets_path).st_mode)
    assert mode == 0o600
    masked = secrets.mask("sk-or-v1-abcdefghijklmnop")
    assert masked.endswith("mnop") and "abcdefgh" not in masked


def test_env_overrides_file(monkeypatch, settings):
    secrets.put("REF_B", "from-file")
    monkeypatch.setenv("REF_B", "from-env")
    assert secrets.get("REF_B") == "from-env"


def test_delete_and_wipe(settings):
    secrets.put("X", "1234567890abc")
    secrets.delete("X")
    assert secrets.get("X") is None
    secrets.put("Y", "1234567890abc")
    secrets.wipe()
    assert not settings.secrets_path.exists()


def test_provider_key_never_in_sqlite(registry, settings):
    p = providers.create(nickname="acct", api_key="sk-or-v1-supersecretvalue")
    assert p.key_present and p.key_masked.endswith("alue")
    assert b"supersecret" not in settings.db_path.read_bytes()


def test_provider_validation(registry):
    with pytest.raises(providers.ProviderError):
        providers.create(nickname="", api_key="x")
    with pytest.raises(providers.ProviderError):
        providers.create(nickname="a", api_key="x", kind="azure")
    providers.create(nickname="dup", api_key="k1")
    with pytest.raises(providers.ProviderError):
        providers.create(nickname="dup", api_key="k2")
