#!/usr/bin/env python3
"""Verify each local artifact in its explicit final archive before cleanup."""

import argparse
import base64
import email.policy
import email.utils
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.parser import BytesParser
from pathlib import Path

REC = Path("/var/recordings")
DECISIONS = Path("/var/lib/post-meeting/decisions")
# Derived artifacts live beside drive.json, named with the full recording stem.
ARCHIVE_WORK = Path(
    os.environ.get("ARCHIVE_WORK_DIR", "/var/lib/post-meeting/archive-work")
)
SA_PATH = "/opt/whisper-transcribe/google-service-account.json"
SUBJECT = "secretaria@example.org"
# Acceptance channels a receipt may name. The receipt records who took the
# message off this host; it has never been proof of arrival, and saying so
# explicitly is the difference between an audit trail and a guess.
RECEIPT_CHANNELS = ("sendmail", "gmail-api")
# A stored arrival observation is a photograph, not a fact. Past this age it
# stops being evidence and the destination mailbox has to be asked again.
ARRIVAL_MAX_AGE_HOURS = 24
MESSAGE_ID_PREFIX = "postmeeting"
SUFFIXES = (
    ".txt",
    ".resumen.md",
    ".acta.pdf",
    ".resumen.pdf",
    ".transcripcion.pdf",
    ".coherencia.md",
)


class Pending(ValueError):
    """Evidence is incomplete; retain every local artifact in the group."""


class Retained(Exception):
    """This recording is kept on purpose: nothing is missing, nothing goes.

    A closure is a decision, not evidence. It is reported apart from HOLD so
    an operator can tell "nothing to do here" from "something is broken", and
    it never authorises a deletion: the artifacts stay where they are.
    """


def closure_of(metadata):
    """Return the recorded closure reason, or "" when the case is still open.

    The record has to name who decided, when, and why: an anonymous closure is
    indistinguishable from a lost receipt, which is exactly the state this is
    meant to replace.
    """
    closure = metadata.get("closure")
    if closure is None:
        return ""
    if not isinstance(closure, dict) or closure.get("status") != "closed-by-decision":
        raise Pending("invalid-closure")
    for field in ("decided_by", "decided_at", "reason"):
        value = closure.get(field)
        if not isinstance(value, str) or not value.strip():
            raise Pending("invalid-closure")
    return closure["reason"]


def room_name(recording):
    return re.sub(r"_\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}$", "", recording.stem)


