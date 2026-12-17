// Causette: talk to Claude from the top bar. A click on the icon opens the
// conversation window; the microphone button listens, and Claude's answer is
// shown and read out loud.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Meta from 'gi://Meta';
import Pango from 'gi://Pango';
import Shell from 'gi://Shell';
import St from 'gi://St';

import {Extension, gettext as _} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

import {DaemonClient} from './daemon.js';
import {Spectrum} from './spectrum.js';

const BANDS = 24;
const MAX_MESSAGES = 60;
const STATES = ['loading', 'idle', 'listening', 'transcribing', 'thinking', 'speaking', 'permission'];

// A function, not a constant: gettext only works once the extension object exists.
function statusText(state) {
    const texts = {
        off: _('Click the microphone to talk'),
        loading: _('Loading models…'),
        idle: _('Click the microphone to talk'),
        listening: _('Listening…'),
        transcribing: _('Transcribing…'),
        thinking: _('Claude is thinking…'),
        speaking: _('Claude is speaking'),
        permission: _('Claude is waiting for your answer'),
    };
    return texts[state] ?? state;
}

const MIC_ICON = {
    listening: 'media-record-symbolic',
    transcribing: 'process-stop-symbolic',
    thinking: 'media-playback-stop-symbolic',
    speaking: 'media-playback-stop-symbolic',
    permission: 'media-playback-stop-symbolic',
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
        this._permissions = new Map();  // request id → its card's buttons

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
            // First opening: load the models while the user reads.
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

        // Header: icon, name, state, new conversation, preferences.
        const header = new St.BoxLayout({style_class: 'causette-header'});
        header.add_child(new St.Icon({gicon: this._gicon('causette-symbolic.svg'), icon_size: 20}));
        const titles = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL, x_expand: true});
        this._title = new St.Label({text: 'Causette', style_class: 'causette-title'});
        titles.add_child(this._title);
        this._status = new St.Label({style_class: 'causette-status'});
        titles.add_child(this._status);
        header.add_child(titles);
        const reset = new St.Button({
            style_class: 'causette-header-button',
            child: new St.Icon({icon_name: 'edit-clear-all-symbolic', icon_size: 16}),
            accessible_name: _('New conversation'),
            y_align: Clutter.ActorAlign.CENTER,
        });
        reset.connect('clicked', () => this._daemon.send({cmd: 'reset'}));
        header.add_child(reset);
        const prefs = new St.Button({
            style_class: 'causette-header-button',
            child: new St.Icon({icon_name: 'emblem-system-symbolic', icon_size: 16}),
            accessible_name: _('Preferences'),
            y_align: Clutter.ActorAlign.CENTER,
        });
        prefs.connect('clicked', () => {
            this.menu.close();
            this._extension.openPreferences();
        });
        header.add_child(prefs);
        box.add_child(header);

        // The conversation.
        this._messages = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            style_class: 'causette-messages',
            x_expand: true,
        });
        this._placeholder = new St.Label({
            text: _('Ask your question out loud or type it below.'),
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

        // What the transcription hears right now.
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
            accessible_name: _('Talk'),
        });
        this._mic.connect('clicked', () => this.toggle());
        box.add_child(this._mic);

        this._entry = new St.Entry({
            style_class: 'causette-entry',
            hint_text: _('Write to Claude…'),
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
        // St ellipsizes labels unless told not to.
        label.clutter_text.set({
            line_wrap: true,
            line_wrap_mode: Pango.WrapMode.WORD_CHAR,
            ellipsize: Pango.EllipsizeMode.NONE,
        });
        return label;
    }

    // Daemon events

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
            this._addMessage('info', _('New conversation.'));
            break;
        case 'error':
            this._addMessage('error', event.message);
            break;
        case 'project':
            // Several projects: show which one the next sentence goes to.
            this._title.text = event.names?.length > 1 ? `Causette · ${event.name}` : 'Causette';
            break;
        case 'permission':
            this._addPermission(event);
            break;
        case 'permission_done':
            this._settlePermission(event);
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
        // An interrupted answer stays as it is.
        if (kind === 'user' && this._assistantLabel) {
            if (this._assistantLabel.text === '…')
                this._assistantLabel.text = _('(interrupted)');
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

    _addPermission(event) {
        const card = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            style_class: 'causette-msg causette-msg-permission',
            x_expand: true,
        });
        const how = event.voice
            ? _('Say “%s” or click Approve.').format(event.word)
            : _('This one is approved with a click only.');
        card.add_child(this._wrap(new St.Label({
            text: [event.project, event.tool, how].filter(Boolean).join(' · '),
            style_class: 'causette-permission-title',
        })));
        card.add_child(this._wrap(new St.Label({text: event.detail, style_class: 'causette-permission-detail'})));
        const buttons = new St.BoxLayout({style_class: 'causette-permission-buttons'});
        for (const [allow, label] of [[true, _('Approve')], [false, _('Refuse')]]) {
            const button = new St.Button({
                label,
                style_class: `causette-permission-button${allow ? ' causette-permission-approve' : ''}`,
                can_focus: true,
            });
            button.connect('clicked', () => {
                buttons.reactive = false;
                this._daemon.send({cmd: 'permission', id: event.id, allow});
            });
            buttons.add_child(button);
        }
        card.add_child(buttons);
        this._addCard(card);
        this._permissions.set(event.id, {card, buttons});
        // Old messages are trimmed, and a new conversation clears them all.
        card.connect('destroy', () => this._permissions.delete(event.id));
        // The buttons are the only way to approve a command: show them.
        this.menu.open();
    }

    _settlePermission(event) {
        const entry = this._permissions.get(event.id);
        if (!entry)
            return;
        this._permissions.delete(event.id);
        entry.buttons.destroy();
        const texts = {
            voice: event.allow ? _('Approved by voice') : _('Refused by voice'),
            click: event.allow ? _('Approved with a click') : _('Refused with a click'),
            cancel: _('Cancelled'),
        };
        let text = texts[event.by] ?? (event.allow ? _('Approved') : _('Refused'));
        if (event.by === 'voice' && event.heard)
            text = _('%s (heard: “%s”)').format(text, event.heard);
        entry.card.add_child(new St.Label({text, style_class: 'causette-permission-status'}));
    }

    _addCard(card) {
        if (this._placeholder) {
            this._placeholder.destroy();
            this._placeholder = null;
        }
        this._messages.add_child(card);
        // The card's height is only known once laid out: scroll after that.
        const id = card.connect('notify::allocation', () => {
            card.disconnect(id);
            this._queueScroll();
        });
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
        this._status.text = statusText(state);
        for (const s of STATES) {
            this._icon.remove_style_class_name(`causette-${s}`);
            this._mic.remove_style_class_name(`causette-${s}`);
        }
        this._icon.add_style_class_name(`causette-${state}`);
        this._mic.add_style_class_name(`causette-${state}`);
        this._micIcon.icon_name = MIC_ICON[state] ?? 'audio-input-microphone-symbolic';
        this._mic.accessible_name = state === 'listening' ? _('Finish the sentence')
            : MIC_ICON[state] ? _('Interrupt') : _('Talk');

        // The panel icon pulses while Causette loads, transcribes or waits for Claude.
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

    /** Same as the microphone button: listen, or stop what is going on. */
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
        // Mutter rebinds the shortcut by itself when the preferences change the key.
        Main.wm.addKeybinding('toggle-shortcut', this.getSettings(),
            Meta.KeyBindingFlags.IGNORE_AUTOREPEAT,
            Shell.ActionMode.NORMAL | Shell.ActionMode.OVERVIEW | Shell.ActionMode.POPUP,
            () => this._indicator?.toggle());
    }

    _ungrabShortcut() {
        Main.wm.removeKeybinding('toggle-shortcut');
    }

    /** The repository's backend/ folder: the extension is a symlink into the repository. */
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
