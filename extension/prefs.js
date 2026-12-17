// Préférences de Causette : le raccourci clavier du micro.

import Adw from 'gi://Adw';
import Gdk from 'gi://Gdk';
import Gtk from 'gi://Gtk';

import {ExtensionPreferences} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';

const KEY = 'toggle-shortcut';
const SCHEMA = 'org.gnome.shell.extensions.causette';

/** Sans modificateur, seules les touches F et les touches spéciales (média, Copilot…) passent. */
function allowedAlone(keyval) {
    return (keyval >= Gdk.KEY_F1 && keyval <= Gdk.KEY_F35) || keyval >= 0x10080000;
}

export default class CausettePreferences extends ExtensionPreferences {
    fillPreferencesWindow(window) {
        const settings = this.getSettings(SCHEMA);

        const row = new Adw.ActionRow({
            title: 'Raccourci du micro',
            subtitle: 'Comme le bouton micro : écoute, envoie la phrase ou coupe Claude',
            activatable: true,
        });
        const label = new Gtk.ShortcutLabel({disabled_text: 'Aucun', valign: Gtk.Align.CENTER});
        row.add_suffix(label);
        const sync = () => {
            label.accelerator = settings.get_strv(KEY)[0] ?? '';
        };
        settings.connect(`changed::${KEY}`, sync);
        sync();
        row.connect('activated', () => this._capture(window, settings));

        const reset = new Gtk.Button({
            icon_name: 'edit-undo-symbolic',
            tooltip_text: 'Revenir à la touche Copilot',
            valign: Gtk.Align.CENTER,
            css_classes: ['flat'],
        });
        reset.connect('clicked', () => settings.reset(KEY));
        row.add_suffix(reset);

        const group = new Adw.PreferencesGroup({title: 'Clavier'});
        group.add(row);
        const page = new Adw.PreferencesPage();
        page.add(group);
        window.add(page);
    }

    _capture(window, settings) {
        const dialog = new Adw.AlertDialog({
            heading: 'Nouveau raccourci',
            body: 'Appuie sur la combinaison voulue.\nÉchap annule, Retour arrière retire le raccourci.',
        });
        dialog.add_response('cancel', 'Annuler');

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
            // Le symbole dépend des modificateurs : Maj+Copilot donne XF86Assistant, alors que
            // Mutter attend celui de la touche seule (F23) accompagné de <Shift>.
            const [ok, base] = controller.get_widget().get_display()
                .translate_key(keycode, 0, controller.get_group());
            const key = ok && base ? base : keyval;
            // accelerator_valid refuse les modificateurs seuls : on attend la touche suivante.
            if (!Gtk.accelerator_valid(key, mods) || (!mods && !allowedAlone(key)))
                return true;
            settings.set_strv(KEY, [Gtk.accelerator_name(key, mods)]);
            dialog.close();
            return true;
        });
        dialog.add_controller(keys);

        // Sinon GNOME garde pour lui les raccourcis déjà pris, dont celui de Causette.
        const surface = window.get_surface();
        surface?.inhibit_system_shortcuts(null);
        dialog.connect('closed', () => surface?.restore_system_shortcuts());
        dialog.present(window);
    }
}
