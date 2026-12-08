#!/usr/bin/env python3
"""Check that the three routing maps in config name the same departments.

The same department is described in DEPT_MAP (mailbox), DEPT_INBOX_MAP (Drive
inbox) and CLEANUP_ARCHIVE_MAP (final archive folder). Aliases such as
an alias and its target exist in all three, so editing one map and forgetting the
others moves files to the wrong Drive folder and no receipt can detect it,
because the receipt is issued against the destination the process believed
correct. This checker reads the values bash actually sees, so it cannot drift
from what the pipeline uses.

Exit 0: consistent. Exit 1: inconsistent. Exit 2: configuration unreadable.
"""

import os
import subprocess
import sys

CONFIG = os.environ.get("POST_MEETING_CONFIG", "/opt/post-meeting/config")
MAPS = ("DEPT_MAP", "DEPT_INBOX_MAP", "CLEANUP_ARCHIVE_MAP")
SEP = "\x1e"


def read_maps():
    names = " ".join('"$%s"' % name for name in MAPS)
    script = (
        'unset ' + ' '.join(MAPS) + '; set -a; . "$1" >/dev/null 2>&1 || exit 2; '
        'printf "%s' + SEP + '%s' + SEP + '%s' + SEP + '" ' + names
    )
    done = subprocess.run(
        ["bash", "-c", script, "check-maps", os.path.abspath(CONFIG)], capture_output=True, text=True, timeout=30
    )
    if done.returncode != 0:
        raise ValueError("no se pudo leer la configuracion con bash")
    parts = done.stdout.split(SEP)
    if len(parts) != len(MAPS) + 1 or parts[-1]:
        raise ValueError("salida incompleta al leer los mapas")
    return dict(zip(MAPS, parts))


def parse(raw):
    """Return key -> value, rejecting the same key with two different values."""
    result = {}
    conflicts = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key, value = key.strip().lower(), value.strip()
        if not key:
            continue
        if key in result and result[key] != value:
            conflicts.append((key, result[key], value))
        result[key] = value
    return result, conflicts


def main():
    try:
        raw = read_maps()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print("ERROR maps-unreadable: " + type(exc).__name__)
        return 2

    parsed = {}
    failed = False
    for name in MAPS:
        values, conflicts = parse(raw[name])
        parsed[name] = values
        if not values or not all(values.values()):
            failed = True
            print("ERROR %s: mapa o destino vacio" % name)
        for key, first, second in conflicts:
            failed = True
            print("ERROR %s: '%s' definido dos veces (%s / %s)" % (name, key, first, second))
        print("INFO %s: %d claves" % (name, len(values)))

    # An alias pair must be an alias pair in every map that knows both keys.
    for other in MAPS[1:]:
        first, second = parsed[MAPS[0]], parsed[other]
        for left in first:
            for right in first:
                if left >= right or left not in second or right not in second:
                    continue
                if (first[left] == first[right]) != (second[left] == second[right]):
                    failed = True
                    print(
                        "ERROR alias incoherente entre %s y %s: '%s' y '%s' (%s / %s)"
                        % (MAPS[0], other, left, right, first[left], first[right])
                    )

    aliases = {}
    for name, values in parsed.items():
        groups = {}
        for key, value in values.items():
            groups.setdefault(value, []).append(key)
        aliases[name] = {tuple(sorted(v)) for v in groups.values() if len(v) > 1}
    for group in set().union(*aliases.values()) if aliases else set():
        present = [name for name in MAPS if group in aliases.get(name, set())]
        if len(present) > 1:
            print("INFO alias %s en %s" % (" == ".join(group), ", ".join(present)))
        else:
            print(
                "WARN alias %s solo consta en %s: si el resto de mapas no lo "
                "repite, el destino puede divergir" % (" == ".join(group), present[0])
            )

    missing_seen = {}
    for name in MAPS:
        for key in parsed[name]:
            absent = [other for other in MAPS if key not in parsed[other]]
            if absent:
                missing_seen[key] = absent
    for key, absent in sorted(missing_seen.items()):
        print(
            "INFO '%s' no figura en %s (puede ser normal: no toda persona "
            "tiene bandeja ni archivo)" % (key, ", ".join(absent))
        )

    if failed:
        print("RESULT inconsistent")
        return 1
    print("RESULT consistent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
