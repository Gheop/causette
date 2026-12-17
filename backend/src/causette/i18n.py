"""Translation of the messages the daemon shows in the extension's window.

The daemon shares the extension's gettext catalog: install.sh compiles po/*.po
into extension/locale, next to the extension that reads it too.
"""

import gettext
from pathlib import Path

LOCALE_DIR = Path(__file__).resolve().parents[3] / "extension" / "locale"

_ = gettext.translation("causette", localedir=LOCALE_DIR, fallback=True).gettext
