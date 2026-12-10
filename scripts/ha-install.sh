#!/usr/bin/env bash
# Install or update the Better AirPlay Receiver plugin in the Music Assistant add-on of
# Home Assistant. Run it in the terminal of the "Advanced SSH & Web Terminal" add-on
# (protection mode off, so the docker command is available):
#
#   curl -fsSL https://raw.githubusercontent.com/JaKobe924/better-airplay-receiver/main/scripts/ha-install.sh | bash
#
# It downloads the latest version, replaces the plugin in the Music Assistant container
# (removing any older copy first) and restarts the container with docker. The copy lives
# in the container only: an update or restart of the add-on through Home Assistant
# recreates the container without it, run this again afterwards.
set -euo pipefail

REPO="${REPO:-JaKobe924/better-airplay-receiver}"
BRANCH="${BRANCH:-main}"
DOMAIN="better_airplay_receiver"

MA="${MA_CONTAINER:-$(docker ps --format '{{.Names}}' | grep -m1 music_assistant || true)}"
if [[ -z "$MA" ]]; then
  echo "No running Music Assistant container found (docker ps | grep music_assistant)." >&2
  exit 1
fi
echo "Music Assistant container: $MA"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
curl -fsSL "https://codeload.github.com/${REPO}/tar.gz/refs/heads/${BRANCH}" | tar -xz -C "$WORK"
SRC="$(find "$WORK" -mindepth 2 -maxdepth 2 -type d -name "$DOMAIN" | head -1)"
[[ -n "$SRC" ]] || { echo "Download contains no ${DOMAIN} folder." >&2; exit 1; }
VERSION="$(sed -n 's/^PLUGIN_VERSION = "\(.*\)"/\1/p' "$SRC/shairport.py")"

PROVIDERS="$(docker exec "$MA" python3 -c 'import os, music_assistant.providers as p; print(os.path.dirname(p.__file__))')"
TARGET="${PROVIDERS}/${DOMAIN}"

# the plugin was called airplay1_receiver before 0.7.0: remove that copy and its
# downloaded AirPlay 2 bundle, so the two do not run side by side
OLD_DOMAIN="airplay1_receiver"
if docker exec "$MA" test -d "${PROVIDERS}/${OLD_DOMAIN}"; then
  echo "Removing the old plugin ${OLD_DOMAIN} (delete its instance under Settings -> Plugins)"
  docker exec "$MA" rm -rf "${PROVIDERS}/${OLD_DOMAIN}"
fi
docker exec "$MA" rm -rf "/data/${OLD_DOMAIN}"

# docker cp copies a folder INTO an existing one: remove the old copy first
docker exec "$MA" rm -rf "$TARGET"
docker cp "$SRC" "${MA}:${TARGET}"
docker exec "$MA" sh -c "find '$TARGET' -name __pycache__ -prune -exec rm -rf {} +"

INSTALLED="$(docker exec "$MA" sed -n 's/^PLUGIN_VERSION = "\(.*\)"/\1/p' "$TARGET/shairport.py")"
echo "Installed version ${INSTALLED} (downloaded ${VERSION}) to ${MA}:${TARGET}"
docker exec "$MA" shairport-sync --version || echo "WARNING: shairport-sync not found in the container" >&2

echo "Restarting ${MA} ..."
docker restart "$MA" >/dev/null
echo "Done. The Music Assistant log shows 'Better AirPlay Receiver ${INSTALLED} loaded' once the plugin loads."
