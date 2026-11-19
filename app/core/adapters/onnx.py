"""Real adapter runner: the exported `model.onnx` under onnxruntime (no torch).

The IO contract comes from the pair's `config.json` (written by
Adapters/ptConverter.py): input `source_embedding` (batch, in_dim) float32 →
output `target_embedding` (batch, out_dim), with L2-normalization baked into the
graph. We still re-normalize defensively, which is a no-op for those graphs.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np


class AdapterLoadError(RuntimeError):
    pass


class OnnxAdapterRunner:
    def __init__(self, pair_dir: str | Path) -> None:
        import onnxruntime as ort

        pair_dir = Path(pair_dir)
        cfg_path = pair_dir / "config.json"
        onnx_path = pair_dir / "model.onnx"
        if not cfg_path.exists() or not onnx_path.exists():
            raise AdapterLoadError(f"adapter files missing in {pair_dir}")
        cfg = json.loads(cfg_path.read_text())
        io = cfg.get("io", {})
        self.pair_id: str = cfg.get("pair_id", pair_dir.name)
        self.in_dim: int = int(io.get("input_dim") or cfg.get("in_dim"))
        self.out_dim: int = int(io.get("output_dim") or cfg.get("out_dim"))
        self.reported_cos: float = float(cfg.get("best_test_cos", 0.0))
        self._input = io.get("input_name", "source_embedding")
        self._output = io.get("output_name", "target_embedding")

        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        self._sess = ort.InferenceSession(str(onnx_path), sess_options=opts,
                                          providers=["CPUExecutionProvider"])
        names = {i.name for i in self._sess.get_inputs()}
        if self._input not in names:
            # tolerate a config/graph naming mismatch by falling back to the first input
            self._input = self._sess.get_inputs()[0].name
        out_names = {o.name for o in self._sess.get_outputs()}
        if self._output not in out_names:
            self._output = self._sess.get_outputs()[0].name

    def translate(self, batch: np.ndarray) -> np.ndarray:
        x = np.ascontiguousarray(batch, dtype=np.float32)
        if x.ndim != 2 or x.shape[1] != self.in_dim:
            raise ValueError(
                f"adapter {self.pair_id} expects (_, {self.in_dim}), got {tuple(x.shape)}"
            )
        if len(x) == 0:
            return np.zeros((0, self.out_dim), dtype=np.float32)
        (out,) = self._sess.run([self._output], {self._input: x})
        out = np.asarray(out, dtype=np.float32)
        out /= np.linalg.norm(out, axis=1, keepdims=True) + 1e-12
        return out
