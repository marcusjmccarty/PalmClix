#!/usr/bin/env python3
"""Copy the licence files of the bundled Python runtime and packages into a folder.

    python tools/collect_licenses.py OUTDIR [-r requirements.txt] [NAME ...]

PyInstaller bundles Python and the packages the USB/photo helper imports, but
not their licence files, while their licences (BSD-3-Clause, MIT-CMU,
Apache-2.0, the PSF licence) ask copies in binary form to carry them. For each
installed distribution NAME (and each one requirements.txt names) this copies
its licence, copying and notice files into OUTDIR/<Name>-<version>/, taken
from its .dist-info folder (the licenses/ level dropped) or, when that holds
none, from the package itself. Python's own LICENSE.txt goes to
OUTDIR/Python-<version>/. It fails when a distribution is not installed or
ships no licence file, so a build never goes out without them.
"""
import argparse
import os
import pathlib
import re
import shutil
import sys
from importlib import metadata

LICENSE_FILE = re.compile(r'^(licen[cs]e|copying|notice|authors)([._-].*)?$', re.IGNORECASE)
REQUIREMENT = re.compile(r'\s*([A-Za-z0-9][A-Za-z0-9._-]*)')


def requirement_names(path):
    """Distribution names in a requirements file (version specifiers and comments ignored)."""
    names = []
    for line in pathlib.Path(path).read_text(encoding='utf-8').splitlines():
        match = REQUIREMENT.match(line.split('#', 1)[0])
        if match:
            names.append(match.group(1))
    return names


def distribution_licenses(name):
    """(distribution, [(relative path, file)]) for an installed distribution."""
    try:
        distribution = metadata.distribution(name)
    except metadata.PackageNotFoundError:
        raise SystemExit(f'{name} is not installed, so its licence files cannot be bundled.')
    in_metadata, in_package = [], []
    for item in distribution.files or ():
        parts = item.parts
        # Every file a wheel puts in .dist-info/licenses/ (PEP 639), whatever its name:
        # NumPy's dragon4_LICENSE.txt, for example.
        in_licenses = parts[0].endswith('.dist-info') and parts[1:2] == ('licenses',) and len(parts) > 2
        if not (in_licenses or LICENSE_FILE.match(item.name)) or item.name.endswith(('.py', '.pyc')):
            continue
        path = pathlib.Path(item.locate())
        if not path.is_file():
            continue
        if parts[0].endswith('.dist-info'):
            relative = parts[2:] if in_licenses else parts[1:]
            in_metadata.append((pathlib.PurePosixPath(*relative), path))
        elif len(parts) <= 2:
            in_package.append((pathlib.PurePosixPath(*parts), path))
    files = sorted(in_metadata or in_package)
    if not files:
        raise SystemExit(f'{name} {distribution.version} ships no licence file to bundle.')
    return distribution, files


def python_license():
    """Python's LICENSE.txt: in the installation folder on Windows, beside os.py elsewhere."""
    for candidate in (pathlib.Path(sys.base_prefix) / 'LICENSE.txt',
                      pathlib.Path(os.__file__).resolve().parent / 'LICENSE.txt'):
        if candidate.is_file():
            return candidate
    raise SystemExit(f"Python's LICENSE.txt was not found under {sys.base_prefix}.")


def copy(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    os.chmod(destination, 0o644)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('outdir', type=pathlib.Path, help='folder to create (it must not hold files yet)')
    parser.add_argument('names', nargs='*', metavar='NAME', help='installed distribution names')
    parser.add_argument('-r', '--requirements', type=pathlib.Path, action='append', default=[],
                        help='also take the distribution names from this requirements file')
    args = parser.parse_intermixed_args(argv)   # names may come after -r on every Python 3
    names = []
    for path in args.requirements:
        names += requirement_names(path)
    names += args.names
    if args.outdir.exists() and any(args.outdir.iterdir()):
        raise SystemExit(f'{args.outdir} already holds files; give a new or empty folder.')
    done = set()
    for name in names:
        distribution, files = distribution_licenses(name)
        folder = f"{distribution.metadata['Name']}-{distribution.version}"
        if folder in done:
            continue
        done.add(folder)
        for relative, path in files:
            copy(path, args.outdir / folder / relative)
        print(f'  {folder}: ' + ', '.join(str(relative) for relative, _ in files[:3])
              + (f' and {len(files) - 3} more' if len(files) > 3 else ''))
    version = '.'.join(str(part) for part in sys.version_info[:3])
    copy(python_license(), args.outdir / f'Python-{version}' / 'LICENSE.txt')
    print(f'  Python-{version}: LICENSE.txt')
    return 0


if __name__ == '__main__':
    sys.exit(main())
