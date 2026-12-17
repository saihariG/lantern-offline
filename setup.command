#!/bin/bash
# Run from Terminal in a source checkout. No administrator privileges needed.
set -euo pipefail
cd -P -- "$(dirname -- "$0")"
if [ ! -e Lantern ]; then
  /bin/bash build.sh "$@"
elif [ "$#" -gt 0 ]; then
  printf 'Existing installation left unchanged. Use a fresh clone to build another configuration.\n' >&2
  exit 1
fi
[ -d Lantern/Lantern.app ] && [ -f Lantern/Engine/lantern.py ] || { printf 'The local kit is incomplete. Build in a fresh clone.\n' >&2; exit 1; }
/usr/bin/codesign --verify --strict Lantern/Lantern.app
/usr/bin/open "$PWD/Lantern/Lantern.app"
