"""Barres du spectre : énergie par bande de fréquence, de 0 à 1."""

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
        # La voix perd de l'énergie dans les aigus : sans ce relèvement de
        # 4 dB par octave, les barres de droite ne bougeraient presque pas.
        centers = np.sqrt(edges[:-1] * edges[1:])
        self.tilt = 4.0 * np.log2(centers / fmin)
        # Gain automatique : la barre pleine suit le pic récent, pour que le
        # micro le plus discret comme la voix de synthèse remplissent le cadre.
        # Le plancher empêche le bruit de fond de monter au plafond.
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
        # Montée immédiate, descente amortie : les barres ne clignotent pas.
        self.smooth = np.maximum(level, self.smooth * 0.72)
        return [round(float(x), 2) for x in self.smooth]

    def reset(self) -> None:
        self.buffer[:] = 0
        self.smooth[:] = 0
        self.peak_db = self.MIN_PEAK_DB
