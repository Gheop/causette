// Causette : parler à Claude depuis la barre du haut. Un clic sur le logo
// ouvre la fenêtre de conversation ; le bouton micro écoute, la réponse de
// Claude s'affiche et se dit à voix haute.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Meta from 'gi://Meta';
import Pango from 'gi://Pango';
import Shell from 'gi://Shell';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

import {DaemonClient} from './daemon.js';
import {Spectrum} from './spectrum.js';

const BANDS = 24;
const MAX_MESSAGES = 60;
const STATES = ['loading', 'idle', 'listening', 'transcribing', 'thinking', 'speaking'];

const STATUS = {
    off: 'Clique sur le micro pour parler',
    loading: 'Chargement des modèles…',
    idle: 'Clique sur le micro pour parler',
    listening: 'Je t’écoute…',
    transcribing: 'Transcription…',
    thinking: 'Claude réfléchit…',
    speaking: 'Claude parle',
};

const MIC_ICON = {
    listening: 'media-record-symbolic',
    transcribing: 'process-stop-symbolic',
    thinking: 'media-playback-stop-symbolic',
    speaking: 'media-playback-stop-symbolic',
};

const CausetteIndicator = GObject.registerClass(
class CausetteIndicator extends PanelMenu.Button {
    _init(extension) {
        super._init(0.5, 'Causette');
        this._extension = extension;
        this._state = 'off';
        this._assistantLabel = null;
        this._assistantText = '';
        this._scrollId = 0;

        this._icon = new St.Icon({
            gicon: this._gicon('causette-symbolic.svg'),
            style_class: 'system-status-icon causette-panel-icon',
        });
        this.add_child(this._icon);

        this._daemon = new DaemonClient(
            [GLib.build_filenamev([extension.backendDir, '.venv', 'bin', 'causette-daemon'])],
            event => this._onEvent(event),
            message => this._onDaemonExit(message));

        this._buildPopup();
        this.menu.connect('open-state-changed', (_menu, open) => {
            if (!open)
                return;
            // Premier affichage : on charge les modèles pendant qu'on lit.
            if (!this._daemon.running)
                this._daemon.start();
            this._scrollToEnd();
        });
        this._setState('off');
    }

    _gicon(name) {
        return Gio.FileIcon.new(Gio.File.new_for_path(
            GLib.build_filenamev([this._extension.path, 'icons', name])));
    }

    _buildPopup() {
        const item = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        item.add_style_class_name('causette-item');
        const box = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            style_class: 'causette-box',
            x_expand: true,
        });
        item.add_child(box);
        this.menu.addMenuItem(item);
        this.menu.box.add_style_class_name('causette-menu');

        // En-tête : icône, nom, état, nouvelle conversation, préférences.
        const header = new St.BoxLayout({style_class: 'causette-header'});
        header.add_child(new St.Icon({gicon: this._gicon('causette-symbolic.svg'), icon_size: 20}));
        const titles = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL, x_expand: true});
        titles.add_child(new St.Label({text: 'Causette', style_class: 'causette-title'}));
        this._status = new St.Label({style_class: 'causette-status'});
        titles.add_child(this._status);
        header.add_child(titles);
        const reset = new St.Button({
            style_class: 'causette-header-button',
            child: new St.Icon({icon_name: 'edit-clear-all-symbolic', icon_size: 16}),
            accessible_name: 'Nouvelle conversation',
            y_align: Clutter.ActorAlign.CENTER,
        });
        reset.connect('clicked', () => this._daemon.send({cmd: 'reset'}));
        header.add_child(reset);
        const prefs = new St.Button({
            style_class: 'causette-header-button',
            child: new St.Icon({icon_name: 'emblem-system-symbolic', icon_size: 16}),
            accessible_name: 'Préférences',
            y_align: Clutter.ActorAlign.CENTER,
        });
        prefs.connect('clicked', () => {
            this.menu.close();
            this._extension.openPreferences();
        });
        header.add_child(prefs);
        box.add_child(header);

        // La conversation.
        this._messages = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            style_class: 'causette-messages',
            x_expand: true,
        });
        this._placeholder = new St.Label({
            text: 'Pose ta question à voix haute ou écris-la en bas.',
            style_class: 'causette-placeholder',
        });
        this._messages.add_child(this._placeholder);
        this._scroll = new St.ScrollView({
            style_class: 'causette-scroll',
            hscrollbar_policy: St.PolicyType.NEVER,
            vscrollbar_policy: St.PolicyType.AUTOMATIC,
            child: this._messages,
        });
        box.add_child(this._scroll);

        // Ce que la transcription entend en ce moment.
        this._partial = new St.Label({style_class: 'causette-partial', visible: false});
        this._wrap(this._partial);
        box.add_child(this._partial);

        this._spectrum = new Spectrum(BANDS);
        box.add_child(this._spectrum);

        this._micIcon = new St.Icon({icon_name: 'audio-input-microphone-symbolic', icon_size: 24});
        this._mic = new St.Button({
            style_class: 'causette-mic',
            child: this._micIcon,
            x_align: Clutter.ActorAlign.CENTER,
            can_focus: true,
            accessible_name: 'Parler',
        });
        this._mic.connect('clicked', () => this.toggle());
        box.add_child(this._mic);

        this._entry = new St.Entry({
            style_class: 'causette-entry',
            hint_text: 'Écrire à Claude…',
            can_focus: true,
            x_expand: true,
        });
        this._entry.clutter_text.connect('activate', () => {
            const text = this._entry.get_text().trim();
            if (!text)
                return;
            this._entry.set_text('');
            this._daemon.send({cmd: 'say', text});
        });
        box.add_child(this._entry);
    }

    _wrap(label) {
        // St coupe les libellés par « … » sauf si on le lui interdit.
        label.clutter_text.set({
            line_wrap: true,
            line_wrap_mode: Pango.WrapMode.WORD_CHAR,
            ellipsize: Pango.EllipsizeMode.NONE,
        });
        return label;
    }

    // Événements du démon

    _onEvent(event) {
        switch (event.ev) {
        case 'state':
            this._setState(event.state);
            break;
        case 'levels':
            if (this.menu.isOpen)
                this._spectrum.setLevels(event.src, event.bands);
            break;
        case 'partial':
            this._partial.text = event.text;
            this._partial.visible = event.text.length > 0;
            break;
        case 'user':
            this._addMessage('user', event.text);
            break;
        case 'assistant_start':
            this._assistantText = '';
            this._assistantLabel = this._addMessage('claude', '…');
            break;
        case 'assistant_delta':
            if (this._assistantLabel) {
                this._assistantText += event.text;
                this._assistantLabel.text = this._assistantText;
                this._queueScroll();
            }
            break;
        case 'assistant_end':
            if (this._assistantLabel)
                this._assistantLabel.text = event.text.trim() || '…';
            this._assistantLabel = null;
            break;
        case 'reset':
            this._messages.destroy_all_children();
            this._placeholder = null;
            this._assistantLabel = null;
            this._addMessage('info', 'Nouvelle conversation.');
            break;
        case 'error':
            this._addMessage('error', event.message);
            break;
        }
    }

    _onDaemonExit(message) {
        this._addMessage('error', message);
        this._partial.visible = false;
        this._setState('off');
    }

    _addMessage(kind, text) {
        if (this._placeholder) {
            this._placeholder.destroy();
            this._placeholder = null;
        }
        // Une réponse interrompue reste telle quelle.
        if (kind === 'user' && this._assistantLabel) {
            if (this._assistantLabel.text === '…')
                this._assistantLabel.text = '(interrompu)';
            this._assistantLabel = null;
        }
        const label = this._wrap(new St.Label({
            text,
            style_class: `causette-msg causette-msg-${kind}`,
            x_expand: true,
        }));
        this._messages.add_child(label);
        const children = this._messages.get_children();
        for (let i = 0; i < children.length - MAX_MESSAGES; i++)
            children[i].destroy();
        this._queueScroll();
        return label;
    }

    _queueScroll() {
        if (this._scrollId)
            return;
        this._scrollId = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            this._scrollId = 0;
            this._scrollToEnd();
            return GLib.SOURCE_REMOVE;
        });
    }

    _scrollToEnd() {
        const adjustment = this._scroll.vadjustment;
        if (adjustment)
            adjustment.value = adjustment.upper;
    }

    _setState(state) {
        this._state = state;
        this._status.text = STATUS[state] ?? state;
        for (const s of STATES) {
            this._icon.remove_style_class_name(`causette-${s}`);
            this._mic.remove_style_class_name(`causette-${s}`);
        }
        this._icon.add_style_class_name(`causette-${state}`);
        this._mic.add_style_class_name(`causette-${state}`);
        this._micIcon.icon_name = MIC_ICON[state] ?? 'audio-input-microphone-symbolic';
        this._mic.accessible_name = state === 'listening' ? 'Finir la phrase'
            : MIC_ICON[state] ? 'Interrompre' : 'Parler';

        // L'icône du panneau respire pendant que Claude réfléchit.
        this._icon.remove_all_transitions();
        this._icon.opacity = 255;
        if (state === 'transcribing' || state === 'thinking' || state === 'loading') {
            this._icon.ease({
                opacity: 110,
                duration: 700,
                mode: Clutter.AnimationMode.EASE_IN_OUT_SINE,
                autoReverse: true,
                repeatCount: -1,
            });
        }
        if (state !== 'listening' && state !== 'speaking')
            this._spectrum.clear();
    }

    /** Comme le bouton micro : écoute, ou coupe ce qui est en cours. */
    toggle() {
        this._daemon.send({cmd: 'toggle'});
    }

    destroy() {
        if (this._scrollId) {
            GLib.source_remove(this._scrollId);
            this._scrollId = 0;
        }
        this._icon.remove_all_transitions();
        this._daemon.destroy();
        super.destroy();
    }
});

