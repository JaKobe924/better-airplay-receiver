#!/usr/bin/env bash
# Install the Better AirPlay Receiver plugin into a Music Assistant server.
#
#   scripts/install.sh                       copy into the providers folder of the
#                                            music_assistant package the "python3" on PATH finds
#   scripts/install.sh --python /app/venv/bin/python
#                                            ... of another Python environment
#   scripts/install.sh --link                symlink instead of copy (development)
#   scripts/install.sh --container mass      copy into a running Docker container named "mass"
#   scripts/install.sh --uninstall [...]     remove it again
#
# A provider copied into the server's providers folder loads like a built-in one. It is
# gone after an update of the server (or a new container): run the script again, or use
# the community catalog / dev mode described in the README.
set -euo pipefail

DOMAIN="better_airplay_receiver"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="${REPO_DIR}/${DOMAIN}"
PYTHON="python3"
MODE="copy"
CONTAINER=""
UNINSTALL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --python) PYTHON="$2"; shift 2 ;;
    --link) MODE="link"; shift ;;
    --container) CONTAINER="$2"; shift 2 ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

FIND_PROVIDERS='import os, music_assistant.providers as p; print(os.path.dirname(p.__file__))'

if [[ -n "$CONTAINER" ]]; then
  [[ "$MODE" == "link" ]] && { echo "--link does not work with --container" >&2; exit 2; }
  TARGET_PARENT="$(docker exec "$CONTAINER" python3 -c "$FIND_PROVIDERS")"
  TARGET="${TARGET_PARENT}/${DOMAIN}"
  if [[ $UNINSTALL -eq 1 ]]; then
    docker exec "$CONTAINER" rm -rf "$TARGET"
    echo "Removed ${TARGET} from container ${CONTAINER}. Restart the container."
    exit 0
  fi
  docker exec "$CONTAINER" rm -rf "$TARGET"
  docker cp "$SRC" "${CONTAINER}:${TARGET}"
  docker exec "$CONTAINER" find "$TARGET" -name "__pycache__" -prune -exec rm -rf {} +
  echo "Installed into ${CONTAINER}:${TARGET}"
  echo "shairport-sync in the container: $(docker exec "$CONTAINER" shairport-sync --version 2>/dev/null || echo 'NOT FOUND')"
  echo "Restart the container: docker restart ${CONTAINER}"
  exit 0
fi

TARGET_PARENT="$("$PYTHON" -c "$FIND_PROVIDERS")" || {
  echo "Music Assistant is not installed for ${PYTHON}; pass --python <path to its python>." >&2
  exit 1
}
TARGET="${TARGET_PARENT}/${DOMAIN}"

if [[ $UNINSTALL -eq 1 ]]; then
  rm -rf "$TARGET"
  echo "Removed ${TARGET}. Restart Music Assistant."
  exit 0
fi

rm -rf "$TARGET"
if [[ "$MODE" == "link" ]]; then
  ln -s "$SRC" "$TARGET"
else
  cp -R "$SRC" "$TARGET"
  find "$TARGET" -name "__pycache__" -prune -exec rm -rf {} +
fi
echo "Installed (${MODE}) into ${TARGET}"

if command -v "${MA_BETTER_AIRPLAY_SHAIRPORT_SYNC:-shairport-sync}" >/dev/null 2>&1; then
  echo "shairport-sync: $("${MA_BETTER_AIRPLAY_SHAIRPORT_SYNC:-shairport-sync}" --version)"
else
  echo "WARNING: shairport-sync not found, see better_airplay_receiver/bin/README.md" >&2
fi
echo "Restart Music Assistant, then add the plugin 'Better AirPlay Receiver for MA (AirPlay 2)'."