def regular(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise Pending("non-regular-local-file")
    return info


def fingerprint(path):
    before = regular(path)

    def identity(info):
        return (
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    digest = hashlib.md5()  # Drive's binary-file integrity field, not authentication.
    with path.open("rb") as source:
        opened = os.fstat(source.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_size) != (
            before.st_dev,
            before.st_ino,
            before.st_size,
        ):
            raise Pending("local-file-changed")
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    after = regular(path)
    if identity(before) != identity(after):
        raise Pending("local-file-changed")
    return {"name": path.name, "size": after.st_size, "md5": digest.hexdigest()}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Pending("duplicate-metadata-field")
        result[key] = value
    return result


def read_metadata(path):
    regular(path)
    with path.open("rb") as source:
        data = source.read((1 << 20) + 1)
    if len(data) > 1 << 20:
        raise Pending("metadata-too-large")
    result = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)
    if not isinstance(result, dict):
        raise Pending("invalid-metadata")
    return result


def artifact_directory(recording):
    """Return the canonical work directory for this recording, if it exists."""
    directory = ARCHIVE_WORK / recording.stem
    if directory.is_symlink():
        raise Pending("symlink-artifact-directory")
    if directory.is_dir():
        return directory
    return None


def artifacts(recording, artifact_dir=None):
    root = artifact_dir if artifact_dir is not None else recording.parent
    stem = recording.stem if artifact_dir is not None else room_name(recording)
    candidates = [recording]
    for suffix in SUFFIXES:
        path = root / (stem + suffix)
        if path.exists() or path.is_symlink():
            regular(path)
            candidates.append(path)
    names = {p.name for p in candidates}
    required = {stem + suffix for suffix in (".txt", ".resumen.md")}
    if not required <= names:
        raise Pending("processing-incomplete")
    return candidates


def validate_binding(metadata, recording):
    if metadata.get("room") != recording.stem:
        raise Pending("meeting-mismatch")
    department = metadata.get("department")
    if not isinstance(department, str) or not re.fullmatch(
        r"[a-z][a-z0-9_-]{0,63}", department
    ):
        raise Pending("invalid-department")
    return department


def receipt_channel(receipt):
    """Name the channel that accepted the message, or None when unreadable.

    Schema 2 receipts written before the channel existed carry the literal
    status "sendmail-accepted"; those can only mean sendmail, so they stay
    valid without a rewrite. Any other receipt has to state its channel twice
    (field and status) so a Gmail API hand-off can never be read as an MTA
    acceptance.
    """
    channel = receipt.get("channel")
    status = receipt.get("status")
    if channel is None and status == "sendmail-accepted":
        return "sendmail"
    if channel in RECEIPT_CHANNELS and status == "accepted-by-" + channel:
        return channel
    return None


def receipt_provenance(receipt):
    """Return the journal a receipt was rebuilt from, or "" when original.

    A reconstructed receipt is still evidence, but it must say so and name its
    source: nothing here may pass a late reconstruction off as the original
    record of a send. It also cannot carry the original message hash, because
    the exact MIME bytes are gone.
    """
    reconstructed = receipt.get("reconstructed")
    if reconstructed is None:
        return ""
    if not isinstance(reconstructed, dict):
        raise Pending("invalid-receipt-provenance")
    source = reconstructed.get("source")
    at = reconstructed.get("at")
    if not isinstance(source, str) or not re.fullmatch(
        r"[A-Za-z0-9._/-]{1,160}", source
    ):
        raise Pending("invalid-receipt-provenance")
    if not isinstance(at, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", at
    ):
        raise Pending("invalid-receipt-provenance")
    return source


def mailbox_for(metadata):
    """The destination mailbox whose inbox can prove arrival, or raise."""
    recipient = metadata.get("aviso")
    if not isinstance(recipient, str) or not re.fullmatch(
        r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", recipient
    ):
        raise Pending("invalid-recipient")
    return recipient


def write_metadata(path, metadata):
    fd, temporary = tempfile.mkstemp(prefix=".meta-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(metadata, output, ensure_ascii=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def sync_directory(path):
    if os.name == "posix":
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def delivery_files(metadata_path, recording, artifact_dir=None):
    metadata = read_metadata(metadata_path)
    validate_binding(metadata, recording)
    if metadata_path.parent.is_symlink():
        raise Pending("symlink-delivery-directory")
    files = [fingerprint(path) for path in artifacts(recording, artifact_dir)]
    for entry in files[1:]:
        if fingerprint(metadata_path.parent / entry["name"]) != entry:
            raise Pending("delivery-copy-mismatch")
    return metadata, files


def prepare_delivery(metadata_path, recording, artifact_dir=None):
    """Bind the artifacts before MIME generation, invalidating old acceptance."""
    metadata, files = delivery_files(metadata_path, recording, artifact_dir)
    metadata.pop("delivery", None)
    metadata["delivery_prepared"] = {"recording": recording.name, "files": files}
    write_metadata(metadata_path, metadata)


def send_delivery(metadata_path, recording, message_path, run=subprocess.run, artifact_dir=None):
    """Submit immutable in-memory MIME bytes and record exactly what was sent."""
    metadata, files = delivery_files(metadata_path, recording, artifact_dir)
    prepared = {"recording": recording.name, "files": files}
    if metadata.get("delivery_prepared") != prepared:
        raise Pending("delivery-content-changed-before-send")
    regular(message_path)
    with message_path.open("rb") as source:
        message = source.read((100 << 20) + 1)
    if len(message) > 100 << 20:
        raise Pending("message-too-large")
    parsed = BytesParser(policy=email.policy.default).parsebytes(message)
    attachments = {}
    for part in parsed.walk():
        name = part.get_filename()
        if name is None:
            continue
        if name in attachments:
            raise Pending("duplicate-message-attachment")
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            raise Pending("invalid-message-attachment")
        attachments[name] = {
            "name": name,
            "size": len(payload),
            "md5": hashlib.md5(payload).hexdigest(),
        }
    expected = {
        entry["name"]: entry
        for entry in files[1:]
        if not entry["name"].endswith(".coherencia.md")
    }
    if attachments != expected:
        raise Pending("message-attachment-mismatch")
    # subprocess receives these exact bytes, not a path a writer could replace.
    result = run(
        ["/usr/sbin/sendmail", "-t", "-oi"],
        input=message,
        capture_output=True,
        timeout=120,
        check=False,
    )
    if result.returncode:
        raise Pending("sendmail-not-accepted")
    current_metadata, current_files = delivery_files(metadata_path, recording, artifact_dir)
    if current_metadata != metadata or current_files != files:
        raise Pending("delivery-content-changed-after-send")
    metadata.pop("delivery_prepared")
    metadata["delivery"] = {
        "schema": 2,
        "channel": "sendmail",
        "status": "accepted-by-sendmail",
        "recording": recording.name,
        "message_id": (parsed.get("Message-ID") or "").strip(),
        "recipient": email.utils.parseaddr(parsed.get("To") or "")[1],
        "files": files,
        "message_sha256": hashlib.sha256(message).hexdigest(),
    }
    write_metadata(metadata_path, metadata)


def archive_routes(value):
    """Read explicit deployment routes; no fallback from project to organization."""
    routes = {}
    for line in value.splitlines():
        if not line.strip():
            continue
        department, separator, folder = line.strip().partition(":")
        if (
            not separator
            or department in routes
            or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", department)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", folder)
        ):
            raise Pending("invalid-archive-route-map")
        routes[department] = folder
    return routes


def drive_reader():
    # Import and authenticate only for a live archive scan, never on import/tests.
    import google.auth.transport.requests as transport
    import google.oauth2.service_account as service_account

    credentials = service_account.Credentials.from_service_account_file(
        SA_PATH,
        scopes=["https://www.googleapis.com/auth/drive.readonly"],
        subject=SUBJECT,
    )
    credentials.refresh(transport.Request())

    def request(params):
        url = "https://www.googleapis.com/drive/v3/files?" + urllib.parse.urlencode(
            params
        )
        query = urllib.request.Request(
            url, headers={"Authorization": "Bearer " + credentials.token}
        )
        with urllib.request.urlopen(query, timeout=60) as response:
            return json.load(response)

    return request


def gmail_reader(mailbox):
    # Authenticate only for a live mailbox read, never on import/tests.
    import google.auth.transport.requests as transport
    import google.oauth2.service_account as service_account

    credentials = service_account.Credentials.from_service_account_file(
        SA_PATH,
        scopes=["https://www.googleapis.com/auth/gmail.readonly"],
        subject=mailbox,
    )
    credentials.refresh(transport.Request())

    def request(path, params):
        url = "https://gmail.googleapis.com/gmail/v1/users/%s/%s?%s" % (
            urllib.parse.quote(mailbox, safe=""),
            path,
            urllib.parse.urlencode(params),
        )
        query = urllib.request.Request(
            url, headers={"Authorization": "Bearer " + credentials.token}
        )
        with urllib.request.urlopen(query, timeout=60) as response:
            return json.load(response)

    return request


def message_parts(payload):
    """Walk a Gmail payload tree, yielding every part that has a body."""
    if not isinstance(payload, dict):
        return
    if payload.get("filename"):
        yield payload
    for part in payload.get("parts") or []:
        yield from message_parts(part)


def arrival_age_hours(arrival):
    """Hours since this observation was made, or None when it cannot be aged."""
    if not isinstance(arrival, dict):
        return None
    checked = arrival.get("checked_at")
    if not isinstance(checked, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", checked
    ):
        return None
    try:
        when = datetime.strptime(checked, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - when).total_seconds() / 3600.0


def arrival_record(metadata, request):
    """Observe this delivery inside the recipient mailbox, by Message-ID.

    Search, not assumption: the receipt names the message this host handed
    off, and the destination mailbox either holds that exact Message-ID or it
    does not. Attachment names and sizes are compared as a second witness.
    """
    receipt = metadata.get("delivery")
    if not isinstance(receipt, dict):
        raise Pending("delivery-not-confirmed")
    message_id = receipt.get("message_id")
    if not isinstance(message_id, str) or not re.fullmatch(
        r"<[^<>\s]{3,250}>", message_id
    ):
        raise Pending("receipt-without-message-id")
    mailbox = mailbox_for(metadata)
    found = request(
        "messages",
        {"q": "rfc822msgid:%s" % message_id, "maxResults": 5},
    )
    items = found.get("messages", [])
    if not isinstance(items, list):
        raise Pending("arrival-search-failed")
    if not items:
        raise Pending("arrival-not-found")
    if len(items) > 1:
        raise Pending("arrival-ambiguous")
    identity = items[0].get("id")
    if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_-]{5,64}", identity):
        raise Pending("arrival-search-failed")
    message = request(
        "messages/%s" % urllib.parse.quote(identity, safe=""), {"format": "full"}
    )
    labels = message.get("labelIds")
    if not isinstance(labels, list) or "TRASH" in labels:
        raise Pending("arrival-in-trash")
    payload = message.get("payload") or {}
    headers = {
        entry.get("name", "").lower(): entry.get("value", "")
        for entry in (payload.get("headers") or [])
        if isinstance(entry, dict)
    }
    if (headers.get("message-id") or "").strip() != message_id:
        raise Pending("arrival-message-id-mismatch")
    attachments = []
    for part in message_parts(payload):
        body = part.get("body") or {}
        size = body.get("size")
        if not isinstance(size, int):
            raise Pending("arrival-attachment-unmeasurable")
        # A name and a size describe a shape, not a document. Gmail has just
        # told us the part's metadata; only the bytes prove that what arrived
        # is what this host handed off. The receipt already carries each
        # artifact's md5, so this costs one download per attachment (about
        # 2.7 MB for a real package) and never touches the recording.
        attachment_id = body.get("attachmentId")
        if not isinstance(attachment_id, str) or not attachment_id:
            raise Pending("arrival-attachment-unverifiable")
        blob = request(
            "messages/%s/attachments/%s"
            % (
                urllib.parse.quote(identity, safe=""),
                urllib.parse.quote(attachment_id, safe=""),
            ),
            {},
        )
        data = blob.get("data")
        if not isinstance(data, str):
            raise Pending("arrival-attachment-unverifiable")
        try:
            content = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
        except (ValueError, TypeError):
            raise Pending("arrival-attachment-unreadable")
        if len(content) != size:
            raise Pending("arrival-attachment-mismatch")
        attachments.append(
            {
                "name": part["filename"],
                "size": size,
                "md5": hashlib.md5(content).hexdigest(),
            }
        )
    expected_files = receipt.get("files")
    if not isinstance(expected_files, list) or not expected_files:
        raise Pending("delivery-not-confirmed")
    expected = [
        entry
        for entry in expected_files[1:]
        if isinstance(entry, dict)
        and not str(entry.get("name", "")).endswith(".coherencia.md")
    ]
    if sorted((e.get("name"), e.get("size")) for e in attachments) != sorted(
        (e.get("name"), e.get("size")) for e in expected
    ):
        raise Pending("arrival-attachment-mismatch")
    # Same names, same sizes, different bytes: the case metadata cannot see.
    if sorted(e.get("md5") for e in attachments) != sorted(
        e.get("md5") for e in expected
    ):
        raise Pending("arrival-attachment-content-mismatch")
    internal = message.get("internalDate")
    received_at = ""
    if isinstance(internal, str) and internal.isdigit():
        received_at = datetime.fromtimestamp(
            int(internal) / 1000, timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "message_id": message_id,
        "mailbox": mailbox,
        "gmail_id": identity,
        "thread_id": str(message.get("threadId", "")),
        "received_at": received_at,
        "labels": [label for label in labels if isinstance(label, str)],
        "attachments": attachments,
        "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def verify_arrival(path, attempts=3, delay=10):
    """Record the destination mailbox's copy in the delivery metadata.

    Retries only the one gap that resolves itself: mail has to land and be
    indexed before it can be found. Every other verdict is final on the spot.
    """
    metadata = read_metadata(path)
    mailbox = mailbox_for(metadata)
    record = None
    for attempt in range(attempts):
        try:
            record = arrival_record(metadata, gmail_reader(mailbox))
            break
        except Pending as exc:
            if str(exc) != "arrival-not-found" or attempt + 1 >= attempts:
                raise
            time.sleep(delay)
    current = read_metadata(path)
    if current.get("delivery") != metadata.get("delivery"):
        raise Pending("delivery-changed-before-arrival")
    current["arrival"] = record
    write_metadata(path, current)
    return record


def archive_index(folder, request):
    """Require a complete, paginated response from this exact destination."""
    result = {}
    token = None
    seen = set()
    for _ in range(1000):
        params = {
            "q": "'%s' in parents and trashed=false" % folder,
            "fields": "nextPageToken,incompleteSearch,files(id,size,md5Checksum,parents)",
            "pageSize": 1000,
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        if token:
            params["pageToken"] = token
        response = request(params)
        if response.get("incompleteSearch") or not isinstance(
            response.get("files"), list
        ):
            raise Pending("incomplete-archive-listing")
        for item in response["files"]:
            digest = item.get("md5Checksum", "")
            size = item.get("size", "")
            if (
                folder in item.get("parents", [])
                and item.get("id")
                and re.fullmatch(r"[0-9a-f]{32}", digest)
                and str(size).isdigit()
            ):
                identity = item["id"]
                key = (int(size), digest)
                if identity in result and result[identity] != key:
                    raise Pending("conflicting-archive-object")
                result[identity] = key
        token = response.get("nextPageToken")
        if not token:
            return result
        if not isinstance(token, str) or token in seen:
            raise Pending("invalid-pagination")
        seen.add(token)
    raise Pending("archive-listing-limit")


def delivery_metadata_path(recording, deliveries):
    matches = {}
    for directory in deliveries.iterdir():
        # Only this exact recording's dated delivery directory is eligible.
        if not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}_" + re.escape(recording.stem), directory.name
        ):
            continue
        if directory.is_symlink() or not directory.is_dir():
            raise Pending("invalid-delivery-directory")
        matches[str(directory)] = directory / "meta.json"
    if not matches or len(matches) > 2:
        raise Pending("delivery-missing-or-ambiguous")

    # The decision selects between two existing, exactly bound packages. The
    # rest of the cleanup checks the selected metadata and artifacts as usual.
    if DECISIONS.is_symlink():
        raise Pending("invalid-delivery-decision")
    selected = None
    for path in DECISIONS.glob("*.json"):
        try:
            decision = read_metadata(path)
        except (OSError, ValueError) as exc:
            raise Pending("invalid-delivery-decision") from exc
        if (
            decision.get("tipo") != "designacion-canonica-documental"
            or decision.get("grabacion") != recording.stem
            or decision.get("estado") != "aprobada"
        ):
            continue
        canonical = decision.get("paquete_canonico")
        preserved = decision.get("paquete_conservado_en_su_sitio")
        if (
            decision.get("schema") != 1
            or not isinstance(canonical, str)
            or not isinstance(preserved, str)
            or canonical == preserved
            or canonical not in matches
            or preserved not in matches
            or selected is not None
        ):
            raise Pending("invalid-delivery-decision")
        selected = matches[canonical]
    if selected is not None:
        return selected
    if len(matches) == 1:
        return next(iter(matches.values()))
    raise Pending("delivery-missing-or-ambiguous")


