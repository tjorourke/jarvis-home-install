#!/usr/bin/env bash
# Jarvis wall unit installer, for Raspberry Pi OS (64-bit, Bookworm or newer) on a Raspberry Pi 5.
#
#   curl -fsSL https://raw.githubusercontent.com/tjorourke/jarvis-home-install/main/install.sh | sudo bash
#
# Or, to read it first (recommended):
#   curl -fsSLO https://raw.githubusercontent.com/tjorourke/jarvis-home-install/main/install.sh
#   less install.sh
#   sudo bash install.sh
#
# Safe to run again: every step checks first and skips what is already done. It never prints a token, key or password.
#
# What it does:
#   1. checks this is a 64-bit Raspberry Pi OS        7. installs the updater (jarvis-updater) and its service
#   2. installs Docker from Docker's own apt repo       8. installs the newest signed release of the app (verified)
#   3. installs cosign (checksum pinned)                9. copies the host pieces out of that release: kiosk, audio watcher,
#   4. creates the folders for data and settings           watchdog, power buttons (setup.sh --container)
#   5. writes the pinned public signing key            10. starts Home Assistant and the speech services
#   6. signs in to the private image registry          11. prints what to do next
#      (read-only token, asked for once, kept root-only)
#
# Options (environment): JARVIS_GHCR_TOKEN (read-only pull token; asked for if not set), JARVIS_GHCR_USER (default tjorourke),
# JARVIS_INSTALL_REF (git ref of this repo to fetch files from, default main), JARVIS_SKIP_HOST=1 (no kiosk or audio set-up),
# JARVIS_SKIP_STACK=1 (no Home Assistant or speech containers).
set -euo pipefail

