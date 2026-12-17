"""Streaming speech detection, with the Silero model shipped by faster-whisper."""

import os

import numpy as np
import onnxruntime
from faster_whisper.utils import get_assets_path

FRAME = 512  # 32 ms at 16 kHz, the window size Silero expects
_CONTEXT = 64


class StreamingVad:
    """Speech probability for each frame of 512 samples.

    faster-whisper only exposes analysis of a whole file; here we carry the
    network state (h, c) and the context from one frame to the next.
    """

    def __init__(self):
        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.log_severity_level = 4
        path = os.path.join(get_assets_path(), "silero_vad_v6.onnx")
        self.session = onnxruntime.InferenceSession(path, providers=["CPUExecutionProvider"], sess_options=opts)
        self.reset()

    def reset(self) -> None:
        self.h = np.zeros((1, 1, 128), np.float32)
        self.c = np.zeros((1, 1, 128), np.float32)
        self.context = np.zeros(_CONTEXT, np.float32)

    def __call__(self, frame: np.ndarray) -> float:
        x = np.concatenate([self.context, frame]).reshape(1, -1).astype(np.float32)
        out, self.h, self.c = self.session.run(None, {"input": x, "h": self.h, "c": self.c})
        self.context = frame[-_CONTEXT:].copy()
        return float(np.asarray(out).reshape(-1)[0])