def cleanup_plan(recording, deliveries, routes, request, reverify=False, explain=False):
    """Return a complete verified group or raise; never match by substring."""
    if any(
        other != recording and room_name(other) == room_name(recording)
        for other in recording.parent.glob("*.mp4")
    ):
        raise Pending("shared-local-derivatives")
    meta_path = delivery_metadata_path(recording, deliveries)
    metadata = read_metadata(meta_path)
    department = validate_binding(metadata, recording)
    folder = routes.get(department)
    if not folder:
        raise Pending("explicit-final-archive-required")
    receipt = metadata.get("delivery")
    if (
        not isinstance(receipt, dict)
        or receipt.get("schema") != 2
        or receipt_channel(receipt) is None
        or receipt.get("recording") != recording.name
    ):
        raise Pending("delivery-not-confirmed")
    if not isinstance(receipt.get("message_id"), str) or not re.fullmatch(
        r"<[^<>\s]{3,250}>", receipt.get("message_id", "")
    ):
        raise Pending("receipt-without-message-id")
    reconstructed = receipt_provenance(receipt)
    if not reconstructed and not re.fullmatch(
        r"[0-9a-f]{64}", receipt.get("message_sha256", "")
    ):
        raise Pending("delivery-not-confirmed")
    # Acceptance left this host; it never proved the message was read anywhere.
    # Arrival is a separate, recorded observation of the destination mailbox.
    # The gap is noted, not raised yet: the integrity checks below must still
    # run for a closed case, so a vanished Drive object keeps shouting even
    # when the case will never be deleted.
    arrival = metadata.get("arrival")
    arrival_gap = (
        not isinstance(arrival, dict)
        or arrival.get("message_id") != receipt.get("message_id")
        or arrival.get("mailbox") != mailbox_for(metadata)
        or not isinstance(arrival.get("attachments"), list)
    )
    arrival_age = arrival_age_hours(arrival)
    arrival_stale = arrival_age is None or arrival_age > ARRIVAL_MAX_AGE_HOURS
    candidates = artifacts(recording, artifact_directory(recording))
    local = [fingerprint(path) for path in candidates]
    if receipt.get("files") != local:
        raise Pending("delivery-content-changed")
    for entry in local[1:]:
        if fingerprint(meta_path.parent / entry["name"]) != entry:
            raise Pending("delivery-copy-mismatch")
    index = archive_index(folder, request)
    # Each artifact consumes a distinct Drive object, even with identical bytes.
    # The coherence report travels to Secretaria by mail and is never written to
    # the department archive, so it is bound locally but not required there.
    remaining = dict(index)
    for entry in local:
        if entry["name"].endswith(".coherencia.md"):
            continue
        identity = next(
            (
                identity
                for identity, value in remaining.items()
                if value == (entry["size"], entry["md5"])
            ),
            None,
        )
        if identity is None:
            raise Pending("artifact-not-in-final-archive")
        del remaining[identity]
    # A closure is a decision about custody, not a gap in evidence: nothing
    # in this group is ever a deletion candidate, arrival or not.
    closed = closure_of(metadata)
    if closed:
        raise Retained(closed)
    if reverify:
        # The pass that deletes asks the destination mailbox at that instant.
        # A stored observation is a record of what was true when it was taken,
        # and a month-old photograph must not authorise removing bytes today:
        # the message may have been moved, deleted or replaced since. The live
        # answer is the authority, and it is what gets written back below.
        fresh = arrival_record(metadata, gmail_reader(mailbox_for(metadata)))
        if fresh.get("message_id") != receipt.get("message_id"):
            raise Pending("arrival-message-id-mismatch")
        if delivery_metadata_path(recording, deliveries) != meta_path:
            raise Pending("delivery-selection-changed")
        current = read_metadata(meta_path)
        if current.get("delivery") != metadata.get("delivery"):
            raise Pending("delivery-changed-before-arrival")
        current["arrival"] = fresh
        write_metadata(meta_path, current)
        return list(zip(candidates, local))
    if arrival_gap:
        raise Pending("arrival-not-verified")
    if explain and arrival_stale:
        # Read-only pass: say out loud that this stored observation is old
        # enough that a deletion would ignore it and look again.
        print(
            "NOTE %s\tarrival-stale-%s"
            % (
                recording.name,
                "never-checked" if arrival_age is None else "%dh" % int(arrival_age),
            )
        )
    return list(zip(candidates, local))


