#!/usr/bin/env bash
# Runs install.sh twice inside a throwaway Debian Bookworm container with fake docker, systemctl and loginctl, to check the host
# preparation, folder owners and modes, and that a second run changes nothing. With the placeholder key it must prepare the host and
# stop short of installing any app version. Needs Docker on the machine running the test.   tests/install-dryrun.sh
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
docker run --rm -v "$HERE:/src:ro" debian:bookworm bash -c '
set -euo pipefail
apt-get update -qq >/dev/null && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq curl ca-certificates python3 >/dev/null
useradd -m -u 1000 pi
mkdir -p /fake
cat >/fake/docker <<"F"
#!/bin/sh
case "$1 $2" in "compose version") exit 0 ;; "version --format") echo 29.0.0 ;; esac
[ "$1" = login ] && { cat >/dev/null; mkdir -p /root/.docker; echo "{\"auths\":{\"ghcr.io\":{}}}" >/root/.docker/config.json; }
echo "docker $*" >>/tmp/docker-calls; exit 0
F
printf "#!/bin/sh\necho \"systemctl \$*\" >>/tmp/systemctl-calls\n" >/fake/systemctl
printf "#!/bin/sh\nexit 0\n" >/fake/loginctl
chmod +x /fake/*
printf "Raspberry Pi 5 Model B Rev 1.0\\0" >/fake/model
export PATH=/fake:$PATH SUDO_USER=pi JARVIS_GHCR_TOKEN=fake-test-token JARVIS_DEVICE_MODEL_FILE=/fake/model
cp -r /src /tmp/inst
bash /tmp/inst/install.sh >/tmp/run1.log 2>&1 || { cat /tmp/run1.log; exit 1; }
if grep -q PLACEHOLDER /src/cosign.pub; then
  grep -q "no release signing key has been published yet" /tmp/run1.log || { echo "placeholder key not reported"; exit 1; }
else
  ! grep -q "no release signing key has been published yet" /tmp/run1.log || { echo "real key reported as placeholder"; exit 1; }
fi
grep -q "fake-test-token" /tmp/run1.log /tmp/docker-calls && { echo "TOKEN PRINTED"; exit 1; }
stat -c "%U:%G %a %n" /var/lib/jarvis /var/lib/jarvis/state /var/lib/jarvis/data /etc/jarvis/env /etc/jarvis/env/jarvis.env /etc/jarvis/cosign.pub /var/lib/jarvis/updater/requests /var/lib/jarvis/updater/public /usr/local/lib/jarvis/jarvis-updater /root/.docker/config.json
[ "$(stat -c %a /etc/jarvis/env/jarvis.env)" = 600 ] && [ "$(stat -c %U /etc/jarvis/env/jarvis.env)" = pi ]
[ "$(stat -c %G /var/lib/jarvis/updater/requests)" = pi ] && [ "$(stat -c %a /var/lib/jarvis/updater/requests)" = 770 ]
[ "$(readlink /opt/jarvis/.env)" = /etc/jarvis/env/jarvis.env ]
/usr/local/bin/cosign version | grep -q v3.0.6
grep -q "^RUN_USER=1000:1000" /etc/jarvis/updater.conf
[ "$(grep -c "^JARVIS_DEVICE=pi$" /etc/jarvis/env/jarvis.env)" = 1 ] || { echo "JARVIS_DEVICE=pi not written once"; exit 1; }
grep -q "compose --env-file /etc/jarvis/env/jarvis.env -f /opt/jarvis/compose/compose.yml up -d" /tmp/docker-calls
grep -q "enable --now jarvis-updater.service" /tmp/systemctl-calls
python3 /usr/local/lib/jarvis/jarvis-updater status | python3 -c "import json,sys; s=json.load(sys.stdin); assert s[\"current\"] is None and not s[\"busy\"], s"
echo "first run ok"
echo "# my edit" >>/etc/jarvis/updater.conf
before="$(find /var/lib/jarvis /etc/jarvis /opt/jarvis -printf "%p %U %G %m\n" | sort | md5sum)"
bash /tmp/inst/install.sh >/tmp/run2.log 2>&1 || { cat /tmp/run2.log; exit 1; }
after="$(find /var/lib/jarvis /etc/jarvis /opt/jarvis -printf "%p %U %G %m\n" | sort | md5sum)"
grep -q "# my edit" /etc/jarvis/updater.conf
[ "$(grep -c "^JARVIS_DEVICE=" /etc/jarvis/env/jarvis.env)" = 1 ] || { echo "JARVIS_DEVICE written twice"; exit 1; }
grep -q "already signed in to ghcr.io" /tmp/run2.log
grep -q "cosign v3.0.6 already installed" /tmp/run2.log
[ "$before" = "$after" ] || { echo "second run changed files or modes"; exit 1; }
echo "second run ok: nothing changed, edits kept"
'
