// Causette preferences: the keyboard shortcut of the microphone button.

import Adw from 'gi://Adw';
import Gdk from 'gi://Gdk';
import Gtk from 'gi://Gtk';

import {ExtensionPreferences, gettext as _} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';

const KEY = 'toggle-shortcut';
const SCHEMA = 'org.gnome.shell.extensions.causette';

/** Without a modifier, only F keys and special keys (media, Copilot…) are accepted. */
function allowedAlone(keyval) {
    return (keyval >= Gdk.KEY_F1 && keyval <= Gdk.KEY_F35) || keyval >= 0x10080000;
}

export default class CausettePreferences extends ExtensionPreferences {
    fillPreferencesWindow(window) {
        const settings = this.getSettings(SCHEMA);

        const row = new Adw.ActionRow({
            title: _('Microphone shortcut'),
            subtitle: _('Same as the microphone button: listen, send the sentence or interrupt Claude'),
            activatable: true,
        });
        const label = new Gtk.ShortcutLabel({disabled_text: _('None'), valign: Gtk.Align.CENTER});
        row.add_suffix(label);
        const sync = () => {
            label.accelerator = settings.get_strv(KEY)[0] ?? '';
        };
        settings.connect(`changed::${KEY}`, sync);
        sync();
        row.connect('activated', () => this._capture(window, settings));

        const reset = new Gtk.Button({
            icon_name: 'edit-undo-symbolic',
            tooltip_text: _('Back to the Copilot key'),
            valign: Gtk.Align.CENTER,
            css_classes: ['flat'],
        });
        reset.connect('clicked', () => settings.reset(KEY));
        row.add_suffix(reset);

        const group = new Adw.PreferencesGroup({title: _('Keyboard')});
        group.add(row);
        const page = new Adw.PreferencesPage();
        page.add(group);
        window.add(page);
    }

    _capture(window, settings) {
        const dialog = new Adw.AlertDialog({
            heading: _('New shortcut'),
            body: _('Press the keys you want.\nEscape cancels, Backspace removes the shortcut.'),
        });
        dialog.add_response('cancel', _('Cancel'));

        const keys = new Gtk.EventControllerKey({propagation_phase: Gtk.PropagationPhase.CAPTURE});
        keys.connect('key-pressed', (controller, keyval, keycode, state) => {
            const mods = state & Gtk.accelerator_get_default_mod_mask();
            if (!mods && keyval === Gdk.KEY_Escape) {
                dialog.close();
                return true;
            }
            if (!mods && keyval === Gdk.KEY_BackSpace) {
                settings.set_strv(KEY, []);
                dialog.close();
                return true;
            }
            // The keysym depends on the modifiers: Shift+Copilot gives XF86Assistant, while
            // Mutter expects the keysym of the key alone (F23) along with <Shift>.
            const [ok, base] = controller.get_widget().get_display()
                .translate_key(keycode, 0, controller.get_group());
            const key = ok && base ? base : keyval;
            // accelerator_valid rejects lone modifiers: wait for the next key.
            if (!Gtk.accelerator_valid(key, mods) || (!mods && !allowedAlone(key)))
                return true;
            settings.set_strv(KEY, [Gtk.accelerator_name(key, mods)]);
            dialog.close();
            return true;
        });
        dialog.add_controller(keys);

        // Otherwise GNOME keeps the shortcuts already in use for itself, Causette's included.
        const surface = window.get_surface();
        surface?.inhibit_system_shortcuts(null);
        dialog.connect('closed', () => surface?.restore_system_shortcuts());
        dialog.present(window);
    }
}