def remove_verified(plan):
    """Retire reversibly, then commit and purge from a private staging folder.

    Pre-commit failures roll back without overwriting a newly created source.
    A crash leaves a durable journal; startup recovery handles it before scans.
    Purge is retryable, not an atomic multi-file filesystem deletion.
    The group may span two directories (the recording in REC, its derived
    artifacts in archive-work/<stem>), so each directory is staged separately.
    """
    for path, expected in plan:
        if fingerprint(path) != expected:
            raise Pending("local-file-changed-before-cleanup")
    groups = {}
    for path, expected in plan:
        groups.setdefault(path.parent, []).append((path, expected))
    for root, group in groups.items():
        remove_group(root, group)


def remove_group(root, plan):
    stage = Path(tempfile.mkdtemp(prefix=".cleanup-", dir=root))
    sync_directory(root)
    journal = stage / "journal.json"
    write_metadata(journal, {"state": "prepared", "files": [e for _, e in plan]})
    try:
        for path, expected in plan:
            if fingerprint(path) != expected:
                raise Pending("local-file-changed-before-cleanup")
            os.rename(path, stage / path.name)
        if any(fingerprint(stage / e["name"]) != e for _, e in plan):
            raise Pending("staged-content-changed")
        sync_directory(stage)
        sync_directory(root)
        files = [e for _, e in plan]
        audit_group(stage, files, "intent")
        write_metadata(journal, {"state": "committed", "files": files, "audited": True})
    except Exception:
        recover_stage(stage)
        raise
    recover_stage(stage)


