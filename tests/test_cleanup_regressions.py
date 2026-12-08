from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import cotejo


class RoutingMaps(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / "routing config"

    def check(self, expected):
        env = dict(os.environ, POST_MEETING_CONFIG=str(self.config),
                   DEPT_MAP="a:b", DEPT_INBOX_MAP="a:c", CLEANUP_ARCHIVE_MAP="a:d",
                   SHARED_DEPT_MAILBOXES="proyectos:secretaria")
        result = subprocess.run([sys.executable, ROOT / "check-maps.py"],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        self.assertEqual("RESULT consistent" in result.stdout, expected == 0)

    def test_missing_config(self):
        self.check(2)

    def test_empty_config_with_inherited_maps(self):
        self.config.touch()
        self.check(1)

    def test_missing_required_map(self):
        self.config.write_text("DEPT_MAP=a:b\nDEPT_INBOX_MAP=a:c\n")
        self.check(1)

    def test_valid_config_with_space_in_path(self):
        self.config.write_text("DEPT_MAP=a:b\nDEPT_INBOX_MAP=a:c\nCLEANUP_ARCHIVE_MAP=a:d\n")
        self.check(0)

    def test_shared_mailbox_requires_explicit_declaration(self):
        maps = (
            'DEPT_MAP="proyectos:shared@example.org\nsecretaria:shared@example.org"\n'
            'DEPT_INBOX_MAP="proyectos:project_inbox\nsecretaria:secretary_inbox"\n'
            'CLEANUP_ARCHIVE_MAP="proyectos:project_archive\nsecretaria:secretary_archive"\n'
        )
        self.config.write_text(maps)
        self.check(1)
        self.config.write_text(maps + 'SHARED_DEPT_MAILBOXES="proyectos:secretaria"\n')
        self.check(0)

    def test_shared_mailbox_does_not_allow_shared_drive_destinations(self):
        maps = (
            'DEPT_MAP="proyectos:shared@example.org\nsecretaria:shared@example.org"\n'
            'DEPT_INBOX_MAP="proyectos:project_inbox|Proyectos\nsecretaria:secretary_inbox|Secretaría"\n'
            'CLEANUP_ARCHIVE_MAP="proyectos:project_archive\nsecretaria:secretary_archive"\n'
            'SHARED_DEPT_MAILBOXES="proyectos:secretaria"\n'
        )
        for source, target in (
            ("project_inbox", "secretary_inbox"),
            ("project_archive", "secretary_archive"),
            ("proyectos:project_archive\n", ""),
            ("proyectos:shared@example.org", "proyectos:other@example.org"),
        ):
            with self.subTest(source=source, target=target):
                self.config.write_text(maps.replace(source, target), encoding="utf-8")
                self.check(1)


class CanonicalDelivery(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.recording = root / "lab-meeting.mp4"
        self.deliveries = root / "entregas"
        self.preserved = self.deliveries / ("2026-10-09_" + self.recording.stem)
        self.canonical = self.deliveries / ("2026-10-11_" + self.recording.stem)
        for folder, department in ((self.preserved, "legacy"), (self.canonical, "projects")):
            folder.mkdir(parents=True)
            (folder / "meta.json").write_text(json.dumps({
                "room": self.recording.stem, "department": department,
            }))
        self.decisions = root / "decisions"
        self.decisions.mkdir()
        decision_patch = patch.object(cotejo, "DECISIONS", self.decisions)
        decision_patch.start()
        self.addCleanup(decision_patch.stop)

    def approve(self, name="decision.json", **changes):
        record = {
            "schema": 1,
            "tipo": "designacion-canonica-documental",
            "estado": "aprobada",
            "grabacion": self.recording.stem,
            "paquete_canonico": str(self.canonical),
            "paquete_conservado_en_su_sitio": str(self.preserved),
        }
        (self.decisions / name).write_text(json.dumps(dict(record, **changes)))

    def test_duplicates_need_an_approved_decision(self):
        self.approve(estado="borrador")
        with self.assertRaisesRegex(cotejo.Pending, "delivery-missing-or-ambiguous"):
            cotejo.delivery_metadata_path(self.recording, self.deliveries)

    def test_approved_decision_selects_canonical_and_still_requires_receipt(self):
        self.approve()
        old_metadata = (self.preserved / "meta.json").read_bytes()
        canonical_metadata = (self.canonical / "meta.json").read_bytes()
        with self.assertRaisesRegex(cotejo.Pending, "delivery-not-confirmed"):
            cotejo.cleanup_plan(self.recording, self.deliveries, {"projects": "final"}, None)
        self.assertEqual((self.preserved / "meta.json").read_bytes(), old_metadata)
        self.assertEqual((self.canonical / "meta.json").read_bytes(), canonical_metadata)

    def test_missing_canonical_does_not_fall_back_to_preserved(self):
        self.approve()
        (self.canonical / "meta.json").unlink()
        self.canonical.rmdir()
        with self.assertRaisesRegex(cotejo.Pending, "invalid-delivery-decision"):
            cotejo.delivery_metadata_path(self.recording, self.deliveries)

    def test_conflicting_decisions_do_not_select_an_artifact(self):
        self.approve()
        self.approve("other.json", paquete_canonico=str(self.preserved),
                     paquete_conservado_en_su_sitio=str(self.canonical))
        with self.assertRaisesRegex(cotejo.Pending, "invalid-delivery-decision"):
            cotejo.delivery_metadata_path(self.recording, self.deliveries)


class CleanupAudit(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enter_rec = patch.object(cotejo, "REC", self.root)
        self.enter_rec.start()
        self.addCleanup(self.enter_rec.stop)
        self.file = self.root / "sample.mp4"
        self.file.write_bytes(b"fixture")
        self.plan = [(self.file, cotejo.fingerprint(self.file))]
        self.log = self.root / "cleanup-events.jsonl"

    def events(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_unwritable_audit_restores_recording(self):
        self.log.mkdir()
        with self.assertRaises(OSError):
            cotejo.remove_verified(self.plan)
        self.assertEqual(self.file.read_bytes(), b"fixture")
        self.assertFalse(list(self.root.glob(".cleanup-*")))

    def test_intent_precedes_unlink_and_recovery_finishes_once(self):
        unlink = Path.unlink

        def interrupt(path, *args, **kwargs):
            if path.name == self.file.name:
                self.assertEqual([e["event"] for e in self.events()], ["intent"])
                self.assertEqual(path.read_bytes(), b"fixture")
                raise InterruptedError("simulated stop")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", interrupt), self.assertRaises(InterruptedError):
            cotejo.remove_verified(self.plan)
        cotejo.recover_cleanup(self.root)
        cotejo.recover_cleanup(self.root)
        intent, completion = self.events()
        self.assertEqual(completion["event"], "purged")
        self.assertEqual(intent["transaction"], completion["transaction"])
        self.assertEqual(intent["files"], [self.plan[0][1]])
        self.assertEqual(completion["files"], intent["files"])
        self.assertFalse(self.file.exists())
        self.assertFalse(list(self.root.glob(".cleanup-*")))


class ExplainConfiguration(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = self.root / "routing config"

    def explain(self, **overrides):
        env = dict(os.environ, POST_MEETING_CONFIG=str(self.config))
        env.pop("CLEANUP_ARCHIVE_MAP", None)
        env.update(overrides)
        stdout, stderr = StringIO(), StringIO()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(cotejo, "REC", self.root),
            patch.object(cotejo, "drive_reader") as drive,
            patch.object(cotejo, "cleanup_plan") as plan,
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            status = cotejo.main(["--explain"])
        return status, stdout.getvalue(), stderr.getvalue(), drive, plan

    def test_missing_config(self):
        status, stdout, stderr, drive, _ = self.explain()
        self.assertEqual(status, 2)
        self.assertIn("ERROR setup\tcleanup-config-unreadable", stdout)
        self.assertIn("HOLD cleanup: cleanup-config-unreadable", stderr)
        drive.assert_not_called()

    def test_readable_config_without_archive_map(self):
        self.config.write_text("OTHER_SETTING=1\n")
        status, stdout, _, drive, _ = self.explain()
        self.assertEqual(status, 2)
        self.assertIn("ERROR setup\texplicit-final-archive-required", stdout)
        drive.assert_not_called()

    @unittest.skipUnless(os.name == "posix" and os.geteuid() != 0,
                         "requires an unprivileged POSIX process")
    def test_config_without_read_permission(self):
        self.config.write_text("CLEANUP_ARCHIVE_MAP=team:folder\n")
        self.config.chmod(0)
        status, stdout, _, drive, _ = self.explain()
        self.assertEqual(status, 2)
        self.assertIn("ERROR setup\tcleanup-config-unreadable", stdout)
        drive.assert_not_called()

    def test_readable_config_supplies_routes_without_touching_recording(self):
        self.config.write_text("CLEANUP_ARCHIVE_MAP=team:folder\n")
        recording = self.root / "sample.mp4"
        recording.write_bytes(b"fixture")
        status, stdout, _, drive, plan = self.explain()
        self.assertEqual(status, 0)
        self.assertIn("VERIFIED sample.mp4", stdout)
        plan.assert_called_once_with(
            recording, self.root / "entregas", {"team": "folder"},
            drive.return_value, reverify=False, explain=True,
        )
        self.assertEqual(recording.read_bytes(), b"fixture")
        self.assertFalse(list(self.root.glob("cleanup-*.jsonl")))

    def test_environment_map_takes_precedence(self):
        status, _, _, drive, _ = self.explain(CLEANUP_ARCHIVE_MAP="team:folder")
        self.assertEqual(status, 0)
        drive.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
