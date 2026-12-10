"""Tests for jarvis-updater: the real program, run as a subprocess, with a fake docker and a fake cosign (tests/fakes).

Power cuts are simulated with JARVIS_UPDATER_CRASH_AT=<point>: the process ends at once with os._exit (no cleanup, no finally blocks),
then `jarvis-updater recover` runs as it would at boot, and the test checks the unit is on a known-good version with its data intact.

    python3 -m unittest discover -s updater/tests -v
Uses port 8141 for a fake /api/health.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPDATER = HERE.parent / "jarvis-updater"
FAKES = HERE / "fakes"
REPO = "ghcr.io/example/jarvis"
D = {n: "sha256:" + str(n) * 64 for n in (1, 2, 3, 4)}
HEALTH_PORT = 8141
STATE_FILE = {"path": None}


class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        st = json.loads(Path(STATE_FILE["path"]).read_text())
        c = st["containers"].get("jarvis")
        ok = bool(c and c["running"] and not st["registry"].get(c["image"].split("@")[1], {}).get("broken"))
        body = b'{"overall": "ok"}' if ok else b'{"error": "down"}'
        self.send_response(200 if ok else 503)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def setUpModule():
    global SERVER
    SERVER = ThreadingHTTPServer(("127.0.0.1", HEALTH_PORT), Health)
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()


def tearDownModule():
    SERVER.shutdown()
    SERVER.server_close()


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class Unit:
    """One fake wall unit in a temp folder."""

    def __init__(self):
        self.t = Path(tempfile.mkdtemp(prefix="jarvis-updater-test-"))
        self.root = self.t / "var-lib-jarvis"
        (self.root / "state" / "notes").mkdir(parents=True)
        (self.root / "state" / "notes" / "shopping.md").write_text("ORIGINAL NOTE\n")
        (self.root / "state" / "schema.json").write_text(json.dumps({"data_schema": 1}))
        (self.root / "data" / "tts-cache").mkdir(parents=True)
        (self.root / "data" / "tts-cache" / "big.mp3").write_text("cache")
        (self.root / "data" / "household.yaml").write_text("name: Example\n")
        (self.root / "profiles").mkdir()
        self.key = self.t / "cosign.pub"
        self.key.write_text("TEST PUBLIC KEY\n")
        self.rel = self.t / "release"
        self.rel.mkdir()
        self.signed = self.t / "signed.txt"
        self.signed.write_text("")
        self.state = self.t / "docker.json"
        self.state.write_text(json.dumps({"registry": {}, "images": [], "containers": {}}))
        STATE_FILE["path"] = str(self.state)
        self.env = dict(os.environ, FAKE_DOCKER_STATE=str(self.state), FAKE_COSIGN_SIGNED=str(self.signed), FAKE_DATA_ROOT=str(self.root),
                        JARVIS_UPDATER_CONF=str(self.t / "none.conf"))
        cfg = {"MANIFEST_URL": (self.rel / "manifest.json").as_uri(), "IMAGE_REPO": REPO, "COSIGN_PUB": str(self.key),
               "COSIGN": str(FAKES / "cosign"), "DOCKER": str(FAKES / "docker"), "STATE_DIR": str(self.root / "updater"),
               "DATA_ROOT": str(self.root), "RUN_DIR": str(self.t / "run"), "ENV_DIR": str(self.t / "env"), "HOST_DIR": str(self.t / "host"),
               "HEALTH_URL": "http://127.0.0.1:%d/api/health" % HEALTH_PORT, "HEALTH_SECONDS": "3", "HEALTH_INTERVAL": "0.05",
               "HEALTH_OK_IN_A_ROW": "2", "RUN_USER": "1000:1000"}
        for k, v in cfg.items():
            self.env["JARVIS_UPDATER_" + k] = v

    def docker(self):
        return json.loads(self.state.read_text())

    def edit_docker(self, fn):
        st = self.docker()
        fn(st)
        self.state.write_text(json.dumps(st))

    def release(self, version, n, data_schema=1, sign_manifest=True, sign_image=True, **flags):
        """Put image n in the registry and publish a manifest for it."""
        self.edit_docker(lambda st: st["registry"].__setitem__(D[n], flags))
        if sign_image:
            self.signed.write_text(self.signed.read_text() + D[n] + "\n")
        m = self.rel / "manifest.json"
        m.write_text(json.dumps({"version": version, "image": REPO, "digest": D[n], "data_schema": data_schema, "notes": "Release " + version}))
        (self.rel / "manifest.json.bundle").write_text((sha(m) + ":" + sha(self.key)) if sign_manifest else "not a signature")

    def run(self, *args, crash=None, extra=None):
        env = dict(self.env, **(extra or {}))
        if crash:
            env["JARVIS_UPDATER_CRASH_AT"] = crash
        return subprocess.run([sys.executable, str(UPDATER)] + list(args), env=env, capture_output=True, text=True, timeout=60)

    def journal(self):
        return json.loads((self.root / "updater" / "state.json").read_text())

    def public(self):
        return json.loads((self.root / "updater" / "public" / "status.json").read_text())

    def running(self):
        c = self.docker()["containers"].get("jarvis")
        return c["image"].split("@")[1] if c and c["running"] else None

    def note(self):
        return (self.root / "state" / "notes" / "shopping.md").read_text()

    def schema(self):
        return json.loads((self.root / "state" / "schema.json").read_text())["data_schema"]

    def install_v1(self, tc):
        self.release("1.0.0", 1)
        tc.assertEqual(self.run("check").returncode, 0)
        r = self.run("upgrade")
        tc.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        tc.assertEqual(self.running(), D[1])

    def close(self):
        shutil.rmtree(self.t, ignore_errors=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.u = Unit()

    def tearDown(self):
        self.u.close()


class FirstInstallAndUpgrade(Base):
    def test_first_install_runs_the_signed_digest_with_the_data_mounted(self):
        self.u.install_v1(self)
        c = self.u.docker()["containers"]["jarvis"]
        self.assertEqual(c["image"], REPO + "@" + D[1])
        args = " ".join(c["args"])
        self.assertIn("--restart unless-stopped", args)
        self.assertIn("%s/state:%s/state:rw" % (self.u.root, self.u.root), args)
        self.assertIn("/run/jarvis-updater/public:ro", args)
        self.assertIn("--user 1000:1000", args)
        self.assertNotIn("docker.sock", args, "the app never gets the Docker socket")
        j = self.u.journal()
        self.assertEqual((j["phase"], j["current"]["version"], j["previous"]), ("idle", "1.0.0", None))

    def test_board_name_is_mounted_read_only_when_the_host_has_one(self):
        model = self.u.t / "model"
        model.write_bytes(b"Raspberry Pi 5 Model B Rev 1.0\x00")
        self.u.env["JARVIS_UPDATER_DEVICE_MODEL"] = str(model)
        self.u.install_v1(self)
        args = " ".join(self.u.docker()["containers"]["jarvis"]["args"])
        self.assertIn("%s:/run/jarvis-host/device-model:ro" % os.path.realpath(model), args)

    def test_no_board_name_mount_when_the_host_has_none(self):
        self.u.env["JARVIS_UPDATER_DEVICE_MODEL"] = str(self.u.t / "missing")
        self.u.install_v1(self)
        self.assertNotIn("/run/jarvis-host/device-model", " ".join(self.u.docker()["containers"]["jarvis"]["args"]))

    def test_upgrade_then_status_shows_no_update(self):
        self.u.install_v1(self)
        self.u.release("1.1.0", 2)
        self.u.run("check")
        self.assertEqual(self.u.public()["available"]["version"], "1.1.0")
        self.assertEqual(self.u.run("upgrade").returncode, 0)
        self.assertEqual(self.u.running(), D[2])
        p = self.u.public()
        self.assertEqual((p["current"]["version"], p["previous"]["version"], p["available"]), ("1.1.0", "1.0.0", None))
        self.assertEqual(p["last_result"]["result"], "ok")
        self.assertTrue(p["can_rollback"])
        self.assertNotIn(str(self.u.root), json.dumps(p), "no paths in what the app can read")

    def test_pull_is_by_digest_only(self):
        self.u.install_v1(self)
        pulls = [c for c in self.u.docker()["calls"] if c[0] == "pull"]
        self.assertTrue(pulls and all("@sha256:" in c[-1] for c in pulls))

    def test_older_or_same_version_is_not_installed(self):
        self.u.install_v1(self)
        self.u.release("0.9.0", 2)
        self.u.run("check")
        self.assertIsNone(self.u.public()["available"])
        r = self.u.run("upgrade")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.u.running(), D[1])


class Refusals(Base):
    def test_bad_manifest_signature_is_refused(self):
        self.u.install_v1(self)
        self.u.release("1.1.0", 2, sign_manifest=False)
        r = self.u.run("check")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("signature", self.u.public()["check_error"])
        self.assertIsNone(self.u.public()["available"])
        self.assertEqual(self.u.running(), D[1])

    def test_manifest_changed_after_signing_is_refused(self):
        self.u.install_v1(self)
        self.u.release("1.1.0", 2)
        m = self.u.rel / "manifest.json"
        m.write_text(m.read_text().replace(D[2], D[3]))          # an attacker swaps the digest but cannot re-sign
        self.assertNotEqual(self.u.run("check").returncode, 0)
        self.assertEqual(self.u.running(), D[1])

    def test_manifest_edited_on_disk_after_check_is_refused_at_upgrade(self):
        self.u.install_v1(self)
        self.u.release("1.1.0", 2)
        self.u.run("check")
        p = self.u.root / "updater" / "manifests" / "available.json"
        p.write_text(p.read_text().replace(D[2], D[3]))
        self.assertNotEqual(self.u.run("upgrade").returncode, 0)
        self.assertEqual(self.u.running(), D[1])

    def test_unsigned_image_is_refused_and_nothing_changes(self):
        self.u.install_v1(self)
        self.u.release("1.1.0", 2, sign_image=False)
        self.u.run("check")
        r = self.u.run("upgrade")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.u.running(), D[1])
        self.assertEqual(self.u.public()["last_result"]["result"], "refused")
        self.assertEqual(self.u.journal()["phase"], "idle")

    def test_wrong_digest_download_is_refused(self):
        self.u.install_v1(self)
        self.u.release("1.1.0", 2, mismatch=True)
        self.u.run("check")
        self.assertNotEqual(self.u.run("upgrade").returncode, 0)
        self.assertEqual(self.u.running(), D[1])
        self.assertIn("fingerprint", self.u.public()["last_result"]["detail"])

    def test_failed_download_says_to_check_the_connection_or_the_registry_login(self):
        self.u.install_v1(self)
        self.u.release("1.1.0", 2)
        self.u.run("check")
        r = self.u.run("upgrade", extra={"FAKE_DOCKER_OFFLINE": "1"})
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.u.running(), D[1])
        detail = self.u.public()["last_result"]["detail"]
        self.assertIn("internet connection", detail)
        self.assertIn("registry login", detail)

    def test_manifest_for_another_image_is_refused(self):
        self.u.install_v1(self)
        self.u.release("1.1.0", 2)
        m = self.u.rel / "manifest.json"
        m.write_text(m.read_text().replace(REPO, "ghcr.io/evil/jarvis"))
        (self.u.rel / "manifest.json.bundle").write_text(sha(m) + ":" + sha(self.u.key))
        self.assertNotEqual(self.u.run("check").returncode, 0)
        self.assertIn("different image", self.u.public()["check_error"])

    def test_placeholder_key_refuses_everything(self):
        self.u.key.write_text("PLACEHOLDER: no key yet\n")
        self.u.release("1.0.0", 1)
        self.assertNotEqual(self.u.run("check").returncode, 0)
        self.assertIn("No release signing key", self.u.public()["check_error"])


class HealthRollback(Base):
    def test_failed_health_check_rolls_back_and_restores_migrated_data(self):
        self.u.install_v1(self)
        self.u.release("2.0.0", 2, data_schema=2, broken=True, migrates=True)
        self.u.run("check")
        r = self.u.run("upgrade")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.u.running(), D[1])
        self.assertEqual(self.u.note(), "ORIGINAL NOTE\n")
        self.assertEqual(self.u.schema(), 1)
        self.assertTrue((self.u.root / "data" / "tts-cache" / "big.mp3").exists(), "caches are carried across a restore")
        p = self.u.public()
        self.assertEqual((p["current"]["version"], p["last_result"]["result"]), ("1.0.0", "rolled_back"))
        self.assertFalse((self.u.t / "run" / "updating").exists(), "the watchdog is not left paused")

    def test_failed_first_install_leaves_nothing_running(self):
        self.u.release("1.0.0", 1, broken=True)
        self.u.run("check")
        self.assertNotEqual(self.u.run("upgrade").returncode, 0)
        self.assertIsNone(self.u.running())
        self.assertEqual(self.u.public()["last_result"]["result"], "failed")


class ManualRollback(Base):
    def test_roll_back_to_previous_and_restore_pre_upgrade_data_when_schema_changed(self):
        self.u.install_v1(self)
        self.u.release("2.0.0", 2, data_schema=2, migrates=True)
        self.u.run("check")
        self.assertEqual(self.u.run("upgrade").returncode, 0)
        self.assertEqual((self.u.running(), self.u.schema()), (D[2], 2))
        r = self.u.run("rollback")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.u.running(), self.u.schema(), self.u.note()), (D[1], 1, "ORIGINAL NOTE\n"))
        p = self.u.public()
        self.assertEqual((p["current"]["version"], p["previous"]["version"]), ("1.0.0", "2.0.0"))

    def test_roll_back_without_schema_change_keeps_new_data(self):
        self.u.install_v1(self)
        self.u.release("1.1.0", 2)
        self.u.run("check")
        self.u.run("upgrade")
        (self.u.root / "state" / "notes" / "shopping.md").write_text("EDITED AFTER UPGRADE\n")
        self.assertEqual(self.u.run("rollback").returncode, 0)
        self.assertEqual((self.u.running(), self.u.note()), (D[1], "EDITED AFTER UPGRADE\n"))

    def test_rollback_works_offline(self):
        self.u.install_v1(self)
        self.u.release("1.1.0", 2)
        self.u.run("check")
        self.u.run("upgrade")
        r = self.u.run("rollback", extra={"FAKE_DOCKER_OFFLINE": "1"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.u.running(), D[1])

    def test_current_and_previous_images_are_never_pruned(self):
        self.u.install_v1(self)
        for i, n in ((1, 2), (2, 3), (3, 4)):
            self.u.release("1.%d.0" % i, n)
            self.u.run("check")
            self.assertEqual(self.u.run("upgrade").returncode, 0)
        imgs = self.u.docker()["images"]
        self.assertEqual(sorted(imgs), sorted([REPO + "@" + D[3], REPO + "@" + D[4]]))

    def test_snapshots_keep_the_last_three(self):
        self.u.install_v1(self)
        for i, n in ((1, 2), (2, 3), (3, 4), (4, 2), (5, 3)):
            self.u.release("1.%d.0" % i, n)
            self.u.run("check")
            self.u.run("upgrade")
        snaps = [p for p in (self.u.root / "backups").iterdir() if p.is_dir()]
        self.assertLessEqual(len(snaps), 3)
        self.assertFalse(any(p.name.endswith(".partial") for p in snaps))


class Snapshots(Base):
    def test_snapshot_skips_caches_and_restore_puts_data_back(self):
        self.u.install_v1(self)
        snaps = sorted((self.u.root / "backups").iterdir())
        self.assertTrue(snaps)
        s = snaps[-1]
        self.assertTrue((s / "state" / "notes" / "shopping.md").is_file())
        self.assertFalse((s / "data" / "tts-cache").exists(), "caches are not copied")
        self.assertTrue((s / "data" / "household.yaml").is_file())


class Requests(Base):
    def test_only_fixed_actions_are_accepted(self):
        sys.path.insert(0, str(HERE))
        import importlib.machinery, importlib.util
        loader = importlib.machinery.SourceFileLoader("jarvis_updater", str(UPDATER))
        spec = importlib.util.spec_from_loader("jarvis_updater", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        env = {k: v for k, v in self.u.env.items()}
        cfg = mod.load_config(env=env)
        mod.prepare_dirs(cfg)
        up = mod.Updater(cfg)
        rq = Path(cfg["STATE_DIR"]) / "requests"
        (rq / "a.json").write_text(json.dumps({"action": "rollback"}))
        (rq / "b.json").write_text(json.dumps({"action": "run", "arg": "rm -rf /"}))
        (rq / "c.json").write_text(json.dumps({"action": "power", "arg": "format-disk"}))
        (rq / "d.json").write_text("x" * 5000)
        (rq / "e.json").write_text(json.dumps({"action": "power", "arg": "reboot"}))
        got = up.take_requests()
        self.assertEqual(got, [{"action": "rollback", "arg": None}, {"action": "power", "arg": "reboot"}])
        self.assertEqual(list(rq.iterdir()), [], "every request file is removed, good or bad")


# ---- power cuts --------------------------------------------------------------------------------------------------------------------
# Each point is where the process dies. Points up to "committed" must land back on 1.0.0 with the original data; "committed" on 2.0.0.
UPGRADE_POINTS = ["verified", "pulled", "image_verified", "snapshot_mid", "snapshotted", "switching", "started", "health_check"]


class PowerCuts(Base):
    def cut_and_recover(self, point, data_schema, migrates, broken=False):
        self.u.install_v1(self)
        self.u.release("2.0.0", 2, data_schema=data_schema, migrates=migrates, broken=broken)
        self.u.run("check")
        r = self.u.run("upgrade", crash=point)
        self.assertEqual(r.returncode, 137, "the process should have died at %s: %s" % (point, r.stdout + r.stderr))
        if point != "committed":
            self.assertNotEqual(self.u.journal()["phase"], "idle", "the journal shows the change in flight")
        r = self.u.run("recover")
        self.assertEqual(r.returncode, 0, r.stderr)
        j = self.u.journal()
        self.assertEqual(j["phase"], "idle")
        self.assertFalse((self.u.t / "run" / "updating").exists())
        return j

    def test_power_cut_at_every_upgrade_phase_lands_on_known_good(self):
        for migrates in (False, True):
            for point in UPGRADE_POINTS:
                with self.subTest(point=point, migrates=migrates):
                    self.u.close()
                    self.u = Unit()
                    j = self.cut_and_recover(point, 2 if migrates else 1, migrates)
                    self.assertEqual(j["current"]["version"], "1.0.0")
                    self.assertEqual(self.u.running(), D[1])
                    self.assertEqual(self.u.note(), "ORIGINAL NOTE\n")
                    self.assertEqual(self.u.schema(), 1)
                    # and the unit can still upgrade afterwards
                    self.u.edit_docker(lambda st: st["registry"][D[2]].pop("broken", None))
                    self.u.run("check")
                    self.assertEqual(self.u.run("upgrade").returncode, 0)
                    self.assertEqual(self.u.running(), D[2])

    def test_power_cut_after_commit_keeps_the_new_version(self):
        j = self.cut_and_recover("committed", 1, False)
        self.assertEqual(j["current"]["version"], "2.0.0")
        self.assertEqual(self.u.running(), D[2])

    def test_power_cut_during_rollback_and_mid_restore(self):
        for point in ("rolling_back", "restore_mid"):
            with self.subTest(point=point):
                self.u.close()
                self.u = Unit()
                j = self.cut_and_recover(point, 2, True, broken=True)
                self.assertEqual(j["current"]["version"], "1.0.0")
                self.assertEqual((self.u.running(), self.u.note(), self.u.schema()), (D[1], "ORIGINAL NOTE\n", 1))
                self.assertFalse(list(self.u.root.glob("*.restoring")) or list(self.u.root.glob("*.replaced")), "no half-restored folders left")

    def test_power_cut_during_manual_rollback(self):
        for point in ("snapshotted", "switching", "started", "health_check", "restore_mid"):
            with self.subTest(point=point):
                self.u.close()
                self.u = Unit()
                self.u.install_v1(self)
                self.u.release("2.0.0", 2, data_schema=2, migrates=True)
                self.u.run("check")
                self.assertEqual(self.u.run("upgrade").returncode, 0)
                r = self.u.run("rollback", crash=point)
                self.assertEqual(r.returncode, 137)
                self.assertEqual(self.u.run("recover").returncode, 0)
                j = self.u.journal()
                self.assertEqual(j["phase"], "idle")
                # an interrupted rollback goes back to what was current (2.0.0) with its data
                self.assertEqual((j["current"]["version"], self.u.running(), self.u.schema()), ("2.0.0", D[2], 2))

    def test_recover_restarts_a_missing_container(self):
        self.u.install_v1(self)
        self.u.edit_docker(lambda st: st["containers"].clear())
        self.assertEqual(self.u.run("recover").returncode, 0)
        self.assertEqual(self.u.running(), D[1])


class HostFiles(Base):
    def test_install_host_copies_from_the_current_image_and_links_current(self):
        self.u.install_v1(self)
        r = self.u.run("install-host")
        self.assertEqual(r.returncode, 0, r.stderr)
        cur = self.u.t / "host" / "current"
        self.assertTrue(cur.is_symlink() and (cur / "setup.sh").is_file())


if __name__ == "__main__":
    unittest.main()