def recover_stage(stage):
    if stage.is_symlink() or not stage.is_dir():
        raise Pending("invalid-cleanup-stage")
    journal = read_metadata(stage / "journal.json")
    files = journal.get("files")
    if (
        journal.get("state") not in {"prepared", "committed"}
        or not isinstance(files, list)
        or not files
    ):
        raise Pending("invalid-cleanup-journal")
    names = [entry.get("name") for entry in files if isinstance(entry, dict)]
    if (
        len(names) != len(files)
        or len(names) != len(set(names))
        or any(
            not isinstance(name, str)
            or name in {".", "..", "journal.json"}
            or "/" in name
            or "\\" in name
            for name in names
        )
    ):
        raise Pending("invalid-cleanup-journal-path")
    if journal["state"] == "committed" and not journal.get("audited"):
        audit_group(stage, files, "recovery-intent")
    for entry in files:
        staged = stage / entry["name"]
        if not staged.exists() and not staged.is_symlink():
            if (
                journal["state"] == "prepared"
                and not (stage.parent / entry["name"]).exists()
            ):
                raise Pending("cleanup-recovery-file-missing")
            continue
        regular(staged)
        if journal["state"] == "prepared":
            original = stage.parent / entry["name"]
            if original.exists() or original.is_symlink():
                raise Pending("cleanup-rollback-source-conflict")
            os.rename(staged, original)
        else:
            if fingerprint(staged) != entry:
                raise Pending("committed-stage-changed")
            staged.unlink()
    sync_directory(stage.parent)
    sync_directory(stage)
    if journal["state"] == "committed":
        audit_group(stage, files, "purged")
    (stage / "journal.json").unlink()
    stage.rmdir()
    sync_directory(stage.parent)


