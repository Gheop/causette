// Le démon Python fait tout le travail lourd (micro, transcription, Claude,
// voix) hors du processus de gnome-shell. On lui parle en lignes JSON sur
// stdin/stdout ; il se relance au besoin sans toucher à la session.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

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
            this._onExit(`Démon introuvable : ${this._argv[0]} (${e.message})`);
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
                return;  // arrêt demandé par stop()
            this._forget();
            const status = proc.get_if_exited() ? `code ${proc.get_exit_status()}` : 'tué';
            this._onExit(`Le démon s'est arrêté (${status}), voir ~/.local/state/causette/daemon.log`);
        });
        return true;
    }

    send(message) {
        if (!this.start())
            return;
        try {
            this._stdin.write_all(this._encoder.encode(`${JSON.stringify(message)}\n`), null);
        } catch (e) {
            console.warn(`Causette : écriture vers le démon impossible : ${e.message}`);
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
        // Le démon range ses processus (claude, pacat) en moins d'une seconde ;
        // passé ce délai on le tue, ses enfants suivent (PR_SET_PDEATHSIG).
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
                console.warn(`Causette : lecture du démon interrompue : ${e.message}`);
        }
    }
}
