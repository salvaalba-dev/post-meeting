#!/usr/bin/env python3
"""Dry run of the deletion gate's live arrival re-check. Reads no production data.

Builds throwaway recordings in a private temp tree, a synthetic schema-2
receipt and a fake Gmail reader, then asks cleanup_plan() for a verdict in
each scenario. Gmail and Drive are stubbed; nothing is deleted, because the
returned plan is never handed to remove_verified(). The scenarios cover the
whole arrival witness: message identity, attachment set, and the bytes of
each attachment compared against the md5 the receipt already carries.
"""

import base64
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
# Gmail gives every message its own internal id, even when two copies
# share a Message-ID header. The stub must not reuse one id: that is
# what the ambiguity search actually looks at.
MESSAGE_IDS = ("18c4f1a2b3d40001", "18c4f1a2b3d40002")
MAILBOX = "almaponia@example.org"
FILES = [
    (STEM + ".acta.pdf", b"%PDF-1.4 acta\n" * 40),
    (STEM + ".resumen.md", b"# resumen\n" * 30),
    (STEM + ".resumen.pdf", b"%PDF-1.4 resumen\n" * 25),
    (STEM + ".transcripcion.pdf", b"%PDF-1.4 transcripcion\n" * 60),
    (STEM + ".txt", b"transcripcion completa\n" * 50),
]


def same_size_alter(content):
    """Different bytes, identical length: invisible to a metadata check."""
    altered = bytearray(content)
    altered[0] ^= 0xFF
    altered[-1] ^= 0xFF
    return bytes(altered)


class FakeGmail:
    """A request() that answers from a message table, or fails on demand."""

    def __init__(
        self,
        present=True,
        attachments=None,
        contents=None,
        fail=None,
        fail_attachments=None,
        found=1,
        with_ids=True,
    ):
        self.present = present
        self.attachments = attachments
        self.contents = contents
        self.fail = fail
        self.fail_attachments = fail_attachments
        self.found = found
        self.with_ids = with_ids
        self.downloaded = 0

    def __call__(self, path, params):
        if self.fail:
            raise self.fail
        if path == "messages":
            if not self.present:
                return {"messages": []}
            return {"messages": [{"id": mid} for mid in MESSAGE_IDS[: self.found]]}
        if "/attachments/" in path:
            if self.fail_attachments:
                raise self.fail_attachments
            key = path.rsplit("/", 1)[-1]
            content = self.contents[key]
            self.downloaded += len(content)
            return {
                "data": base64.urlsafe_b64encode(content).decode().rstrip("="),
                "size": len(content),
            }
        parts = []
        for index, (name, size) in enumerate(self.attachments):
            body = {"size": size}
            if self.with_ids:
                body["attachmentId"] = "att%d" % index
            parts.append({"filename": name, "body": body})
        identity = path.split("/", 1)[1] if path.startswith("messages/") else MESSAGE_IDS[0]
        return {
            "id": identity,
            "threadId": "t1",
            "labelIds": ["INBOX", "UNREAD"],
            "internalDate": "1764842400000",
            "payload": {
                "headers": [{"name": "Message-ID", "value": MESSAGE_ID}],
                "parts": parts,
            },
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


def exact_contents():
    return {("att%d" % index): content for index, (_, content) in enumerate(FILES)}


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
            verdict = "ERROR " + type(exc).__name__
        ok = "PASS" if (expect is None or verdict.startswith(expect)) else "FAIL"
        print("%-4s %-42s %s" % (ok, label, verdict))
        return ok == "PASS"


def main():
    exact = exact_files()
    good = exact_contents()
    # Same name, same size, different bytes: the case a metadata check misses.
    altered_contents = exact_contents()
    altered_contents["att2"] = same_size_alter(FILES[2][1])
    missing = exact[:4]
    extra = exact + [("anexo_inesperado.pdf", 1234)]
    extra_contents = exact_contents()
    extra_contents["att5"] = b"x" * 1234
    results = [
        run(
            "paquete de 5 adjuntos, buzón intacto",
            FakeGmail(attachments=exact, contents=good),
            expect="VERIFIED",
        ),
        run(
            "adjunto alterado, mismo nombre y tamaño",
            FakeGmail(attachments=exact, contents=altered_contents),
            expect="HOLD arrival-attachment-content-mismatch",
        ),
        run(
            "falta un adjunto",
            FakeGmail(attachments=missing, contents=good),
            expect="HOLD arrival-attachment-mismatch",
        ),
        run(
            "adjunto de más",
            FakeGmail(attachments=extra, contents=extra_contents),
            expect="HOLD arrival-attachment-mismatch",
        ),
        run(
            "adjunto sin identificador descargable",
            FakeGmail(attachments=exact, contents=good, with_ids=False),
            expect="HOLD arrival-attachment-unverifiable",
        ),
        run(
            "mensaje borrado del buzón tras la foto",
            FakeGmail(present=False, contents=good),
            stored_age="2026-11-01T09:00:00Z",
            expect="HOLD arrival-not-found",
        ),
        run(
            "foto reciente y buzón intacto",
            FakeGmail(attachments=exact, contents=good),
            stored_age="2026-12-06T16:00:00Z",
            expect="VERIFIED",
        ),
        run(
            "Gmail no responde (HTTP 503)",
            FakeGmail(fail=OSError("503")),
            expect="ERROR OSError",
        ),
        run(
            "descarga de adjunto falla (HTTP 503)",
            FakeGmail(
                attachments=exact, contents=good, fail_attachments=OSError("503")
            ),
            expect="ERROR OSError",
        ),
        run(
            "respuesta ambigua (dos mensajes)",
            FakeGmail(attachments=exact, contents=good, found=2),
            expect="HOLD arrival-ambiguous",
        ),
    ]
    print("\n%d/%d escenarios como se esperaba" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
