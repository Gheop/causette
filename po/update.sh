#!/usr/bin/env bash
# Extracts the translatable strings into po/causette.pot and merges them into every po/*.po.
# Run it after changing a user-facing string, then translate the entries marked fuzzy or empty.
set -euo pipefail
cd "$(dirname "$0")/.."
pot=po/causette.pot
xgettext --from-code=UTF-8 --package-name=Causette --language=JavaScript --keyword=_ \
    -o "$pot" extension/*.js
xgettext --from-code=UTF-8 --join-existing --language=Python --keyword=_ \
    -o "$pot" backend/src/causette/*.py
xgettext --from-code=UTF-8 --join-existing -o "$pot" extension/schemas/*.gschema.xml
for po in po/*.po; do
    [[ -e $po ]] && msgmerge --quiet --update --backup=none "$po" "$pot"
done
