"""Spectrum bars: energy per frequency band, from 0 to 1."""

import numpy as np

BANDS = 24


class Spectrum:
    MIN_PEAK_DB = 26.0
    RANGE_DB = 42.0

    def __init__(self, rate: int, bands: int = BANDS, size: int = 1024,
                 fmin: float = 90.0, fmax: float = 7000.0):
        self.size = size
        self.window = np.hanning(size).astype(np.float32)
        self.buffer = np.zeros(size, np.float32)
        self.smooth = np.zeros(bands, np.float32)
        freqs = np.fft.rfftfreq(size, 1.0 / rate)
        edges = np.geomspace(fmin, min(fmax, rate * 0.47), bands + 1)
        self.slices = []
        for lo, hi in zip(edges[:-1], edges[1:]):
            a = int(np.searchsorted(freqs, lo))
            b = max(int(np.searchsorted(freqs, hi)), a + 1)
            self.slices.append((a, b))
        # The voice loses energy in the treble: without this 4 dB per octave
        # boost, the bars on the right would barely move.
        centers = np.sqrt(edges[:-1] * edges[1:])
        self.tilt = 4.0 * np.log2(centers / fmin)
        # Automatic gain: a full bar tracks the recent peak, so that the quietest
        # microphone and the synthetic voice both fill the frame.
        # The floor keeps background noise from rising to the ceiling.
        self.peak_db = self.MIN_PEAK_DB

    def push(self, samples: np.ndarray) -> None:
        n = len(samples)
        if n >= self.size:
            self.buffer[:] = samples[-self.size:]
        else:
            self.buffer = np.roll(self.buffer, -n)
            self.buffer[-n:] = samples

    def levels(self) -> list[float]:
        mag = np.abs(np.fft.rfft(self.buffer * self.window))
        energy = np.array([mag[a:b].mean() for a, b in self.slices])
        db = 20 * np.log10(energy + 1e-9) + self.tilt
        self.peak_db = max(float(db.max()), self.peak_db - 0.08, self.MIN_PEAK_DB)
        level = np.clip((db - (self.peak_db - self.RANGE_DB)) / self.RANGE_DB, 0.0, 1.0) ** 1.6
        # Instant rise, damped fall: the bars do not flicker.
        self.smooth = np.maximum(level, self.smooth * 0.72)
        return [round(float(x), 2) for x in self.smooth]

    def reset(self) -> None:
        self.buffer[:] = 0
        self.smooth[:] = 0
        self.peak_db = self.MIN_PEAK_DB
