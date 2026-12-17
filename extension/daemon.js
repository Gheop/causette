// The Python daemon does all the heavy work (microphone, transcription, Claude,
// voice) outside the gnome-shell process. We talk to it in JSON lines over
// stdin/stdout; it can be restarted at any time without touching the session.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

import {gettext as _} from 'resource:///org/gnome/shell/extensions/extension.js';

export class DaemonClient {
    constructor(argv, onEvent, onExit) {
        this._argv = argv;
        this._onEvent = onEvent;
        this._onExit = onExit;
        this._proc = null;
        this._stdin = null;
        this._cancellable = null;
        this._killTimer = 0;
        this._encoder = new TextEncoder();
    }

    get running() {
        return this._proc !== null;
    }

    start() {
        if (this._proc)
            return true;
        let proc;
        try {
            proc = Gio.Subprocess.new(this._argv,
                Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDOUT_PIPE);
        } catch (e) {
            this._onExit(_('Daemon not found: %s (%s)').format(this._argv[0], e.message));
            return false;
        }
        this._proc = proc;
        this._stdin = proc.get_stdin_pipe();
        this._cancellable = new Gio.Cancellable();
        const stdout = new Gio.DataInputStream({
            base_stream: proc.get_stdout_pipe(),
            close_base_stream: true,
        });
        this._readLoop(stdout, this._cancellable);
        proc.wait_async(null, (_p, res) => {
            try {
                proc.wait_finish(res);
            } catch {}
            if (this._proc !== proc)
                return;  // stop() asked for it
            this._forget();
            const status = proc.get_if_exited()
                ? _('exit code %d').format(proc.get_exit_status()) : _('killed');
            this._onExit(_('The daemon stopped (%s), see ~/.local/state/causette/daemon.log').format(status));
        });
        return true;
    }

    send(message) {
        if (!this.start())
            return;
        try {
            this._stdin.write_all(this._encoder.encode(`${JSON.stringify(message)}\n`), null);
        } catch (e) {
            console.warn(`Causette: cannot write to the daemon: ${e.message}`);
        }
    }

    stop() {
        const proc = this._proc;
        if (!proc)
            return;
        try {
            this._stdin.write_all(this._encoder.encode('{"cmd":"quit"}\n'), null);
            this._stdin.close(null);
        } catch {}
        this._forget();
        // The daemon cleans up its processes (claude, pacat) in under a second;
        // after that we kill it, and its children follow (PR_SET_PDEATHSIG).
        this._killTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 2000, () => {
            this._killTimer = 0;
            proc.force_exit();
            return GLib.SOURCE_REMOVE;
        });
        proc.wait_async(null, () => {
            if (this._killTimer) {
                GLib.source_remove(this._killTimer);
                this._killTimer = 0;
            }
        });
    }

    destroy() {
        this.stop();
    }

    _forget() {
        this._cancellable?.cancel();
        this._cancellable = null;
        this._proc = null;
        this._stdin = null;
    }

    async _readLoop(stream, cancellable) {
        const decoder = new TextDecoder();
        try {
            for (;;) {
                // eslint-disable-next-line no-await-in-loop
                const [line] = await stream.read_line_async(GLib.PRIORITY_DEFAULT, cancellable);
                if (line === null)
                    break;
                let event;
                try {
                    event = JSON.parse(decoder.decode(line));
                } catch {
                    continue;
                }
                this._onEvent(event);
            }
        } catch (e) {
            if (!e.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                console.warn(`Causette: reading from the daemon stopped: ${e.message}`);
        }
    }
}
