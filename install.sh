#!/usr/bin/env bash
# Installs Causette for the current user: the daemon's Python environment, the
# Piper voice and the transcription models, then links the extension into GNOME Shell.
# Safe to run again: what is already there is not downloaded twice.
set -euo pipefail

repo=$(cd "$(dirname "$0")" && pwd)
uuid=causette@gheop.github
data=${XDG_DATA_HOME:-$HOME/.local/share}/causette
voice=fr_FR-siwis-medium
vosk=vosk-model-small-fr-0.22
config=${XDG_CONFIG_HOME:-$HOME/.config}/causette/config.toml

# The Vosk model (66 MB) only serves when stt_engine = "vosk": download it with
# --vosk, or when the config already asks for Vosk.
with_vosk=false
for arg in "$@"; do
    case $arg in
        --vosk) with_vosk=true ;;
        *) echo "Usage: $0 [--vosk]" >&2; exit 2 ;;
    esac
done
if [[ -f $config ]] && grep -qE '^[[:space:]]*stt_engine[[:space:]]*=[[:space:]]*["'"'"']vosk["'"'"']' "$config"; then
    with_vosk=true
fi

need() {
    command -v "$1" >/dev/null || { echo "Missing $1: $2" >&2; exit 1; }
}
need uv "https://docs.astral.sh/uv/"
need parec "package pulseaudio-utils (or pipewire-pulseaudio)"
need pacat "package pulseaudio-utils (or pipewire-pulseaudio)"
need curl "package curl"
if $with_vosk; then need unzip "package unzip"; fi
need glib-compile-schemas "package glib2 (libglib2.0-bin on Debian)"
need msgfmt "package gettext"
[[ -x $HOME/.local/bin/claude ]] || need claude "https://claude.com/claude-code"

echo "→ Python daemon"
(cd "$repo/backend" && uv sync --quiet)

echo "→ Piper voice $voice"
mkdir -p "$data/voices"
for ext in onnx onnx.json; do
    file="$data/voices/$voice.$ext"
    [[ -s $file ]] || curl -fsSL -o "$file" \
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/siwis/medium/$voice.$ext"
done

echo "→ Cohere Transcribe 2 Nano model"
cohere=cohere-transcribe-2-nano-q8_0.gguf
cohere_rev=3288e3c84a0c6deb017035da4ff25406c2874f4e
cohere_sha=190d17c4cc5eb57cea55d4b8dae41ec1c033c6f7e8a7bd1efcd526d0cc4e9037
minutes_copy=${XDG_DATA_HOME:-$HOME/.local/share}/minutes/models/$cohere
if [[ -s $data/models/$cohere ]]; then
    :
elif [[ -s $minutes_copy ]]; then
    echo "  using the copy of the Minutes app: $minutes_copy"
else
    mkdir -p "$data/models"
    curl -fL --progress-bar -o "$data/models/$cohere.part" \
        "https://huggingface.co/cstr/cohere-transcribe-2.0-nano-GGUF/resolve/$cohere_rev/$cohere"
    echo "$cohere_sha  $data/models/$cohere.part" | sha256sum -c --quiet
    mv "$data/models/$cohere.part" "$data/models/$cohere"
fi

if $with_vosk; then
    echo "→ Vosk model $vosk"
    mkdir -p "$data/models"
    if [[ ! -d $data/models/$vosk ]]; then
        zip=$(mktemp --suffix=.zip)
        curl -fsSL -o "$zip" "https://alphacephei.com/vosk/models/$vosk.zip"
        unzip -q "$zip" -d "$data/models"
        rm -f "$zip"
    fi
fi

echo "→ Extension $uuid"
ext_dir=${XDG_DATA_HOME:-$HOME/.local/share}/gnome-shell/extensions
mkdir -p "$ext_dir"
if [[ -e $ext_dir/$uuid && ! -L $ext_dir/$uuid ]]; then
    echo "$ext_dir/$uuid exists and is not a symlink: remove it by hand" >&2
    exit 1
fi
# Nobody compiles a symlinked extension: without these files, it finds neither its
# settings nor its translations (the daemon reads the same catalogs).
glib-compile-schemas "$repo/extension/schemas"
for po in "$repo"/po/*.po; do
    lang=$(basename "$po" .po)
    mkdir -p "$repo/extension/locale/$lang/LC_MESSAGES"
    msgfmt --check -o "$repo/extension/locale/$lang/LC_MESSAGES/causette.mo" "$po"
done
ln -sfn "$repo/extension" "$ext_dir/$uuid"
# Until the shell has seen the extension, `gnome-extensions enable` fails:
# then add it ourselves to the list read when the session starts.
if ! gnome-extensions enable "$uuid" 2>/dev/null; then
    current=$(gsettings get org.gnome.shell enabled-extensions)
    if [[ $current != *"'$uuid'"* ]]; then
        if [[ $current == "@as []" || $current == "[]" ]]; then
            gsettings set org.gnome.shell enabled-extensions "['$uuid']"
        else
            gsettings set org.gnome.shell enabled-extensions "${current%]}, '$uuid']"
        fi
    fi
fi

cat <<EOF

Causette is installed. On Wayland, GNOME Shell only loads a new extension
when the session starts: log out and back in.
Daemon log: ~/.local/state/causette/daemon.log
EOF
