# Causette

Parler à Claude à voix haute depuis la barre du haut de GNOME. Une tête de robot s'affiche à droite du panneau ; un clic ouvre une petite fenêtre avec le bouton micro, le spectre de la voix, la transcription en direct et la conversation. Claude répond par écrit dans la fenêtre et à voix haute.

Tout tourne en local sauf Claude lui-même : la transcription (Cohere Transcribe 2 Nano via CrispASR) et la voix (Piper) restent sur la machine. Claude passe par le CLI de Claude Code, donc par l'abonnement de l'utilisateur, sans clé API.

## Installation

Il faut GNOME Shell 51 (la seule version testée), [uv](https://docs.astral.sh/uv/), `parec` et `pacat` (PipeWire ou PulseAudio ; la coupure à la voix demande PipeWire) et le [CLI de Claude Code](https://claude.com/claude-code), connecté.

```sh
./install.sh
```

Le script prépare l'environnement Python du démon et télécharge la voix Piper `fr_FR-siwis-medium` (63 Mo), le modèle Cohere Transcribe 2 Nano (504 Mo, somme SHA-256 vérifiée, repris de l'app Minutes s'il y est déjà) et le modèle Vosk français de secours (66 Mo). Il lie `extension/` dans `~/.local/share/gnome-shell/extensions/causette@gheop.github` et active l'extension. Sous Wayland, il faut ensuite se déconnecter et se reconnecter.

## Utilisation

- **Bouton micro** : Causette écoute. La phrase part toute seule après 0,9 s de silence ; un clic pendant l'écoute l'envoie tout de suite.
- **Pendant que Claude réfléchit ou parle**, il suffit de parler par-dessus : Claude se tait et Causette écoute la suite. Il faut une vraie phrase : un « stop » ou un « non » seul peut ne pas suffire, et les premiers mots se perdent parfois.
- **Le bouton devient alors un carré** : un clic coupe aussi Claude et rend la parole.
- **Un raccourci clavier** fait la même chose que le bouton micro, sans ouvrir la fenêtre : il lance l'écoute, envoie la phrase ou coupe Claude. L'icône du panneau montre où on en est. Par défaut c'est la touche Copilot (Super+Maj+F23 pour GNOME) ; la roue dentée de la fenêtre ouvre les préférences, où on le change.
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
barge_in = true             # couper Claude en parlant par-dessus
barge_ms = 300              # voix qu'il faut pour couper Claude : monter s'il se coupe tout seul
```

Le démon relit sa config à chaque démarrage. Le relancer ne demande pas de se reconnecter : il suffit de le tuer (`pkill -f causette-daemon`), l'extension le relance au prochain clic.

## Fonctionnement

L'extension (`extension/`) ne fait qu'afficher. Le travail se fait dans un démon Python (`backend/`), lancé à la première ouverture de la fenêtre et arrêté avec l'extension. Ils se parlent en lignes JSON sur stdin/stdout ; le protocole est décrit en tête de `backend/src/causette/daemon.py`.

| Étape | Outil | Temps mesuré (Core Ultra 7 155H, sans GPU) |
|---|---|---|
| Fin de phrase | VAD Silero (fourni par faster-whisper) | 0,9 s de silence |
| Coupure à la voix | annulation d'écho WebRTC de PipeWire, puis le même VAD | 0,6 à 2,9 s selon les essais, avec ou sans écho (banc virtuel) |
| Texte en direct | Cohere Transcribe 2 Nano (CrispASR), toute la phrase retranscrite toutes les 0,4 s | 0,1 à 0,3 s par passage |
| Phrase finale | le même modèle, une dernière fois | 0,2 à 0,3 s |
| Réponse | `claude -p` en stream-json, gardé ouvert | ~1 s avant le premier mot (Sonnet) |
| Voix | Piper, phrase par phrase dès qu'elle arrive | 0,3 s par phrase |

Entre la fin de la question et le début de la voix, il s'écoule environ 2 s. Sur les mêmes phrases, Whisper small mettait 2,3 s par phrase avec plus d'erreurs, et Vosk small, instantané, écrivait « de plus de » pour « deux plus deux ».

Claude tourne sans outils, sans `CLAUDE.md` ni réglages utilisateur (`--setting-sources ""`), sans enregistrer la session, avec un prompt système écrit pour l'oral : réponses courtes, sans markdown. Pour entendre la voix pendant que Claude parle sans qu'il s'entende lui-même, le démon lance un PipeWire à lui (`pipewire -c ~/.local/state/causette/aec.conf`) qui charge le module d'annulation d'écho : Piper joue dans sa sortie `causette-aec-sink`, et le micro est lu depuis `causette-aec-source`, débarrassé de la voix de Claude. Ce module garde le micro physique actif tant qu'il tourne : Causette ne le lance qu'au début d'une conversation (en 15 à 40 ms) et l'arrête dès qu'elle se remet en attente. L'indicateur de micro de GNOME reste donc allumé pendant toute la conversation, réponses de Claude comprises, et s'éteint au repos. La première seconde et demie de voix de Claude ne peut pas couper Claude, le temps que l'annulation d'écho se cale. Il faut ensuite 300 ms de voix franche sur une fenêtre de 450 ms (Silero au-dessus de 0,7) : sur un banc où la voix de Claude revenait dans le micro sans perte, les restes d'écho n'ont jamais dépassé 200 ms, et aucun des 11 essais d'écho seul n'a coupé Claude.

Ces chiffres viennent d'un banc de périphériques virtuels, avec un écho numérique et des voix de synthèse, pas d'une vraie voix dans une vraie pièce. Tant que Claude parle, l'annulation d'écho atténue aussi la voix de l'utilisateur pendant ses premières secondes, même sans écho à retirer : la coupure arrive alors sur la deuxième phrase plutôt que sur la première, et une interjection courte ne coupe pas Claude. Le bouton reste le moyen sûr. Si les mots courts ne coupent pas, baisser `barge_ms` vers 150. Une fausse coupure envoie à Claude quelques mots de sa propre voix, mal transcrits : s'il se coupe tout seul, monter `barge_ms` ou passer `barge_in = false`. Si la sortie de l'annulation d'écho sature, le démon la relance une fois, puis revient au micro brut pour la session.

Si PipeWire ou son module manque, ou avec `barge_in = false`, le micro ne s'ouvre que pendant l'écoute et seul le bouton coupe Claude.

Journaux : `~/.local/state/causette/daemon.log` (démon) et `claude.log` (erreurs du CLI).

## README changelog

| Version | Date       | Changes                  |
|---------|------------|--------------------------|
| 1.0.3   | 2026-12-17 | Document the keyboard shortcut, its preferences and the robot icon |
| 1.0.2   | 2026-12-16 | Document interrupting Claude by voice and its echo cancellation |
| 1.0.1   | 2026-12-15 | Document Cohere Transcribe as speech engine |
| 1.0.0   | 2026-12-15 | Initialize the README    |
