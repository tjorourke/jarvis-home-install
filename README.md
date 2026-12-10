# Jarvis Home: wall unit installer

Jarvis Home is a portrait touch-screen home assistant that hangs on the wall. It shows the time, weather, cameras, music, the front door, notes and your smart home, and you can talk to it: say "Hey Jarvis", ask a question, hear the answer.

This repo is the small public half. It installs the wall unit on a Raspberry Pi and keeps it up to date with signed releases. The app itself is built from a private repo and shipped as a signed container image.

<p align="center">
  <img src="docs/images/home.png" alt="The home screen: clock, glowing ring, quick tiles" width="300">
  &nbsp;&nbsp;
  <img src="docs/images/updates.png" alt="Settings, Updates: version, what's new, upgrade and roll back" width="300">
</p>

## Hardware

- A Raspberry Pi 5 (8 GB is best) with Raspberry Pi OS 64-bit (Bookworm).
- A portrait touch screen about 22 inches across, on a VESA wall mount, with the Pi on the back.
- A USB speakerphone (or a USB mic plus speaker) for voice.
- Wi-Fi is enough. A USB stick is optional, for nightly backups.

## Install

On the Pi, signed in as the user who will run the screen:

```bash
curl -fsSL https://raw.githubusercontent.com/tjorourke/jarvis-home-install/main/install.sh | sudo bash
```

The safer way is to download it, read it, then run it:

```bash
curl -fsSLO https://raw.githubusercontent.com/tjorourke/jarvis-home-install/main/install.sh
less install.sh
sudo bash install.sh
```

The installer:

1. Checks the Pi (64-bit Raspberry Pi OS or Debian Bookworm).
2. Installs Docker from Docker's own apt repo, and cosign at a pinned version with a pinned checksum.
3. Creates `/etc/jarvis` and `/var/lib/jarvis`, and pins the release public key (`cosign.pub`).
4. Asks once for a read-only registry token (hidden, never echoed or logged) so it can pull the image.
5. Installs the updater service, then does the first install through it, so even the first image is verified.
6. Sets up the kiosk screen, voice services and Home Assistant, then prints what to do next.

Running it again is safe. It changes nothing that is already right and keeps your edits.

## Updates, signing and rollback

A small host-side updater (`jarvis-updater`, Python standard library only) owns every update. The app never gets the Docker socket.

- Each release has a `manifest.json` (version, image digest, data schema, release notes) and a signature bundle, published on this repo's Releases page.
- The updater checks the manifest signature against the pinned `cosign.pub`, then pulls the image **by digest** and checks the image signature too. The image must be the one named in the config, and versions can't go backwards. Anything that fails is refused.
- Before switching, it snapshots your data. It starts the new version and waits for the health check. If that fails, it puts back the old version (and the snapshot, if the data format changed) by itself.
- Every step is written to a journal with atomic writes. If the power goes at any point, the next boot finishes or undoes the step, so the unit always comes back on a working version. The test suite cuts the power at every step.
- The last version stays on the Pi, so **Roll back** in Settings is quick. The 3 newest snapshots are kept.
- By default it checks every 6 hours and shows "Version x is available" in Settings, Updates. Set `AUTO_UPGRADE=1` in `/etc/jarvis/updater.conf` to install by itself.

From a terminal:

```bash
sudo jarvis-updater status     # what is running, what is available
sudo jarvis-updater check
sudo jarvis-updater upgrade
sudo jarvis-updater rollback
```

See [SECURITY.md](SECURITY.md) for the threat model and the post-quantum plan.

## Where things live

All state is outside the container, so an update or rollback never touches it.

| Path | What |
| --- | --- |
| `/etc/jarvis/env/jarvis.env` | Your keys and settings. Owned by the wall user, mode 600. You fill it in. |
| `/etc/jarvis/updater.conf` | Updater settings. No secrets. |
| `/etc/jarvis/cosign.pub` | The pinned release key. Root only. |
| `/var/lib/jarvis/data` | Notes, layout, people, app settings. |
| `/var/lib/jarvis/profiles` | Voice profiles. |
| `/var/lib/jarvis/state` | Small runtime state. |
| `/var/lib/jarvis/models` | Speech and wake-word models. |
| `/var/lib/jarvis/homeassistant` | Home Assistant config. |
| `/var/lib/jarvis/music-assistant` | Music Assistant config. |
| `/var/lib/jarvis/backups` | Snapshots taken before each update. |
| `/var/lib/jarvis/updater` | The updater journal and status. |

## What's in this repo

| Path | What |
| --- | --- |
| `install.sh` | The installer. |
| `updater/jarvis-updater` | The updater, plus its tests in `updater/tests`. |
| `systemd/jarvis-updater.service` | Runs the updater (boot recovery, then checks). |
| `compose/compose.yml` | Home Assistant, Music Assistant and the voice services (Whisper, Piper, openWakeWord). |
| `config/updater.conf.example` | The default updater settings. |
| `cosign.pub` | The release public key. |

Run the tests with `python3 -m unittest discover -s updater/tests -v` and `bash tests/install-dryrun.sh` (needs Docker).

## Licence

MIT. See [LICENSE](LICENSE).