def recover_cleanup(root):
    for stage in root.glob(".cleanup-*"):
        recover_stage(stage)


def cgroup_unit():
    """The systemd unit this process runs in, when there is one."""
    try:
        cgroup = Path("/proc/self/cgroup").read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in cgroup.splitlines():
        for field in line.split("/"):
            if field.endswith(".service"):
                return field
    return ""


def execution_origin():
    """Name who ran this pass: the hourly timer or a human at a shell.

    The unit name lives in the cgroup of the service process, so a manual run
    that inherits nothing from systemd can never be recorded as a timer run,
    and any other activator (a transient unit, a wrapper) is recorded as its
    own kind instead of being guessed into one of the two.
    """
    unit = cgroup_unit()
    if unit == "post-meeting.service":
        return "timer"
    if unit or os.environ.get("INVOCATION_ID"):
        return "systemd"
    return "manual"


def audit_group(stage, files, event):
    append_audit("cleanup-events.jsonl", {
        "event": event, "transaction": str(stage), "files": files,
        "origin": execution_origin(),
    })


def record_run(origin, removed, held, reasons, retained=()):
    """Append proof of who ran the cleanup and what it did, before returning.

    A deletion that cannot name its executor cannot be audited afterwards, so
    the record is written on the same pass that removes files, not by the
    caller and not from memory.
    """
    append_audit("cleanup-runs.jsonl", {"origin": origin, "removed": removed,
                  "held": held, "retained": list(retained), "reasons": reasons})


