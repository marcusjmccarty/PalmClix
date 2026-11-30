#!/usr/bin/env python3
"""Checks that build_windows.ps1 runs on the packaged PalmClix for Windows.

    python build_checks.py replay CAPTURES WORK HELPER [HELPER ARGS...]
        Replays every recording listed in CAPTURES/expected.json (written by
        tools/make_synthetic_captures.py) through HELPER exactly as the app runs
        it (--simulate PCAP --json-progress --output DIR) and checks the exit
        code, the events, manifest.json and every decoded PNG against the
        expected counts; then rebuilds each session with --decode-session --rebuild.
    python build_checks.py replay-one PCAP WORK HELPER [HELPER ARGS...]
        The same for one recording without expected counts (an opted-in demo).
    python build_checks.py luts FILE
        FILE (written by PalmClix.exe --dump-luts) must equal decode_palmclix.lut_dump().
    python build_checks.py snapshots DIR
        The PNGs of PalmClix.exe --render-snapshots: present, 538x480, colour key
        in the corner and the camera body where the CI shape test looks.
    python build_checks.py licenses DIR
        The licence files of what PyInstaller bundles into the zip, as the Mac
        build collects them (tools/collect_licenses.py: every package in
        requirements.txt, PyInstaller for its bootloader, Python's LICENSE.txt,
        and a part of LICENSES/Python-incorporated-software.txt for this
        Python), plus Tcl/Tk's, which only the Windows app bundles (tkinter).

Exit code 0 when every check passes. No USB device is ever opened.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVENT = "PALMCLIX_EVENT "


class CheckFailed(Exception):
    pass


def expect(condition, message):
    if not condition:
        raise CheckFailed(message)


def run_helper(helper, arguments, timeout=900):
    try:
        return subprocess.run([*helper, *map(str, arguments)], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CheckFailed(f"could not run {' '.join(helper)}: {exc}") from exc


def events_of(stdout):
    events = []
    for line in stdout.splitlines():
        if line.startswith(EVENT):
            try:
                events.append(json.loads(line[len(EVENT):]))
            except ValueError as exc:
                raise CheckFailed(f"unreadable event line {line!r}") from exc
    return events


def describe(result):
    tail = (result.stdout + result.stderr).strip().splitlines()[-12:]
    return f"exit code {result.returncode}\n    " + "\n    ".join(tail)


def check_session(folder, expected=None):
    """manifest.json and the photos of one replayed session; returns the manifest."""
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    expect(manifest.get("schema") == "palmclix-session/2", f"{folder.name}: unexpected schema {manifest.get('schema')!r}")
    expect(manifest.get("complete") is True and manifest.get("error") is None,
           f"{folder.name}: session not complete ({manifest.get('error')!r})")
    expect(not manifest.get("decode_failures"), f"{folder.name}: decode failures {manifest.get('decode_failures')}")
    entries, photos = manifest.get("entries") or [], manifest.get("photos") or []
    expect(all(entry.get("received") for entry in entries), f"{folder.name}: not every entry was received")
    if expected is not None:
        counts = (len(entries), len(photos), len(manifest.get("skipped_slots") or []))
        wanted = (expected["entries"], expected["photos"], expected["skipped"])
        expect(counts == wanted, f"{folder.name}: entries/photos/skipped {counts}, expected {wanted}")
    else:
        expect(photos, f"{folder.name}: no photos")
    from PIL import Image
    for photo in photos:
        for quality in ("hq", "hs"):
            path = folder / photo[quality]
            expect(path.is_file(), f"{folder.name}: {photo[quality]} is missing")
            with Image.open(path) as image:
                expect(image.mode == "RGB" and image.size == (photo["width"], photo["height"]),
                       f"{folder.name}: {photo[quality]} is {image.mode} {image.size}, expected RGB "
                       f"{(photo['width'], photo['height'])}")
    return manifest


def replay(helper, pcap, output, expected=None):
    result = run_helper(helper, ["--simulate", pcap, "--json-progress", "--output", output])
    expect(result.returncode == 0, f"{Path(pcap).name}: replay failed, {describe(result)}")
    events = events_of(result.stdout)
    names = [event.get("event") for event in events]
    expect("error" not in names, f"{Path(pcap).name}: error event {events[names.index('error')] if 'error' in names else ''}")
    expect(names and names[-1] == "done", f"{Path(pcap).name}: the last event is not 'done' ({names[-3:]})")
    manifest = check_session(Path(output), expected)
    expect(events[-1].get("photos") == len(manifest["photos"]), f"{Path(pcap).name}: 'done' photo count differs")
    decoded = names.count("photo")
    expect(decoded == len(manifest["photos"]), f"{Path(pcap).name}: {decoded} photo events for {len(manifest['photos'])} photos")
    rebuild = run_helper(helper, ["--decode-session", output, "--rebuild", "--json-progress"])
    expect(rebuild.returncode == 0, f"{Path(pcap).name}: --decode-session --rebuild failed, {describe(rebuild)}")
    check_session(Path(output), expected)
    return manifest, names.count("chunk")


def command_replay(captures, work, helper):
    expected = json.loads((Path(captures) / "expected.json").read_text(encoding="utf-8"))
    expect(expected, "expected.json lists no recordings")
    for name, counts in expected.items():
        manifest, chunks = replay(helper, Path(captures) / f"{name}.pcap", Path(work) / name, counts)
        clips = sum(photo.get("kind") == "clip-frame" for photo in manifest["photos"])
        print(f"OK   {name}.pcap: {len(manifest['entries'])} entries, {len(manifest['photos'])} photos "
              f"({clips} clip frames), {len(manifest['skipped_slots'])} skipped, {chunks} chunks; rebuilt")


def command_replay_one(pcap, work, helper):
    manifest, chunks = replay(helper, Path(pcap), Path(work))
    print(f"OK   {Path(pcap).name}: {len(manifest['photos'])} photos, {chunks} chunks; rebuilt")


def command_luts(path):
    sys.path.insert(0, str(ROOT))
    import decode_palmclix
    dumped = json.loads(Path(path).read_text(encoding="utf-8"))
    reference = decode_palmclix.lut_dump()
    expect(dumped == reference, "PalmClix.exe --dump-luts differs from decode_palmclix.lut_dump(): "
           + ", ".join(key for key in reference if dumped.get(key) != reference[key])[:300])
    print(f"OK   {len(dumped)} Image Process tables identical to decode_palmclix")


def command_snapshots(folder):
    from PIL import Image
    folder = Path(folder)
    for name in ("main.png", "main_adjusted.png", "main_empty.png", "closeup.png"):
        path = folder / name
        expect(path.is_file(), f"{name} was not rendered")
        if name.startswith("main"):
            with Image.open(path) as image:
                image = image.convert("RGB")
                body = image.getpixel((60, 250))
                expect(image.size == (538, 480) and image.getpixel((3, 3)) == (255, 0, 254)
                       and body[2] > body[0] and body[2] > 90, f"{name}: unexpected size or shape")
    print(f"OK   snapshots in {folder}")


def tcl_tk_licenses():
    """Tcl/Tk's license.terms files, where a Python installation keeps them."""
    base = Path(sys.base_prefix)
    found = sorted((base / "tcl").glob("**/license.terms")) if (base / "tcl").is_dir() else []
    for library in sorted((base / "lib").glob("t[ck]*[0-9]")) if (base / "lib").is_dir() else ():
        found += sorted(library.glob("license.terms"))
    return found


