<p align="center"><img src="docs/logo.svg" width="96" height="96" alt="Causette logo: a white robot head on an orange background"></p>

# Causette

Talk to Claude out loud from the GNOME top bar. A robot head sits on the right of the panel; a click opens a small window with the microphone button, the voice spectrum, the live transcription and the conversation. Claude answers in writing in the window and out loud.

Everything runs locally except Claude itself: transcription (Cohere Transcribe 2 Nano through CrispASR) and speech (Piper) stay on the machine. Claude goes through the Claude Code CLI, so through the user's subscription, without an API key.

## Installation

You need GNOME Shell 51 (the only version tested), [uv](https://docs.astral.sh/uv/), `parec` and `pacat` (PipeWire or PulseAudio; interrupting by voice needs PipeWire), `glib-compile-schemas`, `msgfmt` and the [Claude Code CLI](https://claude.com/claude-code), logged in.

```sh
git clone https://github.com/Gheop/causette.git
cd causette
./install.sh
```

The script sets up the daemon's Python environment and downloads the Piper voice `fr_FR-siwis-medium` (63 MB) and the Cohere Transcribe 2 Nano model (504 MB, SHA-256 checked, reused from the Minutes app if it is already there). It compiles the settings schema and the translations, links `extension/` into `~/.local/share/gnome-shell/extensions/causette@gheop.github` and enables the extension. On Wayland, log out and back in afterwards.

The French Vosk model (66 MB, needs `unzip`) is only downloaded with `./install.sh --vosk`, or when the config already sets `stt_engine = "vosk"`. Without it, Causette has no fallback if the Cohere model fails to load: the window then says so.

## Usage

- **Microphone button**: Causette listens. The sentence goes out by itself after 0.9 s of silence; a click while listening sends it right away.
- **While Claude is thinking or talking**, just talk over it: Claude stops and Causette listens to what comes next. It takes a real sentence: a lone "stop" or "no" may not be enough, and the first words are sometimes lost.
- **The button then turns into a square**: a click also interrupts Claude and gives you the floor.
- **A keyboard shortcut** does the same as the microphone button without opening the window: it starts listening, sends the sentence or interrupts Claude. The panel icon shows where things stand. By default it is the Copilot key (Super+Shift+F23 for GNOME); the gear in the window opens the preferences, where you can change it.
- **After each answer**, Causette listens again for 8 s. If it hears nothing, it goes back to waiting.
- **The field at the bottom** sends a typed message, for when talking is not an option.
- **The icon at the top right of the window** starts a new conversation.

The bars are white when you talk and orange when Claude talks. The panel icon turns orange as soon as Causette listens or answers.

When the screen locks, GNOME disables the extension: the daemon stops and the conversation starts over after unlocking. Causette therefore never listens while the screen is locked.

## Project mode

By default Causette is a plain conversation partner: Claude has no tools and sees no files. With `project = "~/src/my-game"` in the config, Causette talks instead to Claude Code in that folder: with its tools and the project's `CLAUDE.md`, in a copy of the latest session of the project (or of `project_session`). You can ask where things stand, whether an idea is doable, or give instructions, out loud. The copy (`--fork-session`) leaves the original session untouched, even if it is open in a terminal; the copy is saved, so `claude --resume` finds it later.

Whenever Claude wants to change something, Causette asks you, out loud and in the window:

- **Editing a file inside the project**: say the approval word alone (`valide` in French, `approve` in English), or click Approve. Anything else is a refusal: another word, a sentence that contains the word ("ne valide pas"), or 8 s of silence. The question Causette asks never contains the word, so its own echo cannot answer it.
- **Everything else** is approved with a click only: shell commands, web access, other tools, files outside the project, and files that could run commands later or hold secrets (`.git/`, `.claude/`, `.husky/`, `.githooks/`, `CLAUDE.md`, `.env*`). A misheard word must not push to a public repository or delete files. The window opens by itself on the request; the keyboard shortcut and the microphone button refuse it and interrupt Claude.

Claude Code itself lets read-only commands through without asking (`ls`, `git status`, reading files). Your settings and the project's are not loaded (`--setting-sources ""`): your default permission mode or an allow rule of the project would otherwise approve tools without asking Causette. Subagents go through the same requests. Approving once never becomes a rule for the rest of the session.

With synthetic speech played into a fake microphone, the real transcription accepted "Valide", "Valide." and "Validé !" and refused "Ne valide pas.", "Oui, vas-y.", "Valide, valide.", a TV-like sentence containing "valide" and silence. It has not been tried with a real voice in a real room yet.

The new conversation button starts a fresh copy of the latest session of the project, which can be the previous voice conversation.

### Several projects

List them in a `[projects]` table, at the end of `config.toml` (in TOML, every key after a table header belongs to that table):

```toml
[projects]
mantan = "~/src/mantan"
sbox = { path = "~/src/sbox-jeu", aliases = ["s&box", "esbox", "le jeu"] }
causette = { path = "~/src/causette", session = "voice" }
```

Start a sentence with a project's name or one of its aliases to address it: "Mantan, where are the tests at?", then "S&box, is a two-player mode doable?". A sentence without a name goes to the project addressed last; the first project in the list is the starting one. The window title shows the current project, and each approval card shows which project asks.

Transcription garbles names: with Cohere, "Mantan" comes out as "Montant" or "Mentant", "S&box" as "S-Box" or "S et boxe", "Causette" as "Cosette". The name and aliases are therefore also recognized approximately, as the first word or words of the sentence, but only when followed by a pause, which Cohere writes as a comma ("Montant, où en sont les tests ?"). That rule keeps ordinary sentences out: "Montant total, combien ?" or "Manon, regarde ça." go to the current project. A `&` in an alias also matches "et" and "and".

Without a pause, only the exact name or an exact alias counts, so a sentence like "Cosette ajoute une option" stays with the current project. The window shows what was heard: when a name is often missed, add that spelling to the project's aliases (`aliases = ["cosette"]`). An alias that is an ordinary word, like `montant`, then also catches sentences that start with it. A question sent to the wrong project is harmless: it only answers, and changes still need your approval. Vosk writes no punctuation, so with it only exact names and aliases work.

Each project keeps its own Claude Code, so coming back to a project resumes where you left it: the first project starts with Causette, the others the first time you address them. One project works at a time: any new question, spoken or typed, interrupts the one still working, which stops where it was. The new conversation button starts every project over.

## Languages

Causette is set up for French: the default voice is French, `language = "fr"`, and the optional Vosk model is French. Claude answers in the language set by `language`. To talk in another language, set `language` to one that Cohere Transcribe supports and `voice` to a Piper voice in that language ([list of voices](https://huggingface.co/rhasspy/piper-voices)).

The interface follows the GNOME language. It ships in English and French; translations live in `po/`, one `.po` file per language, and `install.sh` compiles them.

## Settings

In `~/.config/causette/config.toml`, all optional (defaults below):

```toml
model = "sonnet"            # Claude model: "haiku" answers faster, "opus" thinks more
tools = ""                  # Claude Code tools allowed, "" for none (e.g. "WebSearch")
system_prompt_extra = ""    # instructions added to the system prompt
project = ""                # project mode with one project: its folder (see below)
project_session = ""        # session to copy, id or name; "" for the latest one
approve_word = ""           # word that approves by voice; "" for "valide" in French, "approve" in English

voice = "~/.local/share/causette/voices/fr_FR-siwis-medium.onnx"
voice_speed = 1.0

stt_engine = "cohere"       # "vosk": lighter, much less accurate (install.sh --vosk)
cohere_model = ""           # empty: ~/.local/share/causette/models, then the Minutes model
stt_threads = 8
language = "fr"             # language of the transcription and of Claude's answers

mic_device = ""             # PipeWire source, "" for the default one
speaker_device = ""

silence_ms = 900            # silence that ends a sentence
wait_s = 8.0                # how long to wait for a sentence before pausing
auto_listen = true          # listen again after each answer
barge_in = true             # interrupt Claude by talking over it
barge_ms = 300              # speech needed to interrupt Claude: raise it if Claude interrupts itself
```

The daemon reads its config each time it starts. Restarting it does not require logging out: kill it (`pkill -f causette-daemon`) and the extension starts it again on the next click.

The keyboard shortcut is a GNOME setting, changed from the preferences (gear icon in the window, or `gnome-extensions prefs causette@gheop.github`).

## How it works

The extension (`extension/`) only displays things. The work happens in a Python daemon (`backend/`), started the first time the window opens and stopped with the extension. They talk in JSON lines over stdin/stdout; the protocol is described at the top of `backend/src/causette/daemon.py`.

| Step | Tool | Measured time (Core Ultra 7 155H, no GPU) |
|---|---|---|
| End of sentence | Silero VAD (shipped with faster-whisper) | 0.9 s of silence |
| Interrupting by voice | PipeWire's WebRTC echo cancellation, then the same VAD | 0.6 to 2.9 s depending on the run, with or without echo (virtual test bench) |
| Live text | Cohere Transcribe 2 Nano (CrispASR), the whole sentence transcribed again every 0.4 s | 0.1 to 0.3 s per pass |
| Final sentence | the same model, one last time | 0.2 to 0.3 s |
| Answer | `claude -p` in stream-json, kept open | ~1 s before the first word (Sonnet) |
| Voice | Piper, sentence by sentence as soon as each one arrives | 0.3 s per sentence |

About 2 s pass between the end of the question and the start of the voice. On the same sentences, Whisper small took 2.3 s per sentence with more errors, and Vosk small, instant, wrote "de plus de" for "deux plus deux".

Outside project mode, Claude runs without tools, without `CLAUDE.md` or user settings (`--setting-sources ""`), without saving the session, with a system prompt written for speech: short answers, no markdown. In project mode, the voice instructions are added to Claude Code's own system prompt (`--append-system-prompt`), and permission requests come to the daemon over the same stream-json pipe (`--permission-prompt-tool stdio`).

To hear the user while Claude talks without Claude hearing itself, the daemon starts its own PipeWire (`pipewire -c ~/.local/state/causette/aec.conf`) that loads the echo cancellation module. Piper plays into its sink `causette-aec-sink`, and the microphone is read from `causette-aec-source`, with Claude's voice removed. While the conversation lasts, PipeWire runs in 10 ms blocks, the size WebRTC works with; with the default block sizes, the voice lost a block every 150 ms or so and crackled.

This module keeps the physical microphone active while it runs, so Causette only starts it at the beginning of a conversation (in 15 to 40 ms) and stops it as soon as it goes back to waiting. GNOME's microphone indicator therefore stays on for the whole conversation, Claude's answers included, and goes off when idle.

The first second and a half of Claude's voice cannot interrupt Claude, while the echo cancellation settles. After that, it takes 300 ms of clear speech within a 450 ms window (Silero above 0.7). On a bench where Claude's voice came back into the microphone without loss, leftover echo never went beyond 200 ms, and none of the 11 echo-only runs interrupted Claude.

These figures come from a bench of virtual devices, with digital echo and synthetic voices, not from a real voice in a real room. While Claude talks, the echo cancellation also dampens the user's voice for its first seconds, even with no echo to remove: the interruption then comes on the second sentence rather than the first, and a short interjection does not interrupt Claude. The button remains the reliable way. If short words do not interrupt, lower `barge_ms` towards 150. A false interruption sends Claude a few badly transcribed words of its own voice: if Claude interrupts itself, raise `barge_ms` or set `barge_in = false`. If the echo cancellation output saturates, the daemon restarts it once, then falls back to the raw microphone for the session.

If PipeWire or its module is missing, or with `barge_in = false`, the microphone only opens while listening and only the button interrupts Claude.

Logs: `~/.local/state/causette/daemon.log` (daemon) and `claude.log` (CLI errors).

## License

[MIT](LICENSE).

## README changelog

| Version | Date       | Changes                  |
|---------|------------|--------------------------|
| 2.3.1   | 2026-12-17 | Describe name recognition from measured transcriptions |
| 2.3.0   | 2026-12-17 | Add the Several projects section |
| 2.2.0   | 2026-12-17 | Add the Project mode section and its settings |
| 2.1.1   | 2026-12-17 | Document the optional Vosk model |
| 2.1.0   | 2026-12-17 | Add the License section |
| 2.0.0   | 2026-12-17 | Translate the README to English, add the logo and the Languages section |
| 1.0.3   | 2026-12-17 | Document the keyboard shortcut, its preferences and the robot icon |
| 1.0.2   | 2026-12-16 | Document interrupting Claude by voice and its echo cancellation |
| 1.0.1   | 2026-12-15 | Document Cohere Transcribe as speech engine |
| 1.0.0   | 2026-12-15 | Initialize the README    |
