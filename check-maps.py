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
SHARED_MAILBOXES = "SHARED_DEPT_MAILBOXES"
SEP = "\x1e"


def read_maps():
    settings = (*MAPS, SHARED_MAILBOXES)
    names = " ".join('"$%s"' % name for name in settings)
    format_string = SEP.join(["%s"] * len(settings)) + SEP
    script = (
        'unset ' + ' '.join(settings) + '; set -a; . "$1" >/dev/null 2>&1 || exit 2; '
        'printf "' + format_string + '" ' + names
    )
    done = subprocess.run(
        ["bash", "-c", script, "check-maps", os.path.abspath(CONFIG)], capture_output=True, text=True, timeout=30
    )
    if done.returncode != 0:
        raise ValueError("no se pudo leer la configuracion con bash")
    parts = done.stdout.split(SEP)
    if len(parts) != len(settings) + 1 or parts[-1]:
        raise ValueError("salida incompleta al leer los mapas")
    return dict(zip(settings, parts))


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


def shared_mailbox_pairs(raw, maps):
    """Recognize explicit mailbox sharing only for independently filed departments."""
    declared, conflicts = parse(raw)
    if conflicts or any(
        line.strip() and not line.lstrip().startswith("#") and ":" not in line
        for line in raw.splitlines()
    ):
        raise ValueError("declaración inválida o duplicada")

    mail, inbox, archive = (maps[name] for name in MAPS)
    pairs = set()
    for left, right in declared.items():
        complete = all(values.get(left) and values.get(right) for values in maps.values())
        if left == right or not complete:
            raise ValueError("ambos departamentos requieren rutas completas")
        if mail[left] != mail[right]:
            raise ValueError("los departamentos declarados deben compartir el mismo buzón")
        left_inbox, right_inbox = (inbox[key].split("|", 1)[0].strip() for key in (left, right))
        if not (left_inbox and right_inbox) or left_inbox == right_inbox or archive[left] == archive[right]:
            raise ValueError("cada departamento debe tener su propia bandeja y archivo final")
        pairs.add(tuple(sorted((left, right))))
    return pairs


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

    try:
        shared = shared_mailbox_pairs(raw[SHARED_MAILBOXES], parsed)
    except ValueError as exc:
        print("ERROR %s: %s" % (SHARED_MAILBOXES, exc))
        shared = set()
        failed = True

    # A true alias must agree in every map that knows both keys.
    for other in MAPS[1:]:
        first, second = parsed[MAPS[0]], parsed[other]
        for left in first:
            for right in first:
                if left >= right or left not in second or right not in second:
                    continue
                if (left, right) in shared:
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
        if group in shared and present == [MAPS[0]]:
            print("INFO buzón compartido %s" % " / ".join(group))
        elif len(present) > 1:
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