def append_audit(filename, entry):
    entry.update({
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "unit": cgroup_unit(),
        "invocation": os.environ.get("INVOCATION_ID", ""),
        "uid": os.geteuid(),
        "pid": os.getpid(),
    })
    descriptor = os.open(REC / filename, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    sync_directory(REC)


def explain_archive_map():
    """Load the operator's Bash config when no route map was supplied."""
    config = os.path.abspath(
        os.environ.get("POST_MEETING_CONFIG", "/opt/post-meeting/config")
    )
    try:
        result = subprocess.run(
            ["bash", "-c",
             '. "$1" >/dev/null 2>&1 || exit 2; printf "%s" "${CLEANUP_ARCHIVE_MAP:-}"',
             "cotejo", config],
            check=True, capture_output=True, text=True, timeout=30,
        )
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        raise Pending("cleanup-config-unreadable") from exc
    return result.stdout


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--borrar",
        action="store_true",
        help="remove verified local artifacts (re-checks arrival first)",
    )
    parser.add_argument(
        "--explain",
        action="store_true",
        help="print the exact evidence gap per recording (never removes by itself)",
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--prepare-delivery", type=Path)
    action.add_argument("--send-delivery", type=Path)
    action.add_argument("--verify-arrival", type=Path)
    parser.add_argument("--message", type=Path)
    parser.add_argument("--recording", type=Path)
    parser.add_argument("--artifacts-dir", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.verify_arrival:
            if args.borrar or args.recording or args.message:
                raise Pending("invalid-delivery-command")
            verify_arrival(args.verify_arrival)
            return 0
        if args.prepare_delivery or args.send_delivery:
            if not args.recording or args.borrar:
                raise Pending("invalid-delivery-command")
            if args.prepare_delivery:
                prepare_delivery(args.prepare_delivery, args.recording, args.artifacts_dir)
            elif args.message:
                send_delivery(args.send_delivery, args.recording, args.message, artifact_dir=args.artifacts_dir)
            else:
                raise Pending("message-required")
            return 0
        archive_map = os.environ.get("CLEANUP_ARCHIVE_MAP")
        if archive_map is None and args.explain and not args.borrar:
            archive_map = explain_archive_map()
        routes = archive_routes(archive_map or "")
        if not routes:
            raise Pending("explicit-final-archive-required")
        if args.borrar:
            recover_cleanup(REC)
            if ARCHIVE_WORK.is_dir() and not ARCHIVE_WORK.is_symlink():
                for directory in sorted(ARCHIVE_WORK.glob("*")):
                    if directory.is_dir() and not directory.is_symlink():
                        recover_cleanup(directory)
        request = drive_reader()
    except (OSError, ValueError, UnicodeError) as exc:
        reason = (
            str(exc) if isinstance(exc, Pending) else "error:" + type(exc).__name__
        )
        if args.explain:
            print("ERROR setup\t" + reason)
        if args.verify_arrival:
            print("HOLD arrival: " + reason, file=sys.stderr)
        elif reason == "cleanup-config-unreadable":
            print("HOLD cleanup: " + reason, file=sys.stderr)
        else:
            print(
                "HOLD cleanup: configuration or delivery evidence unavailable",
                file=sys.stderr,
            )
        return 2
    pending = False
    reasons = {}
    removed = []
    held = []
    retained = []
    origin = execution_origin() if args.borrar else None
    for recording in sorted(REC.glob("*.mp4")):
        try:
            plan = cleanup_plan(
                recording,
                REC / "entregas",
                routes,
                request,
                reverify=args.borrar,
                explain=args.explain,
            )
            if args.borrar:
                remove_verified(plan)
            print(("REMOVED " if args.borrar else "VERIFIED ") + recording.name)
            reasons["verified"] = reasons.get("verified", 0) + 1
            if args.borrar:
                removed.append(recording.name)
        except Retained as exc:
            # Closed on purpose: not a gap in the evidence, and never a
            # candidate for deletion. Kept visible so the count stays exact.
            reasons["closed-by-decision"] = reasons.get("closed-by-decision", 0) + 1
            retained.append(recording.name)
            if args.explain:
                print("RETAINED " + recording.name + "\tclosed-by-decision")
            else:
                print("RETAINED cleanup: " + recording.name + " (kept by decision)")
        except Pending as exc:
            pending = True
            reason = str(exc)
            reasons[reason] = reasons.get(reason, 0) + 1
            held.append(recording.name)
            if args.explain:
                print("HOLD " + recording.name + "\t" + reason)
            else:
                print("HOLD cleanup: " + recording.name + " (incomplete evidence)")
        except Exception as exc:
            # A transport/parse/file failure cannot authorize deletion or expose
            # credential-bearing response bodies in logs: only the exception
            # class is ever printed, never its message or the response body.
            pending = True
            reason = "error:" + type(exc).__name__
            reasons[reason] = reasons.get(reason, 0) + 1
            held.append(recording.name)
            if args.explain:
                print("ERROR " + recording.name + "\t" + reason)
            else:
                print("HOLD cleanup: " + recording.name + " (incomplete evidence)")
    if args.explain:
        for reason, count in sorted(reasons.items(), key=lambda item: (-item[1], item[0])):
            print("SUMMARY\t%d\t%s" % (count, reason))
    if args.borrar:
        try:
            record_run(origin, removed, held, reasons, retained)
        except OSError as exc:
            print("run-not-recorded: " + type(exc).__name__, file=sys.stderr)
            return 2
    return 2 if pending else 0


if __name__ == "__main__":
    sys.exit(main())
