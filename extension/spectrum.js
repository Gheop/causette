// Les barres qui bougent : niveaux par bande de fréquence calculés par le
// démon (environ 30 fois par seconde), dessinés en miroir autour du milieu.

import GObject from 'gi://GObject';
import St from 'gi://St';

const COLORS = {
    mic: [0.98, 0.98, 0.96],    // ta voix : blanc cassé
    voice: [0.85, 0.47, 0.34],  // celle de Claude : orange #D97757
};

export const Spectrum = GObject.registerClass(
class CausetteSpectrum extends St.DrawingArea {
    _init(bands) {
        super._init({style_class: 'causette-spectrum', x_expand: true});
        this._levels = new Array(bands).fill(0);
        this._source = 'mic';
    }

    setLevels(source, levels) {
        this._source = source;
        this._levels = levels;
        this.queue_repaint();
    }

    clear() {
        this._levels = this._levels.map(() => 0);
        this.queue_repaint();
    }

    vfunc_repaint() {
        const cr = this.get_context();
        const [width, height] = this.get_surface_size();
        const n = this._levels.length;
        const slot = width / n;
        const bar = Math.max(2, slot * 0.55);
        const middle = height / 2;
        const [r, g, b] = COLORS[this._source] ?? COLORS.mic;

        for (let i = 0; i < n; i++) {
            const level = Math.min(1, Math.max(0, this._levels[i]));
            const half = Math.max(bar / 2, level * (middle - 1));
            const x = i * slot + (slot - bar) / 2;
            cr.setSourceRGBA(r, g, b, 0.35 + 0.65 * level);
            // Barre aux bouts arrondis : un rectangle et deux demi-cercles.
            const radius = bar / 2;
            cr.newSubPath();
            cr.arc(x + radius, middle - half + radius, radius, Math.PI, 0);
            cr.arc(x + radius, middle + half - radius, radius, 0, Math.PI);
            cr.closePath();
            cr.fill();
        }
        cr.$dispose();
    }
});
