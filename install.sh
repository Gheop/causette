#!/usr/bin/env bash
# Installe Causette pour l'utilisateur courant : environnement Python du démon,
# voix Piper et modèles de transcription, puis lien de l'extension dans GNOME Shell.
# Relançable sans risque : ce qui est déjà là n'est pas retéléchargé.
set -euo pipefail

repo=$(cd "$(dirname "$0")" && pwd)
uuid=causette@gheop.github
data=${XDG_DATA_HOME:-$HOME/.local/share}/causette
voice=fr_FR-siwis-medium
vosk=vosk-model-small-fr-0.22

need() {
    command -v "$1" >/dev/null || { echo "Il manque $1 : $2" >&2; exit 1; }
}
need uv "https://docs.astral.sh/uv/"
need parec "paquet pulseaudio-utils (ou pipewire-pulseaudio)"
need pacat "paquet pulseaudio-utils (ou pipewire-pulseaudio)"
need curl "paquet curl"
need unzip "paquet unzip"
need glib-compile-schemas "paquet glib2"
[[ -x $HOME/.local/bin/claude ]] || need claude "https://claude.com/claude-code"

echo "→ Démon Python"
(cd "$repo/backend" && uv sync --quiet)

echo "→ Voix Piper $voice"
mkdir -p "$data/voices"
for ext in onnx onnx.json; do
    file="$data/voices/$voice.$ext"
    [[ -s $file ]] || curl -fsSL -o "$file" \
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/siwis/medium/$voice.$ext"
done

echo "→ Modèle Cohere Transcribe 2 Nano"
cohere=cohere-transcribe-2-nano-q8_0.gguf
cohere_rev=3288e3c84a0c6deb017035da4ff25406c2874f4e
cohere_sha=190d17c4cc5eb57cea55d4b8dae41ec1c033c6f7e8a7bd1efcd526d0cc4e9037
minutes_copy=${XDG_DATA_HOME:-$HOME/.local/share}/minutes/models/$cohere
if [[ -s $data/models/$cohere ]]; then
    :
elif [[ -s $minutes_copy ]]; then
    echo "  celui de l'app Minutes sera utilisé : $minutes_copy"
else
    mkdir -p "$data/models"
    curl -fL --progress-bar -o "$data/models/$cohere.part" \
        "https://huggingface.co/cstr/cohere-transcribe-2.0-nano-GGUF/resolve/$cohere_rev/$cohere"
    echo "$cohere_sha  $data/models/$cohere.part" | sha256sum -c --quiet
    mv "$data/models/$cohere.part" "$data/models/$cohere"
fi

echo "→ Modèle Vosk $vosk (secours)"
mkdir -p "$data/models"
if [[ ! -d $data/models/$vosk ]]; then
    zip=$(mktemp --suffix=.zip)
    curl -fsSL -o "$zip" "https://alphacephei.com/vosk/models/$vosk.zip"
    unzip -q "$zip" -d "$data/models"
    rm -f "$zip"
fi

echo "→ Extension $uuid"
ext_dir=${XDG_DATA_HOME:-$HOME/.local/share}/gnome-shell/extensions
mkdir -p "$ext_dir"
if [[ -e $ext_dir/$uuid && ! -L $ext_dir/$uuid ]]; then
    echo "$ext_dir/$uuid existe et n'est pas un lien : à retirer à la main" >&2
    exit 1
fi
# Le lien n'est compilé par personne : sans ce fichier, l'extension ne trouve pas ses réglages.
glib-compile-schemas "$repo/extension/schemas"
ln -sfn "$repo/extension" "$ext_dir/$uuid"
# Tant que le shell n'a pas vu l'extension, `gnome-extensions enable` échoue :
# on l'ajoute alors nous-mêmes à la liste lue à l'ouverture de session.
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

Causette est installée. Sous Wayland, GNOME Shell ne charge une nouvelle
extension qu'à l'ouverture de session : déconnecte-toi puis reconnecte-toi.
Journal du démon : ~/.local/state/causette/daemon.log
EOF