main() {
  REF="${JARVIS_INSTALL_REF:-main}"
  RAW="https://raw.githubusercontent.com/tjorourke/jarvis-home-install/${REF}"
  COSIGN_VERSION="v3.0.6"
  GHCR_USER="${JARVIS_GHCR_USER:-tjorourke}"
  LIB=/usr/local/lib/jarvis
  ETC=/etc/jarvis
  ENV_DIR=$ETC/env
  ENV_FILE=$ENV_DIR/jarvis.env
  ROOT=/var/lib/jarvis
  OPT=/opt/jarvis
  SRC_DIR=""
  if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "$(dirname "${BASH_SOURCE[0]}")/updater/jarvis-updater" ]; then
    SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"       # run from a checkout: use its files
  fi

  say() { printf '\n== %s\n' "$*"; }
  ok() { printf '   ok: %s\n' "$*"; }
  die() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }
  fetch() {  # fetch <repo path> <dest>
    if [ -n "$SRC_DIR" ]; then cp "$SRC_DIR/$1" "$2"; else curl -fsSL --retry 3 "$RAW/$1" -o "$2"; fi
  }

  [ "$(id -u)" -eq 0 ] || die "run it with sudo (curl ... | sudo bash, or sudo bash install.sh)."

  say "1. This machine"
  # shellcheck disable=SC1091
  . /etc/os-release
  ARCH="$(dpkg --print-architecture)"
  echo "   ${PRETTY_NAME:-unknown}, $ARCH"
  case "${VERSION_CODENAME:-}" in bookworm|trixie) ;; *) die "this needs Raspberry Pi OS Bookworm or newer (64-bit). Found: ${VERSION_CODENAME:-unknown}." ;; esac
  if [ "$ARCH" != arm64 ] && [ "${JARVIS_ALLOW_ANY_ARCH:-0}" != 1 ]; then
    die "this needs the 64-bit Raspberry Pi OS (arm64). Found: $ARCH. Re-flash with the 64-bit image."
  fi
  WALL_USER="${SUDO_USER:-}"
  [ -n "$WALL_USER" ] && [ "$WALL_USER" != root ] || WALL_USER="$(getent passwd 1000 | cut -d: -f1)"
  [ -n "$WALL_USER" ] || die "could not find the desktop user (uid 1000). Run this with sudo from that user."
  WALL_UID="$(id -u "$WALL_USER")"; WALL_GID="$(id -g "$WALL_USER")"
  ok "wall user: $WALL_USER ($WALL_UID:$WALL_GID)"

  say "2. Docker (from Docker's own apt repository)"
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    ok "Docker $(docker version --format '{{.Server.Version}}' 2>/dev/null || echo installed) with compose"
  else
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq ca-certificates curl python3
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
    echo "deb [arch=$ARCH signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian ${VERSION_CODENAME} stable" >/etc/apt/sources.list.d/docker.list
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    ok "Docker installed"
  fi
  systemctl enable --now docker >/dev/null 2>&1 || true
  command -v python3 >/dev/null 2>&1 || DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3

  say "3. cosign ${COSIGN_VERSION} (checks release signatures)"
  if command -v cosign >/dev/null 2>&1 && grep -q "GitVersion:.*${COSIGN_VERSION}" <<<"$(cosign version 2>/dev/null)"; then
    ok "cosign ${COSIGN_VERSION} already installed"
  else
    # Checksums from the cosign release's cosign_checksums.txt, pinned here so a swapped download is refused.
    case "$ARCH" in
      arm64) want="bedac92e8c3729864e13d4a17048007cfafa79d5deca993a43a90ffe018ef2b8" ;;
      amd64) want="c956e5dfcac53d52bcf058360d579472f0c1d2d9b69f55209e256fe7783f4c74" ;;
      *) die "no pinned cosign checksum for $ARCH." ;;
    esac
    tmp="$(mktemp)"
    curl -fsSL --retry 3 "https://github.com/sigstore/cosign/releases/download/${COSIGN_VERSION}/cosign-linux-${ARCH}" -o "$tmp"
    echo "${want}  ${tmp}" | sha256sum -c --quiet - || { rm -f "$tmp"; die "the cosign download did not match its pinned checksum."; }
    install -m 0755 "$tmp" /usr/local/bin/cosign
    rm -f "$tmp"
    ok "cosign installed (checksum matched)"
  fi

  say "4. Folders for data and settings (kept outside every container)"
  getent group jarvis >/dev/null || groupadd --system jarvis
  grep -qw jarvis <<<"$(id -nG "$WALL_USER")" || usermod -aG jarvis "$WALL_USER"
  install -d -m 0755 -o root -g root "$ROOT" "$ETC" "$LIB" "$OPT" "$OPT/compose"
  install -d -m 0700 -o root -g root "$ROOT/backups"
  for d in state data profiles; do install -d -m 0700 -o "$WALL_UID" -g "$WALL_GID" "$ROOT/$d"; done
  for d in homeassistant music-assistant models models/whisper models/piper; do install -d -m 0755 "$ROOT/$d"; done
  install -d -m 0700 -o "$WALL_UID" -g "$WALL_GID" "$ENV_DIR"
  if [ ! -f "$ENV_FILE" ]; then
    printf '# Jarvis settings and secrets. Fill these in yourself; nothing here is ever printed or sent anywhere.\n# Settings > Connections on the wall also saves keys here.\n' >"$ENV_FILE"
    ok "created $ENV_FILE (empty; the next steps add the setting names)"
  fi
  # The app runs in a container, where the board name (/proc/device-tree/model) cannot be seen: on a Pi, say so in the settings, once.
  # Without it the app treats the unit as a test laptop and keeps to the free voice. JARVIS_DEVICE_MODEL_FILE is for tests only.
  if tr -d '\0' <"${JARVIS_DEVICE_MODEL_FILE:-/proc/device-tree/model}" 2>/dev/null | grep -qi "raspberry pi" && ! grep -q '^JARVIS_DEVICE=' "$ENV_FILE"; then
    echo "JARVIS_DEVICE=pi" >>"$ENV_FILE"
    ok "marked this unit as a Raspberry Pi in $ENV_FILE (JARVIS_DEVICE=pi)"
  fi
  chown "$WALL_UID:$WALL_GID" "$ENV_FILE"; chmod 0600 "$ENV_FILE"
  # Older host scripts look under /opt/jarvis: point them at the real places.
  for pair in ".env:$ENV_FILE" "data:$ROOT/data" "state:$ROOT/state" "profiles:$ROOT/profiles"; do
    link="$OPT/${pair%%:*}"; target="${pair#*:}"
    if [ -L "$link" ] || [ ! -e "$link" ]; then ln -sfn "$target" "$link"; fi
  done
  ok "data in $ROOT, settings and secrets in $ENV_FILE (owner $WALL_USER, mode 600)"

  say "5. The pinned release signing key"
  fetch cosign.pub "$ETC/cosign.pub.new"
  if [ -f "$ETC/cosign.pub" ] && ! grep -q PLACEHOLDER "$ETC/cosign.pub" && grep -q PLACEHOLDER "$ETC/cosign.pub.new"; then
    rm -f "$ETC/cosign.pub.new"                                     # never swap a real key for the placeholder
  else
    install -m 0644 -o root -g root "$ETC/cosign.pub.new" "$ETC/cosign.pub"; rm -f "$ETC/cosign.pub.new"
  fi
  KEY_READY=1
  if grep -q PLACEHOLDER "$ETC/cosign.pub"; then
    KEY_READY=0
    echo "   WARNING: no release signing key has been published yet (cosign.pub is a placeholder)."
    echo "   The host is prepared, but no app version can be installed until a real key and a signed release exist."
  else
    ok "key installed at $ETC/cosign.pub (sha256 $(sha256sum "$ETC/cosign.pub" | cut -c1-16)...)"
  fi

  say "6. Sign in to the private image registry (read-only)"
  if [ -f /root/.docker/config.json ] && grep -q '"ghcr.io"' /root/.docker/config.json; then
    ok "already signed in to ghcr.io"
  else
    tok="${JARVIS_GHCR_TOKEN:-}"
    if [ -z "$tok" ]; then
      [ -r /dev/tty ] || die "set JARVIS_GHCR_TOKEN (a read-only package token) and run again."
      printf '   Paste the read-only package token (input hidden): ' >/dev/tty
      IFS= read -rs tok </dev/tty; printf '\n' >/dev/tty
    fi
    [ -n "$tok" ] || die "no token given."
    if printf '%s' "$tok" | docker login ghcr.io -u "$GHCR_USER" --password-stdin >/dev/null 2>&1; then
      ok "signed in to ghcr.io (stored for root only in /root/.docker/config.json)"
    else
      tok=""; die "ghcr.io did not accept that token. Check it has read:packages and try again."
    fi
    tok=""; unset JARVIS_GHCR_TOKEN
    chmod 600 /root/.docker/config.json 2>/dev/null || true
  fi

  say "7. The updater"
  tmp="$(mktemp -d)"
  fetch updater/jarvis-updater "$tmp/jarvis-updater"
  fetch systemd/jarvis-updater.service "$tmp/jarvis-updater.service"
  fetch config/updater.conf.example "$tmp/updater.conf"
  fetch compose/compose.yml "$tmp/compose.yml"
  python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" "$tmp/jarvis-updater" || die "the updater download is damaged."
  install -m 0755 -o root -g root "$tmp/jarvis-updater" "$LIB/jarvis-updater"
  ln -sfn "$LIB/jarvis-updater" /usr/local/bin/jarvis-updater
  install -m 0644 -o root -g root "$tmp/jarvis-updater.service" /etc/systemd/system/jarvis-updater.service
  install -m 0644 -o root -g root "$tmp/compose.yml" "$OPT/compose/compose.yml"
  if [ ! -f "$ETC/updater.conf" ]; then
    sed "s|@RUN_USER@|${WALL_UID}:${WALL_GID}|" "$tmp/updater.conf" >"$ETC/updater.conf"; chmod 0644 "$ETC/updater.conf"
    ok "wrote $ETC/updater.conf"
  else
    ok "kept your $ETC/updater.conf"
  fi
  rm -rf "$tmp"
  python3 "$LIB/jarvis-updater" status >/dev/null           # creates its folders
  chgrp "$WALL_GID" "$ROOT/updater/requests" && chmod 0770 "$ROOT/updater/requests"
  install -d -m 0775 -o "$WALL_UID" -g "$WALL_GID" /run/jarvis
  systemctl daemon-reload
  ok "jarvis-updater installed ($LIB/jarvis-updater)"

  say "8. The Jarvis app (newest signed release)"
  INSTALLED=0
  if [ "$KEY_READY" = 1 ]; then
    if python3 "$LIB/jarvis-updater" check; then
      cur="$(python3 -c 'import json; s=json.load(open("/var/lib/jarvis/updater/public/status.json")); print((s.get("current") or {}).get("version") or "")')"
      if [ -n "$cur" ] && [ "$(python3 -c 'import json; s=json.load(open("/var/lib/jarvis/updater/public/status.json")); print(1 if s.get("available") else 0)')" = 0 ]; then
        ok "version $cur is installed and current"
        python3 "$LIB/jarvis-updater" recover >/dev/null
      else
        python3 "$LIB/jarvis-updater" upgrade || die "the app did not install (see the message above). Nothing else was changed; run this again later."
      fi
      INSTALLED=1
    else
      echo "   Could not check for a release yet (see above). Run this script again once a release exists."
    fi
  fi
  systemctl enable --now jarvis-updater.service >/dev/null 2>&1 || true
  ok "jarvis-updater service on (recovers at boot, checks for updates every few hours)"

  if [ "$INSTALLED" = 1 ] && [ "${JARVIS_SKIP_HOST:-0}" != 1 ]; then
    say "9. Host pieces from the release: kiosk, audio watcher, watchdog, power buttons"
    HOSTDIR="$(python3 "$LIB/jarvis-updater" install-host)"
    loginctl enable-linger "$WALL_USER" >/dev/null 2>&1 || true
    runuser -u "$WALL_USER" -- env HOME="$(getent passwd "$WALL_USER" | cut -d: -f6)" XDG_RUNTIME_DIR="/run/user/$WALL_UID" \
      DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$WALL_UID/bus" JARVIS_ENV="$ENV_FILE" JARVIS_HOME="$OPT" \
      bash "$HOSTDIR/setup.sh" --container || echo "   The host set-up reported a problem (above). Fix it and run this script again."
  fi

  if [ "${JARVIS_SKIP_STACK:-0}" != 1 ]; then
    say "10. Home Assistant and the speech services"
    docker compose --env-file "$ENV_FILE" -f "$OPT/compose/compose.yml" up -d || echo "   Some containers did not start. Run: sudo docker compose --env-file $ENV_FILE -f $OPT/compose/compose.yml up -d"
    if [ "$INSTALLED" = 1 ] && [ -f "$OPT/host/current/core/bin/ha-onboard.py" ]; then
      runuser -u "$WALL_USER" -- python3 "$OPT/host/current/core/bin/ha-onboard.py" --env "$ENV_FILE" \
        || echo "   Home Assistant sign-in not finished yet. Later: python3 $OPT/host/current/core/bin/ha-onboard.py --env $ENV_FILE"
    fi
  fi

  say "Done"
  cat <<NEXT
Next:
  1. Fill in the settings and secrets yourself:  sudo -u $WALL_USER nano $ENV_FILE
     (keys, the door PIN, the alert topic). Nothing in that file is ever printed.
  2. Reboot:  sudo reboot   The Jarvis screen opens full screen by itself.
  3. Check:   jarvis-updater status   and   curl -s http://127.0.0.1:8080/api/health
  Updates:    Settings > System > Updates on the wall, or  sudo jarvis-updater check && sudo jarvis-updater upgrade
  Roll back:  Settings > System > Updates > Roll back, or  sudo jarvis-updater rollback
NEXT
}

main "$@"
