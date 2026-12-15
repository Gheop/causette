# Causette

Parler à Claude à voix haute depuis la barre du haut de GNOME. Le logo de Claude s'affiche à droite du panneau ; un clic ouvre une petite fenêtre avec le bouton micro, le spectre de la voix, la transcription en direct et la conversation. Claude répond par écrit dans la fenêtre et à voix haute.

Tout tourne en local sauf Claude lui-même : la transcription (Cohere Transcribe 2 Nano via CrispASR) et la voix (Piper) restent sur la machine. Claude passe par le CLI de Claude Code, donc par l'abonnement de l'utilisateur, sans clé API.

## Installation

Il faut GNOME Shell 51 (la seule version testée), [uv](https://docs.astral.sh/uv/), `parec` et `pacat` (PipeWire ou PulseAudio) et le [CLI de Claude Code](https://claude.com/claude-code), connecté.

```sh
./install.sh
```

Le script prépare l'environnement Python du démon et télécharge la voix Piper `fr_FR-siwis-medium` (63 Mo), le modèle Cohere Transcribe 2 Nano (504 Mo, somme SHA-256 vérifiée, repris de l'app Minutes s'il y est déjà) et le modèle Vosk français de secours (66 Mo). Il lie `extension/` dans `~/.local/share/gnome-shell/extensions/causette@gheop.github` et active l'extension. Sous Wayland, il faut ensuite se déconnecter et se reconnecter.

## Utilisation

- **Bouton micro** : Causette écoute. La phrase part toute seule après 0,9 s de silence ; un clic pendant l'écoute l'envoie tout de suite.
- **Pendant que Claude réfléchit ou parle**, le bouton devient un carré : un clic coupe Claude et rend la parole.
- **Après chaque réponse**, Causette réécoute 8 s. Sans rien entendre, elle se remet en attente.
- **Le champ du bas** envoie un message écrit, pour quand parler ne se prête pas.
- **L'icône en haut à droite de la fenêtre** démarre une nouvelle conversation.

Les barres sont blanches quand tu parles et orange quand Claude parle. L'icône du panneau passe à l'orange dès que Causette écoute ou répond.

Au verrouillage de l'écran, GNOME désactive l'extension : le démon s'arrête et la conversation repart de zéro au déverrouillage. Causette n'écoute donc jamais écran verrouillé.

## Réglages

Dans `~/.config/causette/config.toml`, tous facultatifs (valeurs par défaut ci-dessous) :

```toml
model = "sonnet"            # modèle de Claude : "haiku" répond plus vite, "opus" réfléchit plus
tools = ""                  # outils de Claude Code permis, "" pour aucun (ex. "WebSearch")
system_prompt_extra = ""    # consignes ajoutées au prompt système

voice = "~/.local/share/causette/voices/fr_FR-siwis-medium.onnx"
voice_speed = 1.0

stt_engine = "cohere"       # "vosk" en secours : plus léger, nettement moins juste
cohere_model = ""           # vide : ~/.local/share/causette/models puis le modèle de Minutes
stt_threads = 8
language = "fr"

mic_device = ""             # source PipeWire, "" pour celle par défaut
speaker_device = ""

silence_ms = 900            # silence qui clôt une phrase
wait_s = 8.0                # attente d'une phrase avant de se mettre en pause
auto_listen = true          # réécouter après chaque réponse
```

Le démon relit sa config à chaque démarrage. Le relancer ne demande pas de se reconnecter : il suffit de le tuer (`pkill -f causette-daemon`), l'extension le relance au prochain clic.

## Fonctionnement

L'extension (`extension/`) ne fait qu'afficher. Le travail se fait dans un démon Python (`backend/`), lancé à la première ouverture de la fenêtre et arrêté avec l'extension. Ils se parlent en lignes JSON sur stdin/stdout ; le protocole est décrit en tête de `backend/src/causette/daemon.py`.

| Étape | Outil | Temps mesuré (Core Ultra 7 155H, sans GPU) |
|---|---|---|
| Fin de phrase | VAD Silero (fourni par faster-whisper) | 0,9 s de silence |
| Texte en direct | Cohere Transcribe 2 Nano (CrispASR), toute la phrase retranscrite toutes les 0,4 s | 0,1 à 0,3 s par passage |
| Phrase finale | le même modèle, une dernière fois | 0,2 à 0,3 s |
| Réponse | `claude -p` en stream-json, gardé ouvert | ~1 s avant le premier mot (Sonnet) |
| Voix | Piper, phrase par phrase dès qu'elle arrive | 0,3 s par phrase |

Entre la fin de la question et le début de la voix, il s'écoule environ 2 s. Sur les mêmes phrases, Whisper small mettait 2,3 s par phrase avec plus d'erreurs, et Vosk small, instantané, écrivait « de plus de » pour « deux plus deux ».

Claude tourne sans outils, sans `CLAUDE.md` ni réglages utilisateur (`--setting-sources ""`), sans enregistrer la session, avec un prompt système écrit pour l'oral : réponses courtes, sans markdown. Le micro n'est ouvert que pendant l'écoute, donc l'indicateur de micro de GNOME ne s'allume qu'à ce moment, et la voix de Claude ne se retranscrit pas elle-même.

Journaux : `~/.local/state/causette/daemon.log` (démon) et `claude.log` (erreurs du CLI).

## README changelog

| Version | Date       | Changes                  |
|---------|------------|--------------------------|
| 1.0.1   | 2026-12-15 | Document Cohere Transcribe as speech engine |
| 1.0.0   | 2026-12-15 | Initialize the README    |
