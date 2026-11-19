import hashlib
import shutil
from pathlib import Path

from core import catalog
from services import adapter_store
from tests.fakes import make_onnx_adapter


def _fake_hub(tmp_path: Path, pair: str, *, corrupt: bool = False):
    """Returns a fetch(repo, filename, dest) that serves a locally built adapter,
    and patches the manifest checksum to match (or not)."""
    src = tmp_path / "hub" / pair
    make_onnx_adapter(src, pair, 6, 4)
    digest = hashlib.sha256((src / "model.onnx").read_bytes()).hexdigest()
    info = catalog.manifest_entry(pair)
    info.files = {"model.onnx": {"sha256": "0" * 64 if corrupt else digest}}
    calls = []

    def fetch(repo, filename, dest):
        calls.append((repo, filename))
        shutil.copyfile(src / filename, dest / filename)
        return dest / filename

    return fetch, calls


def test_only_selected_pairs_are_downloaded(tmp_path, settings, registry):
    pair = "ada-002_to_bge-m3"
    fetch, calls = _fake_hub(tmp_path, pair)
    (res,) = adapter_store.download([pair, pair], fetch=fetch)   # de-duplicated
    assert res.ok, res.message
    assert {r for r, _ in calls} == {"QuerynAi/queryn-adapter-ada-002_to_bge-m3"}
    assert {f for _, f in calls} == {"model.onnx", "config.json"}   # no safetensors
    assert catalog.is_installed(pair)
    assert (settings.adapter_dir(pair) / "model.onnx").exists()
    others = [a for a in catalog.all_adapters() if a.installed]
    assert [a.pair_id for a in others] == [pair]


def test_checksum_mismatch_leaves_nothing(tmp_path, settings, registry):
    pair = "ada-002_to_te3-small"
    fetch, _ = _fake_hub(tmp_path, pair, corrupt=True)
    (res,) = adapter_store.download([pair], fetch=fetch)
    assert not res.ok and "checksum" in res.message
    assert not settings.adapter_dir(pair).exists()
    assert not list(settings.adapters_dir.glob(".tmp-*"))
    assert not catalog.is_installed(pair)


def test_unknown_pair(registry):
    (res,) = adapter_store.download(["nope_to_nada"])
    assert not res.ok


def test_uninstall(tmp_path, settings, registry):
    pair = "ada-002_to_me5-large"
    fetch, _ = _fake_hub(tmp_path, pair)
    adapter_store.download([pair], fetch=fetch)
    adapter_store.uninstall(pair)
    assert not catalog.is_installed(pair) and not settings.adapter_dir(pair).exists()
