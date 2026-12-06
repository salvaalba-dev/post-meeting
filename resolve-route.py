#!/usr/bin/env python3
"""Resolve explicit meeting delivery context; never infer it from the title."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


class RoutePending(ValueError):
    """Delivery must wait for an explicit, valid destination."""


def department(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", value):
        raise RoutePending("invalid-department")
    return value


def read_small(path):
    with path.open("rb") as source:
        value = source.read(65537)
    if len(value) > 65536:
        raise RoutePending("routing-metadata-too-large")
    return value.decode("utf-8")


def resolve(recording, lookup_python, lookup_script, run=subprocess.run):
    """Local override, then explicit metadata, then the existing order lookup.

    These inputs are operator-controlled routing metadata, not document text.
    The caller must still require an exact destination in its existing map.
    No input to this helper assigns a document category or reader permission.
    """
    recording = Path(recording)
    override = Path(str(recording) + ".dept")
    metadata = Path(str(recording) + ".meta.json")
    if override.exists():
        return department(read_small(override).strip())
    if metadata.exists():

        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise RoutePending("duplicate-routing-field")
                result[key] = value
            return result

        document = json.loads(read_small(metadata), object_pairs_hook=unique)
        if not isinstance(document, dict):
            raise RoutePending("invalid-routing-metadata")
        # A present but incomplete metadata file must not fall back to another
        # source that may describe a different meeting or departmental context.
        return department(document.get("department"))
    lookup_key = recording.stem
    raw_metadata = Path(str(recording) + '.jibri.json')
    if raw_metadata.exists():
        from routing_common import read_json, room_from_url
        lookup_key = 'room:' + room_from_url(read_json(raw_metadata).get('meeting_url'))
    try:
        result = run(
            [lookup_python, lookup_script, lookup_key],
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RoutePending("order-lookup-unavailable") from exc
    if result.returncode:
        # Third-party errors may contain credentials or response bodies.
        raise RoutePending("order-lookup-failed")
    if not result.stdout.strip():
        raise RoutePending("order-context-missing")
    return department(result.stdout.strip())


def archive_folder(recording, config):
    from routing_common import read_json, room_from_url, room_name

    recording = Path(recording)
    policy = read_json(config)
    if (recording.stem not in policy["recover_recordings"]
            and recording.stat().st_mtime < policy["new_recordings_after"]):
        return None
    metadata = Path(str(recording) + ".jibri.json")
    if not metadata.is_file():
        return None
    room = room_from_url(read_json(metadata).get("meeting_url"))
    go_rooms = {room_name(value) for value in policy["go_rooms"]}
    if room not in go_rooms and re.search(r"\balmaponia\b", re.sub(r"[_-]", " ", room), re.IGNORECASE):
        raise RoutePending("project-context-required")
    folder = policy["go_folder_id"] if room in go_rooms else policy.get("au_folder_id")
    if folder is not None and not re.fullmatch(r"[A-Za-z0-9_-]{25,}", folder):
        raise RoutePending("invalid-archive-folder-id")
    return folder


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path)
    parser.add_argument("--lookup-python", required=False)
    parser.add_argument("--lookup-script", required=False)
    parser.add_argument("--missing-exit-status", action="store_true")
    parser.add_argument("--archive-config")
    args = parser.parse_args(argv)
    if not args.archive_config and not (args.lookup_python and args.lookup_script):
        parser.error("lookup requires --lookup-python and --lookup-script")
    try:
        if args.archive_config:
            folder = archive_folder(args.recording, args.archive_config)
            if not folder:
                return 4
            print(folder)
            return 0
        print(resolve(args.recording, args.lookup_python, args.lookup_script))
        return 0
    except (ValueError, OSError, UnicodeError) as exc:
        reason = (
            str(exc) if isinstance(exc, RoutePending) else "invalid-routing-metadata"
        )
        print("HOLD route: " + reason, file=sys.stderr)
        return 3 if args.missing_exit_status and reason == "order-context-missing" else 2
    except (KeyError, TypeError):
        print("HOLD route: invalid-archive-policy", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
