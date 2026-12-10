# Security

## What the update chain protects against

| Threat | What stops it |
| --- | --- |
| Someone swaps the image in the registry or on the network | The updater pulls by sha256 digest only, then checks the image signature against the pinned key. |
| Someone edits the manifest (for example to point at another image) | The manifest has its own signature, checked before anything is read. The image must match `IMAGE_REPO` in the config. |
| Someone replays an old, signed release with a known bug | Versions can only go forward, except for the rollback the owner asks for. |
| The power goes in the middle of an update | Every step is journaled with atomic writes. Boot recovery finishes or undoes it. |
| A bad release that won't start | Health check, then automatic rollback to the last version and its data snapshot. |
| The app (or a bug in it) tries to take over the host | The app has no Docker socket and no root. It can only drop a small request file (check, upgrade, rollback, power) that the updater checks against a fixed list. |
| Install script tampering | Served over HTTPS from this repo. Read it before you run it. cosign is pinned by version and sha256. |

## Keys

- One cosign key pair signs releases. The private key is held by the owner only, password protected, and sits in the release workflow's secrets. It is never in either repo.
- `cosign.pub` in this repo is what the installer pins to `/etc/jarvis/cosign.pub`. The updater refuses to install anything while it is the placeholder.
- The release workflow checks that its signing key matches the `cosign.pub` committed here before it signs.
- Signing is offline (no transparency log), so a release can be checked on a Pi with no internet access to Sigstore.

Changing the key: publish the new `cosign.pub` here, run the installer again on each unit (it updates the pinned key), then release with the new key.

## Secrets on the Pi

- Keys and settings live in `/etc/jarvis/env/jarvis.env`, owned by the wall user, mode 600. They are never in an image, a release or a log.
- The registry token is read-only (`read:packages`), stored only in root's Docker config.
- The image build fails if any `.env`, key or private data file would be copied in.

## Post-quantum

Today's signatures are ECDSA P-256 (cosign's default), which a large quantum computer could in future forge. Two things keep this low risk now:

- Signatures only matter at the moment of install. A signature forged years from now can't change an image that is already running, and recorded traffic gives nothing to decrypt, because nothing secret is sent.
- Transport is TLS 1.3 from GitHub and the registry, which already offers hybrid post-quantum key exchange (X25519 with ML-KEM) where both ends support it.

The updater checks signatures in one place (`CosignVerifier`, picked by the `SIGNER` setting). When Sigstore supports ML-DSA (FIPS 204) signatures, we add a verifier for it and sign each release with both keys during the change-over. There is no separate key exchange to add: the Pi only ever verifies public signatures, it shares no secret with the release side.

## Reporting a problem

Please open a private security advisory on this repo rather than a public issue.