export default class CausetteExtension extends Extension {
    enable() {
        this._indicator = new CausetteIndicator(this);
        Main.panel.addToStatusArea(this.uuid, this._indicator);
        this._grabShortcut();
    }

    disable() {
        this._ungrabShortcut();
        this._indicator?.destroy();
        this._indicator = null;
    }

    _grabShortcut() {
        // Mutter relit la clé quand les préférences la changent.
        Main.wm.addKeybinding('toggle-shortcut', this.getSettings(),
            Meta.KeyBindingFlags.IGNORE_AUTOREPEAT,
            Shell.ActionMode.NORMAL | Shell.ActionMode.OVERVIEW | Shell.ActionMode.POPUP,
            () => this._indicator?.toggle());
    }

    _ungrabShortcut() {
        Main.wm.removeKeybinding('toggle-shortcut');
    }

    /** Le dossier backend/ du dépôt : l'extension y est liée par un lien symbolique. */
    get backendDir() {
        let dir = this.path;
        try {
            const info = Gio.File.new_for_path(this.path).query_info(
                'standard::is-symlink,standard::symlink-target',
                Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, null);
            if (info.get_is_symlink()) {
                const target = info.get_symlink_target();
                dir = GLib.path_is_absolute(target) ? target
                    : GLib.build_filenamev([GLib.path_get_dirname(this.path), target]);
            }
        } catch {}
        return GLib.build_filenamev([GLib.path_get_dirname(dir), 'backend']);
    }
}