def command_licenses(folder, names=()):
    """tools/collect_licenses.py, as the Mac build runs it (requirements.txt, PyInstaller
    and Python's LICENSE.txt, each in <Name>-<version>/, and the notices of the code in
    this Python), then the Tcl/Tk licence."""
    from importlib import metadata

    sys.path.insert(0, str(ROOT / "tools"))
    import collect_licenses

    folder, names = Path(folder), list(names)
    try:
        metadata.distribution("pyinstaller")
        names.append("pyinstaller")          # its bootloader starts PalmClix.exe and palmclix_backend.exe
    except metadata.PackageNotFoundError:
        print("--   PyInstaller is not installed here, so nothing was built with it")
    try:
        collect_licenses.main([str(folder), "-r", str(ROOT / "requirements.txt"), "--python-notices",
                               str(ROOT / "LICENSES" / "Python-incorporated-software.txt"), *names])
    except SystemExit as exc:
        if exc.code not in (None, 0):
            raise CheckFailed(str(exc.code)) from None
    pythons = sorted(folder.glob("Python-*/LICENSE.txt"))
    expect(pythons, f"tools/collect_licenses.py wrote no Python-*/LICENSE.txt into {folder}")
    terms = tcl_tk_licenses()
    for path in terms:
        destination = folder / "Tcl-Tk" / path.parent.name / path.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
    if terms:
        print("OK   Tcl-Tk: license.terms of " + ", ".join(path.parent.name for path in terms))
    elif "Regents of the University of California" in pythons[0].read_text(encoding="utf-8", errors="replace"):
        print(f"OK   Tcl/Tk: its licence is part of {pythons[0].parent.name}/LICENSE.txt")
    else:
        message = "No Tcl/Tk licence text was found to bundle; NOTICE.md links to it"
        print(("::warning::" if os.environ.get("GITHUB_ACTIONS") == "true" else "--   ") + message)
    print(f"OK   licence files in {folder}")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if len(argv) >= 4 and argv[0] == "replay":
            command_replay(argv[1], argv[2], argv[3:])
        elif len(argv) >= 4 and argv[0] == "replay-one":
            command_replay_one(argv[1], argv[2], argv[3:])
        elif len(argv) == 2 and argv[0] == "luts":
            command_luts(argv[1])
        elif len(argv) == 2 and argv[0] == "snapshots":
            command_snapshots(argv[1])
        elif len(argv) == 2 and argv[0] == "licenses":
            command_licenses(argv[1])
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except CheckFailed as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
