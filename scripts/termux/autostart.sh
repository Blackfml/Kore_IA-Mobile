#!/data/data/com.termux/files/usr/bin/sh
set -eu
here="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
if [ "$#" -eq 0 ]; then
  set -- status
fi
exec "$here/kore-mobile" autostart "$@"
