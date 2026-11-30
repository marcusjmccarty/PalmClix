#!/usr/bin/env python3
"""Copy the licence files of the bundled Python runtime and packages into a folder.

    python tools/collect_licenses.py OUTDIR [-r requirements.txt] [--python-notices FILE] [NAME ...]

PyInstaller bundles Python and the packages the USB/photo helper imports, but
not their licence files, while their licences (BSD-3-Clause, MIT-CMU,
Apache-2.0, the PSF licence) ask copies in binary form to carry them. For each
installed distribution NAME (and each one requirements.txt names) this copies
its licence, copying and notice files into OUTDIR/<Name>-<version>/, taken
from its .dist-info folder (the licenses/ level dropped) or, when that holds
none, from the package itself. Python's own LICENSE.txt goes to
OUTDIR/Python-<version>/. It fails when a distribution is not installed or
ships no licence file, so a build never goes out without them.

--python-notices FILE (LICENSES/Python-incorporated-software.txt) also checks
that FILE has a part for this Python: the notices of the code Python
incorporates, from Doc/license.rst at the CPython release tag the part names.
A part from another release of the same minor version gives a warning. When
no part covers the minor version, which may incorporate other code, a CI build
(CI is set: the builds that are published) stops and any other build warns.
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
NOTICE_TAG = re.compile(r"CPython's v(\d+)\.(\d+)\.(\d+) tag")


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


def python_notice_tags(text):
    """The CPython release tags, as (major, minor, micro), that the parts of a notices file
    name as the source of their Doc/license.rst section."""
    return [tuple(int(number) for number in match.groups()) for match in NOTICE_TAG.finditer(text)]


def python_notices_status(version, text):
    """('same', tag) when a part of the notices comes from release `version` (major, minor,
    micro), ('other release', tag) when one comes from another release of its minor
    version, ('missing', None) when no part covers that minor version."""
    version = tuple(version[:3])
    tags = python_notice_tags(text)
    if version in tags:
        return 'same', version
    return next((('other release', tag) for tag in tags if tag[:2] == version[:2]), ('missing', None))


def dotted(numbers):
    return '.'.join(str(number) for number in numbers)


def report(level, message):
    """A warning or an error; on GitHub Actions an annotation, which everyone can read
    (the log needs a signed-in account)."""
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        print(f'::{level} title=Python notices::{message}', flush=True)
    else:
        print(f'  {level.capitalize()}: {message}', flush=True)


def check_python_notices(path, version):
    """Report on the part of the notices file for the bundled Python `version`, and stop
    a CI build (SystemExit) when no part covers its minor version."""
    path = pathlib.Path(path)
    if not path.is_file():
        raise SystemExit(f'{path} is missing: the apps must ship the notices of the code Python incorporates.')
    text = path.read_text(encoding='utf-8')
    status, tag = python_notices_status(version, text)
    bundled = dotted(version[:3])
    if status == 'same':
        print(f'  {path.name}: the notices of Python {bundled}')
    elif status == 'other release':
        report('warning', f'{path.name} has the notices of Python {dotted(tag[:2])} from the v{dotted(tag)} tag, '
                          f'and this build bundles Python {bundled}: update that part if the section of '
                          f'Doc/license.rst differs at the v{bundled} tag.')
    else:
        held = ' and '.join(dotted(tag) for tag in python_notice_tags(text))
        message = (f'{path.name} has no notices for Python {dotted(version[:2])}, and this build bundles Python '
                   f'{bundled}' + (f' (the file has those of {held})' if held else '') + '. Add the section '
                   f'"Licenses and Acknowledgements for Incorporated Software" of Doc/license.rst at CPython\'s '
                   f'v{bundled} tag as a new part, or build with a Python it covers.')
        if os.environ.get('CI'):
            report('error', message)
            raise SystemExit(message)
        report('warning', message + ' A CI build stops here.')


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
    parser.add_argument('--python-notices', type=pathlib.Path, metavar='FILE',
                        help='check that FILE (LICENSES/Python-incorporated-software.txt) has the notices of '
                             "this Python's incorporated code; in CI a minor version without them stops the build")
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
    if args.python_notices:
        check_python_notices(args.python_notices, sys.version_info[:3])
    return 0


if __name__ == '__main__':
    sys.exit(main())
