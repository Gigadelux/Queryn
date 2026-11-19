import numpy as np
import pytest

from core.adapters.onnx import AdapterLoadError, OnnxAdapterRunner
from tests.conftest import unit
from tests.fakes import make_onnx_adapter


def test_translate_matches_weights_and_is_unit(tmp_path):
    w = make_onnx_adapter(tmp_path / "p", "a_to_b", 6, 4)
    r = OnnxAdapterRunner(tmp_path / "p")
    assert (r.pair_id, r.in_dim, r.out_dim) == ("a_to_b", 6, 4)
    x = unit(10, 6)
    out = r.translate(x)
    assert out.shape == (10, 4)
    assert np.allclose(np.linalg.norm(out, axis=1), 1.0, atol=1e-5)
    expected = x @ w
    expected /= np.linalg.norm(expected, axis=1, keepdims=True)
    assert np.allclose(out, expected, atol=1e-5)


def test_wrong_dim_rejected(tmp_path):
    make_onnx_adapter(tmp_path / "p", "a_to_b", 6, 4)
    with pytest.raises(ValueError):
        OnnxAdapterRunner(tmp_path / "p").translate(unit(2, 5))


def test_missing_files(tmp_path):
    with pytest.raises(AdapterLoadError):
        OnnxAdapterRunner(tmp_path / "nope")


def test_empty_batch(tmp_path):
    make_onnx_adapter(tmp_path / "p", "a_to_b", 6, 4)
    assert OnnxAdapterRunner(tmp_path / "p").translate(np.zeros((0, 6))).shape == (0, 4)
