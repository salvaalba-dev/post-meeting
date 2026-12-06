#!/usr/bin/env python3
"""Dry run of the deletion gate's arrival re-check. Touches no live data.

Builds throwaway recordings in a private temp tree, a synthetic schema-2
receipt and a fake Gmail reader, then asks cleanup_plan() for a verdict in
each scenario. Nothing is deleted: the plan is never handed to
remove_verified(), and the API functions are stubbed.
"""

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

SRC = os.environ.get(
    "COTEJO_SRC",
    str(Path(__file__).resolve().parent.parent / "cotejo.py"),
)
spec = importlib.util.spec_from_file_location("cotejo", SRC)
cotejo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cotejo)

STEM = "2026-12-05-10-00_reunion_gate_prueba_2026-12-05-10-00-11"
MESSAGE_ID = "<postmeeting.0123456789abcdef@example.org>"
MAILBOX = "proyectos@example.org"
FILES = [
    (STEM + ".acta.pdf", b"%PDF-1.4 acta\n" * 40),
    (STEM + ".resumen.md", b"# resumen\n" * 30),
    (STEM + ".resumen.pdf", b"%PDF-1.4 resumen\n" * 25),
    (STEM + ".transcripcion.pdf", b"%PDF-1.4 transcripcion\n" * 60),
    (STEM + ".txt", b"transcripcion completa\n" * 50),
]


class FakeGmail:
    """A request() that answers from a message table, or fails on demand."""

    def __init__(self, present=True, attachments=None, fail=None, found=1):
        self.present = present
        self.attachments = attachments
        self.fail = fail
        self.found = found
        self.queries = 0

    def __call__(self, path, params):
        self.queries += 1
        if self.fail:
            raise self.fail
        if path == "messages":
            if not self.present:
                return {"messages": []}
            return {"messages": [{"id": "abc123def4"} for _ in range(self.found)]}
        payload = {
            "headers": [{"name": "Message-ID", "value": MESSAGE_ID}],
            "parts": [
                {"filename": name, "body": {"size": size}}
                for name, size in self.attachments
            ],
        }
        return {
            "id": "abc123def4",
            "threadId": "t1",
            "labelIds": ["INBOX", "UNREAD"],
            "internalDate": "1764842400000",
            "payload": payload,
        }


def build(root):
    rec_dir = root / "recordings"
    work = root / "archive-work" / STEM
    delivery = rec_dir / "entregas" / ("2026-12-05_" + STEM)
    rec_dir.mkdir(parents=True)
    work.mkdir(parents=True)
    delivery.mkdir(parents=True)
    recording = rec_dir / (STEM + ".mp4")
    recording.write_bytes(b"\x00" * 4096)
    for name, content in FILES:
        (work / name).write_bytes(content)
        # The delivery folder keeps its own copy of every derived artifact.
        (delivery / name).write_bytes(content)
    cotejo.ARCHIVE_WORK = root / "archive-work"
    # The receipt binds the artifacts in the order the tool enumerates them.
    files = [cotejo.fingerprint(path) for path in cotejo.artifacts(recording, work)]
    meta = {
        "room": STEM,
        "department": "almaponia",
        "aviso": MAILBOX,
        "delivery": {
            "schema": 2,
            "channel": "sendmail",
            "status": "accepted-by-sendmail",
            "recording": recording.name,
            "message_id": MESSAGE_ID,
            "message_sha256": "a" * 64,
            "files": files,
        },
    }
    meta_path = delivery / "meta.json"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    routes = {"almaponia": "GO_FOLDER_ID"}
    cotejo.archive_index = lambda folder, request: {
        "obj%d" % index: (entry["size"], entry["md5"])
        for index, entry in enumerate(files)
        if not entry["name"].endswith(".coherencia.md")
    }
    return recording, rec_dir / "entregas", routes, meta_path


def exact_files():
    return [(name, len(content)) for name, content in FILES]


def run(label, gmail, stored_age=None, expect=None):
    with tempfile.TemporaryDirectory(prefix="gate-test-") as tmp:
        recording, deliveries, routes, meta_path = build(Path(tmp))
        if stored_age is not None:
            meta = json.loads(meta_path.read_text())
            meta["arrival"] = {
                "message_id": MESSAGE_ID,
                "mailbox": MAILBOX,
                "attachments": [
                    {"name": name, "size": size}
                    for name, size in (gmail.attachments or exact_files())
                ],
                "checked_at": stored_age,
            }
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
        cotejo.gmail_reader = lambda mailbox: gmail
        try:
            plan = cotejo.cleanup_plan(
                recording, deliveries, routes, lambda p, q: {}, reverify=True
            )
            verdict = "VERIFIED (%d files, never removed here)" % len(plan)
        except cotejo.Pending as exc:
            verdict = "HOLD " + str(exc)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            verdict = "ERROR " + type(exc).__name__
        ok = "PASS" if (expect is None or verdict.startswith(expect)) else "FAIL"
        print("%-4s %-46s %s" % (ok, label, verdict))
        return ok == "PASS"


def main():
    exact = [(name, len(content)) for name, content in FILES]
    altered = [(name, len(content)) for name, content in FILES]
    # Same name, same size, different bytes: the boundary of the test.
    altered[2] = (altered[2][0], altered[2][1])
    missing = exact[:4]
    extra = exact + [("anexo_inesperado.pdf", 1234)]
    results = [
        run("paquete de 5 adjuntos, buzón intacto", FakeGmail(attachments=exact), expect="VERIFIED"),
        run("adjunto alterado con mismo nombre y tamaño", FakeGmail(attachments=altered), expect="VERIFIED"),
        run("falta un adjunto", FakeGmail(attachments=missing), expect="HOLD arrival-attachment-mismatch"),
        run("adjunto de más", FakeGmail(attachments=extra), expect="HOLD arrival-attachment-mismatch"),
        run("mensaje borrado del buzón tras la foto", FakeGmail(present=False), stored_age="2026-11-01T09:00:00Z", expect="HOLD arrival-not-found"),
        run("foto reciente y buzón intacto", FakeGmail(attachments=exact), stored_age="2026-12-06T16:00:00Z", expect="VERIFIED"),
        run("Gmail no responde (HTTP 503)", FakeGmail(fail=OSError("503")), expect="ERROR OSError"),
        run("respuesta ambigua (dos mensajes)", FakeGmail(attachments=exact, found=2), expect="HOLD arrival-ambiguous"),
    ]
    print("\n%d/%d escenarios como se esperaba" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
