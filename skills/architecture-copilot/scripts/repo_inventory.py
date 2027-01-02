#!/usr/bin/env python3
"""Produce a read-only, evidence-oriented inventory of a repository.

The inventory intentionally relies on file and directory names instead of
executing project code.  It is therefore safe to use as the reconnaissance
step of an architecture review.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import posixpath
import re
import stat
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

JSONDict = dict[str, Any]

IGNORED_DIRECTORY_NAMES: set[str] = {
    ".cache",
    ".docusaurus",
    ".expo",
    ".git",
    ".gradle",
    ".jekyll-cache",
    ".mypy_cache",
    ".next",
    ".nuxt",
    ".parcel-cache",
    ".playwright-cli",
    ".pytest_cache",
    ".ruff_cache",
    ".serverless",
    ".svelte-kit",
    ".turbo",
    ".venv",
    ".yardoc",
    "__pycache__",
    "build",
    "cmakefiles",
    "coverage",
    "dist",
    "htmlcov",
    "node_modules",
    "out",
    "target",
    "vendor",
}

PYTHON_VIRTUALENV_MARKER = "pyvenv.cfg"

# The locations `buildkite-agent pipeline upload` looks in when no file is given.
BUILDKITE_DEFAULT_PIPELINE_PATHS: set[tuple[str, ...]] = {
    (*directory, stem + suffix)
    for directory, stem in (((), "buildkite"), ((".buildkite",), "pipeline"), (("buildkite",), "pipeline"))
    for suffix in (".yml", ".yaml", ".json")
}

LANGUAGE_EXTENSIONS: Mapping[str, str] = {
    ".adoc": "AsciiDoc",
    ".asciidoc": "AsciiDoc",
    ".astro": "Astro",
    ".bash": "Shell",
    ".bicep": "Bicep",
    ".c": "C",
    ".cc": "C++",
    ".cjs": "JavaScript",
    ".clj": "Clojure",
    ".cljs": "Clojure",
    ".cpp": "C++",
    ".cr": "Crystal",
    ".cs": "C#",
    ".cshtml": "Razor",
    ".css": "CSS",
    ".cts": "TypeScript",
    ".cu": "CUDA",
    ".cuh": "CUDA",
    ".cxx": "C++",
    ".dart": "Dart",
    ".eex": "Elixir",
    ".ejs": "EJS",
    ".el": "Emacs Lisp",
    ".elm": "Elm",
    ".erb": "ERB",
    ".erl": "Erlang",
    ".ex": "Elixir",
    ".exs": "Elixir",
    ".f03": "Fortran",
    ".f08": "Fortran",
    ".f90": "Fortran",
    ".f95": "Fortran",
    ".fish": "Shell",
    ".fs": "F#",
    ".fsi": "F#",
    ".fsx": "F#",
    ".gleam": "Gleam",
    ".go": "Go",
    ".gql": "GraphQL",
    ".gqls": "GraphQL",
    ".gradle": "Groovy",
    ".graphql": "GraphQL",
    ".graphqls": "GraphQL",
    ".groovy": "Groovy",
    ".gsh": "Groovy",
    ".gvy": "Groovy",
    ".gy": "Groovy",
    ".h": "C/C++ Header",
    ".haml": "Haml",
    ".handlebars": "Handlebars",
    ".hbs": "Handlebars",
    ".hcl": "HCL",
    ".heex": "Elixir",
    ".hh": "C/C++ Header",
    ".hpp": "C/C++ Header",
    ".hxx": "C/C++ Header",
    ".hrl": "Erlang",
    ".hs": "Haskell",
    ".htm": "HTML",
    ".html": "HTML",
    ".java": "Java",
    ".jl": "Julia",
    ".js": "JavaScript",
    ".json": "JSON",
    ".jsonc": "JSONC",
    ".jsonl": "JSON Lines",
    ".jsx": "JavaScript",
    ".ksh": "Shell",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".lean": "Lean",
    ".less": "Less",
    ".lhs": "Haskell",
    ".lua": "Lua",
    ".markdown": "Markdown",
    ".md": "Markdown",
    ".mjs": "JavaScript",
    ".ml": "OCaml",
    ".mli": "OCaml",
    ".mlir": "MLIR",
    ".mm": "Objective-C++",
    ".m": "Objective-C",
    ".mts": "TypeScript",
    ".ndjson": "JSON Lines",
    ".nix": "Nix",
    ".njk": "Nunjucks",
    ".odin": "Odin",
    ".php": "PHP",
    ".pl": "Perl",
    ".pm": "Perl",
    ".proto": "Protocol Buffers",
    ".ps1": "PowerShell",
    ".psm1": "PowerShell",
    ".pug": "Pug",
    ".pu": "PlantUML",
    ".puml": "PlantUML",
    ".pxd": "Cython",
    ".pxi": "Cython",
    ".py": "Python",
    ".pyi": "Python",
    ".pyx": "Cython",
    ".r": "R",
    ".razor": "Razor",
    ".rb": "Ruby",
    ".rs": "Rust",
    ".rst": "reStructuredText",
    ".sass": "Sass",
    ".scala": "Scala",
    ".scss": "SCSS",
    ".sh": "Shell",
    ".sol": "Solidity",
    ".sql": "SQL",
    ".styl": "Stylus",
    ".svelte": "Svelte",
    ".swift": "Swift",
    ".tf": "Terraform",
    ".thrift": "Thrift",
    ".toml": "TOML",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".twig": "Twig",
    ".typ": "Typst",
    ".vb": "Visual Basic",
    ".vhdl": "VHDL",
    ".vue": "Vue",
    ".xml": "XML",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".zig": "Zig",
    ".zsh": "Shell",
}

MANIFEST_FILES: Mapping[str, str] = {
    "build.gradle": "Gradle",
    "build.gradle.kts": "Gradle",
    "build.sbt": "sbt",
    "build.zig.zon": "Zig",
    "cargo.toml": "Rust",
    "cmakelists.txt": "C/C++",
    "composer.json": "PHP",
    "buf.yaml": "Buf",
    "conanfile.py": "Conan",
    "conanfile.txt": "Conan",
    "deno.json": "Deno",
    "deno.jsonc": "Deno",
    "deps.edn": "Clojure",
    "directory.packages.props": ".NET",
    "dotnet-tools.json": ".NET",
    "dune-project": "Dune",
    "elm.json": "Elm",
    "environment.yml": "Python",
    "environment.yaml": "Python",
    "flake.nix": "Nix",
    "gemfile": "Ruby",
    "gems.rb": "Ruby",
    "go.mod": "Go",
    "go.work": "Go",
    "meson.build": "Meson",
    "mix.exs": "Elixir",
    "module.bazel": "Bazel",
    "package.json": "Node.js",
    "package.swift": "Swift",
    "xmake.lua": "Xmake",
    "packages.config": ".NET",
    "pipfile": "Python",
    "pnpm-workspace.yaml": "pnpm",
    "podfile": "CocoaPods",
    "pom.xml": "Maven",
    "project.clj": "Clojure",
    "pubspec.yaml": "Dart",
    "pyproject.toml": "Python",
    "settings.gradle": "Gradle",
    "settings.gradle.kts": "Gradle",
    "setup.cfg": "Python",
    "setup.py": "Python",
    "shard.yml": "Crystal Shards",
    "vcpkg.json": "vcpkg",
}

LOCK_FILES: Mapping[str, str] = {
    ".terraform.lock.hcl": "Terraform",
    "bun.lock": "Bun",
    "bun.lockb": "Bun",
    "cargo.lock": "Rust",
    "composer.lock": "PHP",
    "conda-lock.yml": "Conda",
    "buf.lock": "Buf",
    "conan.lock": "Conan",
    "deno.lock": "Deno",
    "flake.lock": "Nix",
    "gemfile.lock": "Ruby",
    "gems.locked": "Ruby",
    "go.sum": "Go",
    "go.work.sum": "Go",
    "gradle.lockfile": "Gradle",
    "mix.lock": "Elixir",
    "module.bazel.lock": "Bazel",
    "nimble.lock": "Nimble",
    "npm-shrinkwrap.json": "npm",
    "package-lock.json": "npm",
    "package.resolved": "Swift",
    "packages.lock.json": ".NET",
    "pipfile.lock": "Python",
    "pnpm-lock.yaml": "pnpm",
    "podfile.lock": "CocoaPods",
    "poetry.lock": "Python",
    "pubspec.lock": "Dart",
    "pylock.toml": "Python",
    "renv.lock": "R",
    "shard.lock": "Crystal Shards",
    "stack.yaml.lock": "Haskell Stack",
    "uv.lock": "Python",
    "yarn.lock": "Yarn",
}

ENTRY_FILE_REASONS: Mapping[str, str] = {
    "__main__.py": "Python module entry point",
    "app.js": "common application entry filename",
    "app.py": "common application entry filename",
    "app.ts": "common application entry filename",
    "asgi.py": "ASGI application entry point",
    "cli.py": "command-line entry filename",
    "index.html": "web application document entry",
    "index.js": "common JavaScript entry filename",
    "index.ts": "common TypeScript entry filename",
    "main.cjs": "common JavaScript entry filename",
    "main.cts": "common TypeScript entry filename",
    "main.go": "Go executable entry filename",
    "main.java": "Java application entry filename",
    "main.js": "common JavaScript entry filename",
    "main.jsx": "common React entry filename",
    "main.mjs": "common JavaScript entry filename",
    "main.mts": "common TypeScript entry filename",
    "main.py": "common Python entry filename",
    "main.rs": "Rust executable entry filename",
    "main.ts": "common TypeScript entry filename",
    "main.tsx": "common React entry filename",
    "manage.py": "framework management entry point",
    "program.cs": ".NET application entry filename",
    "program.fs": ".NET application entry filename",
    "server.cjs": "common server entry filename",
    "server.cts": "common server entry filename",
    "server.js": "common server entry filename",
    "server.mjs": "common server entry filename",
    "server.mts": "common server entry filename",
    "server.py": "common server entry filename",
    "server.ts": "common server entry filename",
    "wsgi.py": "WSGI application entry point",
}

INDEX_ENTRY_PARENTS: set[str] = {
    ".",
    "app",
    "client",
    "frontend",
    "public",
    "server",
    "src",
    "web",
}

DATA_DIRECTORY_NAMES: set[str] = {
    "alembic",
    "data",
    "database",
    "db",
    "fixtures",
    "migration",
    "migrations",
    "prisma",
    "schema",
    "schemas",
    "seed",
    "seeds",
}

DATA_FILE_NAMES: Mapping[str, str] = {
    "alembic.ini": "Alembic migration configuration",
    "database.yml": "database configuration",
    "database.yaml": "database configuration",
    "drizzle.config.js": "Drizzle schema/migration configuration",
    "drizzle.config.ts": "Drizzle schema/migration configuration",
    "knexfile.js": "Knex migration configuration",
    "knexfile.ts": "Knex migration configuration",
    "schema.prisma": "Prisma data schema",
    "schema.sql": "SQL data schema",
}

TEST_DIRECTORY_NAMES: set[str] = {
    "__tests__",
    "e2e",
    "integration",
    "spec",
    "specs",
    "test",
    "tests",
}

TEST_CONFIG_NAMES: set[str] = {
    ".mocharc.cjs",
    ".mocharc.js",
    ".mocharc.json",
    ".mocharc.jsonc",
    ".mocharc.mjs",
    ".mocharc.yaml",
    ".mocharc.yml",
    ".pytest.ini",
    ".pytest.toml",
    "codeception.dist.yml",
    "codeception.yml",
    "conftest.py",
    "cypress.config.cjs",
    "cypress.config.cts",
    "cypress.config.js",
    "cypress.config.mjs",
    "cypress.config.mts",
    "cypress.config.ts",
    "jest.config.cjs",
    "jest.config.cts",
    "jest.config.js",
    "jest.config.json",
    "jest.config.mjs",
    "jest.config.mts",
    "jest.config.ts",
    "karma.conf.coffee",
    "karma.conf.js",
    "karma.conf.ts",
    "phpunit.xml",
    "phpunit.xml.dist",
    "playwright.config.cjs",
    "playwright.config.cts",
    "playwright.config.js",
    "playwright.config.mjs",
    "playwright.config.mts",
    "playwright.config.ts",
    "pytest.ini",
    "pytest.toml",
    "tox.ini",
    "vitest.config.cjs",
    "vitest.config.cts",
    "vitest.config.js",
    "vitest.config.mjs",
    "vitest.config.mts",
    "vitest.config.ts",
}

DOCUMENTATION_DIRECTORY_NAMES: set[str] = {
    "adr",
    "adrs",
    "architecture",
    "doc",
    "docs",
    "documentation",
}

DOCUMENTATION_FILE_PREFIXES: tuple[str, ...] = (
    "agents",
    "architecture",
    "changelog",
    "contributing",
    "design",
    "readme",
    "security",
    "skill",
)
STANDALONE_DOCUMENT_NAMES: set[str] = {"changelog", "contributing", "readme"}
DOCUMENTATION_MARKUP_SUFFIXES: set[str] = {".adoc", ".md", ".rst"}
# These formats can also be documentation when the filename identifies its purpose.
NAMED_DOCUMENT_SUFFIXES = DOCUMENTATION_MARKUP_SUFFIXES | {
    ".asciidoc", ".markdown", ".mdc", ".mdx", ".org", ".pdf", ".qmd", ".rdoc", ".rmd", ".textile", ".txt",
}


@dataclass(frozen=True)
class RepositoryScan:
    """Filesystem paths discovered without crossing ignored directories."""

    root: Path
    files: tuple[Path, ...]
    directories: tuple[Path, ...]
    ignored_directories: tuple[str, ...]
    unreadable_directories: tuple[str, ...] = ()


def _sort_key(value: str) -> tuple[str, str]:
    return value.casefold(), value


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _is_link(path: Path) -> bool:
    """Windows directory junctions can redirect a walk just like symlinks."""
    if path.is_symlink():
        return True
    if hasattr(os.path, "isjunction"):
        return os.path.isjunction(path)
    # Python before 3.12 exposes junctions only via the Windows reparse tag.
    if os.name != "nt":
        return False
    try:
        return path.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    except FileNotFoundError:
        return False


def _is_python_virtualenv(directory: Path) -> bool:
    marker = directory / PYTHON_VIRTUALENV_MARKER
    try:
        return not marker.is_symlink() and marker.is_file()
    except OSError:
        return False


def scan_repository(root: str | Path) -> RepositoryScan:
    """Walk *root* without following symlinks or entering generated trees.

    Raises ``ValueError`` when the root itself cannot be listed. A nested directory
    that cannot be listed is skipped and recorded in ``unreadable_directories``.
    """

    root_path = Path(root).expanduser().resolve()
    if not root_path.exists():
        raise ValueError(f"repository root does not exist: {root_path}")
    if not root_path.is_dir():
        raise ValueError(f"repository root is not a directory: {root_path}")

    files: list[Path] = []
    directories: list[Path] = []
    ignored: set[str] = set()
    unreadable: set[str] = set()

    def record_walk_error(error: OSError) -> None:
        # An error that names no path cannot be placed, so it counts as the root's.
        failed_path = Path(error.filename) if error.filename else root_path
        if failed_path == root_path or not failed_path.is_relative_to(root_path):
            raise ValueError(
                f"cannot list repository root: {root_path} ({error.strerror or error})"
            ) from error
        unreadable.add(_relative(failed_path, root_path))

    for current, dirnames, filenames in os.walk(
        str(root_path), topdown=True, onerror=record_walk_error, followlinks=False
    ):
        current_path = Path(current)
        if current_path != root_path:
            directories.append(current_path)
        kept_directories: list[str] = []

        for name in sorted(dirnames, key=_sort_key):
            candidate = current_path / name
            relative = _relative(candidate, root_path)
            try:
                if _is_link(candidate):
                    continue
            except OSError:
                unreadable.add(relative)
                continue
            if (
                name.casefold() in IGNORED_DIRECTORY_NAMES
                or (
                    name == "cache"
                    and current_path != root_path
                    and current_path.name == ".vitepress"
                )
                or (
                    name == "tmp"
                    and current_path != root_path
                    and current_path.name == ".wrangler"
                )
                or _is_python_virtualenv(candidate)
            ):
                ignored.add(relative)
                continue
            kept_directories.append(name)

        dirnames[:] = kept_directories

        for name in sorted(filenames, key=_sort_key):
            candidate = current_path / name
            if name.casefold() == ".git":
                continue
            try:
                if not candidate.is_symlink() and candidate.is_file():
                    files.append(candidate)
            except OSError:
                continue

    return RepositoryScan(
        root=root_path,
        files=tuple(sorted(files, key=lambda path: _sort_key(_relative(path, root_path)))),
        directories=tuple(
            sorted(directories, key=lambda path: _sort_key(_relative(path, root_path)))
        ),
        ignored_directories=tuple(sorted(ignored, key=_sort_key)),
        unreadable_directories=tuple(sorted(unreadable, key=_sort_key)),
    )


def _safe_size(path: Path) -> int:
    try:
        return path.lstat().st_size
    except OSError:
        return 0


def _top_level_structure(scan: RepositoryScan) -> list[JSONDict]:
    file_counts: Counter[str] = Counter()
    byte_counts: Counter[str] = Counter()
    for path in scan.files:
        relative = path.relative_to(scan.root)
        top_name = relative.parts[0]
        file_counts[top_name] += 1
        byte_counts[top_name] += _safe_size(path)

    entries: list[JSONDict] = []
    try:
        children = {child.name for child in scan.root.iterdir()}
    except OSError:
        children = set()
    # Preserve counts even if a file disappears between the walk and reporting.
    children.update(file_counts)
    ignored_top_level = set(scan.ignored_directories)
    for name in sorted(children, key=_sort_key):
        child = scan.root / name
        try:
            if _is_link(child):
                kind = "symlink"
            elif child.is_dir():
                if name not in file_counts and (
                    name.casefold() in IGNORED_DIRECTORY_NAMES or name in ignored_top_level
                ):
                    continue
                kind = "directory"
            elif child.is_file():
                if name.casefold() == ".git":
                    continue
                kind = "file"
            else:
                kind = "other"
        except OSError:
            kind = "other"
        entries.append(
            {
                "path": name,
                "type": kind,
                "files": file_counts[name],
                "bytes": byte_counts[name],
            }
        )
    return entries


def _is_dockerfile_path(name: str, suffix: str) -> bool:
    return (
        name in {"dockerfile", "containerfile"}
        or (name.startswith("dockerfile.") and suffix != ".dockerignore")
        # A named build file such as build.Dockerfile; a bare .Dockerfile has no name.
        or (name.endswith(".dockerfile") and name != ".dockerfile")
    )


def _language_for_path(path: Path) -> str | None:
    name = path.name.casefold()
    suffix = path.suffix.casefold()
    if name in {"makefile", "gnumakefile"} or (
        name.startswith("makefile.") and suffix not in DOCUMENTATION_MARKUP_SUFFIXES
    ):
        return "Makefile"
    if _is_dockerfile_path(name, suffix):
        return "Dockerfile"
    if name == ".terraform.lock.hcl":
        return None
    if name in {"justfile", ".justfile"}:
        return "Just"
    if name == "rakefile" or (suffix == ".rake" and name != ".rake"):
        return "Ruby"
    return LANGUAGE_EXTENSIONS.get(suffix)


def _language_distribution(scan: RepositoryScan) -> list[JSONDict]:
    file_counts: Counter[str] = Counter()
    byte_counts: Counter[str] = Counter()

    for path in scan.files:
        language = _language_for_path(path)
        if language is None:
            continue
        file_counts[language] += 1
        byte_counts[language] += _safe_size(path)

    total = sum(file_counts.values())
    distribution = [
        {
            "language": language,
            "files": count,
            "bytes": byte_counts[language],
            "share_percent": round((count / total) * 100, 1) if total else 0.0,
        }
        for language, count in file_counts.items()
    ]
    return sorted(
        distribution,
        key=lambda item: (-item["files"], -item["bytes"], _sort_key(item["language"])),
    )


# requirements, optionally followed by digits (requirements3.txt), then an
# optional -, _ or . separated qualifier; rejects names like RequirementsReview.
_PYTHON_REQUIREMENTS_NAME = re.compile(r"^requirements\d*(?:[-_.].*)?\.(?:in|txt)$")
# PEP 751 named lockfiles: pylock.<identifier>.toml, nonempty dot-free identifier.
_PYTHON_PYLOCK_NAME = re.compile(r"^pylock\.[^.]+\.toml\Z")


def _is_gradle_version_catalog(relative_path: str) -> bool:
    """The default Gradle version catalog: gradle/libs.versions.toml in a build.

    The path is relative to the repository root, so the name of the directory
    the repository is checked out into cannot supply the ``gradle`` part.
    """
    parts = relative_path.split("/")
    return (
        len(parts) >= 2
        and parts[-1].casefold() == "libs.versions.toml"
        and parts[-2].casefold() == "gradle"
    )


def _manifest_kind(path: Path, relative_path: str) -> tuple[str, str] | None:
    name = path.name.casefold()
    if name in MANIFEST_FILES:
        return "manifest", MANIFEST_FILES[name]
    if name in LOCK_FILES:
        return "lockfile", LOCK_FILES[name]
    if _PYTHON_PYLOCK_NAME.match(name):
        return "lockfile", "Python"
    if _PYTHON_REQUIREMENTS_NAME.match(name):
        return "manifest", "Python"
    if _is_gradle_version_catalog(relative_path):
        return "manifest", "Gradle"
    suffix = path.suffix.casefold()
    if suffix == ".nimble" and name != ".nimble":
        return "manifest", "Nimble"
    if suffix == ".cabal":
        return "manifest", "Haskell Cabal"
    if suffix == ".rockspec":
        return "manifest", "LuaRocks"
    if suffix in {".csproj", ".fsproj", ".sln", ".slnx", ".vbproj"}:
        return "manifest", ".NET"
    return None


def _dependency_evidence(scan: RepositoryScan) -> tuple[list[JSONDict], list[JSONDict]]:
    manifests: list[JSONDict] = []
    lockfiles: list[JSONDict] = []
    for path in scan.files:
        relative_path = _relative(path, scan.root)
        kind = _manifest_kind(path, relative_path)
        if kind is None:
            continue
        item = {"path": relative_path, "ecosystem": kind[1]}
        if kind[0] == "manifest":
            manifests.append(item)
        else:
            lockfiles.append(item)
    return manifests, lockfiles


def _normalise_manifest_target(manifest_path: str, target: str) -> str | None:
    target = target.strip().replace("\\", "/")
    if not target or target.startswith("/") or re.match(r"^[a-zA-Z]:", target):
        return None
    parent = posixpath.dirname(manifest_path)
    normalised = posixpath.normpath(posixpath.join(parent, target))
    if normalised == ".." or normalised.startswith("../"):
        return None
    # Preserve an explicit directory target, which normpath would erase.
    if normalised != "." and posixpath.basename(target) in ("", ".", ".."):
        return normalised + "/"
    return normalised


MAX_MANIFEST_BYTES = 1_000_000


def _read_manifest(path: Path, root: Path) -> bytes:
    """Open regular files only. Bound the read even if the file grows after stat."""
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_MANIFEST_BYTES:
        raise ValueError("invalid manifest type or size")

    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with ExitStack() as stack:
        if hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY") and os.open in os.supports_dir_fd:
            # Anchor each lookup to an open directory so even a replaced parent
            # cannot redirect the read through a symlink.
            parent = None
            for part in (root, *path.relative_to(root).parts[:-1]):
                parent = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                stack.callback(os.close, parent)
            fd = os.open(path.name, flags | os.O_NOFOLLOW, dir_fd=parent)
        else:
            # Platforms without openat: reject resolved links and check identity
            # again on the opened descriptor before reading any content.
            if path.resolve(strict=True) != path:
                raise ValueError("manifest path contains a link")
            fd = os.open(path, flags)
        stack.callback(os.close, fd)
        current = os.fstat(fd)
        if (
            not stat.S_ISREG(current.st_mode)
            or current.st_size > MAX_MANIFEST_BYTES
            or not os.path.samestat(before, current)
        ):
            raise ValueError("manifest changed during scan")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(MAX_MANIFEST_BYTES + 1)
        if len(data) > MAX_MANIFEST_BYTES:
            raise ValueError("manifest exceeded size limit while reading")
        return data


def _package_entry_targets(
    path: Path, scan: RepositoryScan, existing: set[str] | None = None
) -> Iterable[tuple[str, str]]:
    """Yield existing files referenced by simple package.json entry fields."""

    try:
        payload = json.loads(_read_manifest(path, scan.root).decode("utf-8-sig"))
    except (OSError, ValueError, RuntimeError):
        return []
    if not isinstance(payload, dict):
        return []

    raw_targets: list[tuple[str, str]] = []
    for field in ("main", "module"):
        value = payload.get(field)
        if isinstance(value, str):
            raw_targets.append((field, value))

    exports_value = payload.get("exports")
    if isinstance(exports_value, str):
        raw_targets.append(("exports", exports_value))
    elif isinstance(exports_value, dict) and all(
        isinstance(key, str) and key.startswith(".") for key in exports_value
    ):
        root_export = exports_value.get(".")
        if isinstance(root_export, str):
            raw_targets.append(("exports", root_export))

    bin_value = payload.get("bin")
    if isinstance(bin_value, str):
        raw_targets.append(("bin", bin_value))
    elif isinstance(bin_value, dict):
        for value in bin_value.values():
            if isinstance(value, str):
                raw_targets.append(("bin", value))

    manifest_relative = _relative(path, scan.root)
    if existing is None:
        existing = {_relative(candidate, scan.root) for candidate in scan.files}
    fields_by_candidate: dict[str, list[str]] = {}
    for field, raw_target in raw_targets:
        target = _normalise_manifest_target(manifest_relative, raw_target)
        if target is None:
            continue
        if field in ("exports", "bin"):
            candidates = (target,)
        elif target == "." or target.endswith("/"):
            # Explicit directory targets must not resolve to a sibling file.
            directory = "" if target == "." else target
            candidates = (posixpath.join(directory, "index.js"), posixpath.join(directory, "index.ts"))
        else:
            candidates = (
                target,
                target + ".js",
                target + ".ts",
                posixpath.join(target, "index.js"),
                posixpath.join(target, "index.ts"),
            )
        for candidate in candidates:
            if candidate in existing:
                fields = fields_by_candidate.setdefault(candidate, [])
                if field not in fields:
                    fields.append(field)
                break

    results: list[tuple[str, str]] = []
    for candidate, fields in fields_by_candidate.items():
        if len(fields) == 1:
            reason = f"referenced by {fields[0]} field in {manifest_relative}"
        elif len(fields) == 2:
            reason = f"referenced by {fields[0]} and {fields[1]} fields in {manifest_relative}"
        else:
            leading = ", ".join(fields[:-1])
            reason = f"referenced by {leading}, and {fields[-1]} fields in {manifest_relative}"
        results.append((candidate, reason))
    return results


def _entry_candidates(scan: RepositoryScan) -> list[JSONDict]:
    candidates: dict[str, tuple[int, str]] = {}
    existing: set[str] | None = None
    dart_roots = {path.parent for path in scan.files if path.name.casefold() == "pubspec.yaml"}
    has_root_cargo = any(
        path.name.casefold() == "cargo.toml" and path.parent == scan.root for path in scan.files
    )

    def add(path: str, score: int, reason: str) -> None:
        current = candidates.get(path)
        if current is None or score > current[0]:
            candidates[path] = (score, reason)

    for path in scan.files:
        relative = _relative(path, scan.root)
        name = path.name.casefold()
        reason = ENTRY_FILE_REASONS.get(name)
        relative_parts = tuple(part.casefold() for part in path.relative_to(scan.root).parts)
        if relative_parts[-3:] == ("src", "routes", "+page.svelte") or relative_parts[-2:] in {
            ("app", "page.js"),
            ("app", "page.jsx"),
            ("app", "page.tsx"),
            ("pages", "index.js"),
            ("pages", "index.jsx"),
            ("pages", "index.tsx"),
        }:
            add(relative, 85, "framework web route entry")
        elif reason is not None:
            parent_name = path.parent.name.casefold() if path.parent != scan.root else "."
            if not (name.startswith("index.") and parent_name not in INDEX_ENTRY_PARENTS):
                score = 90 if name in {"__main__.py", "manage.py", "wsgi.py", "asgi.py"} else 70
                add(relative, score, reason)

        if len(relative_parts) >= 2 and relative_parts[0] == "bin":
            add(relative, 75, "file in top-level bin directory")
        if name == "main.go" and "cmd" in relative_parts:
            add(relative, 85, "Go command entry under cmd directory")
        if relative_parts[-2:] == ("lib", "main.dart") and path.parent.parent in dart_roots:
            add(relative, 85, "conventional Dart/Flutter lib/main.dart alongside pubspec.yaml")
        if relative_parts == ("src", "main.rs"):
            add(relative, 85, "Rust binary entry at src/main.rs")
        if has_root_cargo and relative_parts[:2] == ("src", "bin") and (
            (len(relative_parts) == 3 and path.suffix.casefold() == ".rs")
            or (len(relative_parts) == 4 and name == "main.rs")
        ):
            add(relative, 85, "conventional Cargo binary layout under src/bin")

        if name == "package.json":
            if existing is None:
                existing = {_relative(candidate, scan.root) for candidate in scan.files}
            for target, package_reason in _package_entry_targets(path, scan, existing):
                add(target, 100, package_reason)

    return [
        {"path": path, "evidence": score_and_reason[1]}
        for path, score_and_reason in sorted(
            candidates.items(), key=lambda item: (-item[1][0], _sort_key(item[0]))
        )
    ]


def _data_and_migrations(scan: RepositoryScan) -> list[JSONDict]:
    evidence: dict[str, JSONDict] = {}

    for path in scan.directories:
        if path.name.casefold() in DATA_DIRECTORY_NAMES:
            relative = _relative(path, scan.root)
            evidence[relative] = {
                "path": relative,
                "type": "directory",
                "evidence": "data, schema, seed, or migration directory name",
            }

    for path in scan.files:
        relative = _relative(path, scan.root)
        name = path.name.casefold()
        reason = DATA_FILE_NAMES.get(name)
        if reason is None and path.suffix.casefold() in {".db", ".dbml", ".duckdb", ".prisma", ".sql", ".sqlite", ".sqlite3"}:
            reason = "database, schema, or migration file extension"
        if reason is not None:
            evidence[relative] = {"path": relative, "type": "file", "evidence": reason}

    return [evidence[path] for path in sorted(evidence, key=_sort_key)]


def _deployment_and_ci(scan: RepositoryScan) -> list[JSONDict]:
    evidence: dict[str, JSONDict] = {}
    infrastructure_directories = {
        "charts",
        "deploy",
        "deployment",
        "helm",
        "infra",
        "infrastructure",
        "k8s",
        "kubernetes",
        "terraform",
    }

    for path in scan.directories:
        if path.name.casefold() in infrastructure_directories:
            relative = _relative(path, scan.root)
            evidence[relative] = {
                "path": relative,
                "category": "deployment",
                "evidence": "infrastructure or deployment directory name",
            }

    for path in scan.files:
        relative = _relative(path, scan.root)
        parts = tuple(part.casefold() for part in path.relative_to(scan.root).parts)
        name = path.name.casefold()
        suffix = path.suffix.casefold()
        item: JSONDict | None = None

        if (
            len(parts) == 3
            and parts[0:2] == (".github", "workflows")
            and suffix in {".yaml", ".yml"}
        ):
            item = {"path": relative, "category": "ci", "evidence": "GitHub Actions workflow"}
        elif parts in {(".circleci", "config.yml"), (".circleci", "config.yaml")}:
            item = {"path": relative, "category": "ci", "evidence": "CircleCI configuration"}
        elif relative == ".travis.yml":
            item = {"path": relative, "category": "ci", "evidence": "Travis CI configuration filename"}
        elif relative in {".woodpecker.yml", ".woodpecker.yaml"}:
            item = {"path": relative, "category": "ci", "evidence": "Woodpecker CI configuration"}
        elif parts in BUILDKITE_DEFAULT_PIPELINE_PATHS:
            item = {"path": relative, "category": "ci", "evidence": "Buildkite pipeline configuration"}
        elif relative == ".cirrus.yml":
            item = {"path": relative, "category": "ci", "evidence": "Cirrus CI configuration"}
        elif name in {
            ".gitlab-ci.yml",
            ".gitlab-ci.yaml",
            "azure-pipelines.yml",
            "azure-pipelines.yaml",
            "bitbucket-pipelines.yml",
            "buildkite.yml",
            "jenkinsfile",
        }:
            item = {"path": relative, "category": "ci", "evidence": "CI configuration filename"}
        elif _is_dockerfile_path(name, suffix):
            item = {"path": relative, "category": "deployment", "evidence": "container build file"}
        elif name.startswith(("docker-compose.", "compose.")) and suffix in {".yaml", ".yml"}:
            item = {"path": relative, "category": "deployment", "evidence": "container composition file"}
        elif suffix == ".tf" or name.endswith(".tf.json"):
            item = {"path": relative, "category": "deployment", "evidence": "Terraform configuration"}
        elif suffix == ".bicep":
            item = {"path": relative, "category": "deployment", "evidence": "Azure Bicep template"}
        elif suffix == ".bicepparam":
            item = {"path": relative, "category": "deployment", "evidence": "Azure Bicep parameter file"}
        elif path.name == "Chart.yaml":
            item = {"path": relative, "category": "deployment", "evidence": "Helm chart manifest"}
        elif path.name in {"Pulumi.yaml", "Pulumi.yml"}:
            item = {"path": relative, "category": "deployment", "evidence": "Pulumi project configuration"}
        elif parts == (".railway", "railway.ts") or name in {
            "app.yaml",
            "cloudbuild.yaml",
            "cloudbuild.yml",
            "fly.toml",
            "netlify.toml",
            "nixpacks.toml",
            "procfile",
            "railway.json",
            "railway.toml",
            "render.yaml",
            "render.yml",
            "serverless.cjs",
            "serverless.js",
            "serverless.json",
            "serverless.mjs",
            "serverless.toml",
            "serverless.ts",
            "serverless.yaml",
            "serverless.yml",
            "vercel.json",
            "wrangler.json",
            "wrangler.jsonc",
            "wrangler.toml",
        }:
            item = {"path": relative, "category": "deployment", "evidence": "deployment platform configuration"}
        elif any(part in infrastructure_directories for part in parts[:-1]) and suffix in {
            ".json",
            ".toml",
            ".yaml",
            ".yml",
        }:
            item = {"path": relative, "category": "deployment", "evidence": "configuration under infrastructure directory"}

        if item is not None:
            evidence[relative] = item

    return [evidence[path] for path in sorted(evidence, key=_sort_key)]


def _is_test_filename(name: str) -> bool:
    lower = name.casefold()
    if lower.endswith((".bak", ".orig", ".swp", ".swo", "~")):
        return False
    raw_stem = Path(name).stem
    stem = raw_stem.casefold()
    return (
        lower.startswith("test_")
        or stem.endswith("_test")
        or ".test." in lower
        or ".spec." in lower
        or lower.endswith((".bats", ".cy.js", ".cy.jsx", ".cy.ts", ".cy.tsx", "_spec.rb"))
        or (
            lower.endswith(".java")
            and (
                lower.startswith("test")
                or raw_stem.endswith(("Test", "Tests", "TestCase"))
            )
        )
    )


def _test_evidence(scan: RepositoryScan) -> list[JSONDict]:
    evidence: dict[str, JSONDict] = {}

    for path in scan.directories:
        if path.name.casefold() in TEST_DIRECTORY_NAMES:
            relative = _relative(path, scan.root)
            evidence[relative] = {
                "path": relative,
                "type": "directory",
                "evidence": "test directory name",
            }

    for path in scan.files:
        relative = _relative(path, scan.root)
        parts = tuple(part.casefold() for part in path.relative_to(scan.root).parts[:-1])
        is_pest_config = (
            path.name.casefold() == "pest.php"
            and bool(parts)
            and parts[-1] == "tests"
        )
        if path.name.casefold() in TEST_CONFIG_NAMES or is_pest_config:
            reason = "test framework configuration"
        elif any(part in TEST_DIRECTORY_NAMES for part in parts):
            reason = "file under test directory"
        elif _is_test_filename(path.name):
            reason = "test filename pattern"
        else:
            continue
        evidence[relative] = {"path": relative, "type": "file", "evidence": reason}

    return [evidence[path] for path in sorted(evidence, key=_sort_key)]


def _documentation_evidence(scan: RepositoryScan) -> list[JSONDict]:
    evidence: dict[str, JSONDict] = {}

    for path in scan.directories:
        if path.name.casefold() in DOCUMENTATION_DIRECTORY_NAMES:
            relative = _relative(path, scan.root)
            evidence[relative] = {
                "path": relative,
                "type": "directory",
                "evidence": "documentation or architecture directory name",
            }

    for path in scan.files:
        relative = _relative(path, scan.root)
        lower_name = path.name.casefold()
        parent_parts = tuple(part.casefold() for part in path.relative_to(scan.root).parts[:-1])
        suffix = path.suffix.casefold()
        reason: str | None = None
        if any(part in DOCUMENTATION_DIRECTORY_NAMES for part in parent_parts):
            reason = "file under documentation or architecture directory"
        elif (
            suffix in {"", ".htm", ".html"} and path.stem.casefold() in STANDALONE_DOCUMENT_NAMES
        ) or (
            suffix in NAMED_DOCUMENT_SUFFIXES and lower_name.startswith(DOCUMENTATION_FILE_PREFIXES)
        ):
            reason = "well-known project documentation filename"
        elif suffix in DOCUMENTATION_MARKUP_SUFFIXES:
            reason = "documentation markup file"
        elif lower_name in {"docusaurus.config.js", "docusaurus.config.ts", "mkdocs.yml", "mkdocs.yaml"}:
            reason = "documentation site configuration"
        if reason is not None:
            evidence[relative] = {"path": relative, "type": "file", "evidence": reason}

    return [evidence[path] for path in sorted(evidence, key=_sort_key)]


def build_inventory(root: str | Path) -> JSONDict:
    """Return a JSON-serialisable repository inventory."""

    scan = scan_repository(root)
    manifests, lockfiles = _dependency_evidence(scan)
    return {
        "schema_version": 1,
        "root": str(scan.root),
        "summary": {
            "files_scanned": len(scan.files),
            "directories_scanned": len(scan.directories),
            "ignored_directories": len(scan.ignored_directories),
            "unreadable_directories": len(scan.unreadable_directories),
            "complete": not scan.unreadable_directories,
        },
        "top_level_structure": _top_level_structure(scan),
        "language_distribution": _language_distribution(scan),
        "manifests": manifests,
        "lockfiles": lockfiles,
        "entry_candidates": _entry_candidates(scan),
        "data_and_migrations": _data_and_migrations(scan),
        "deployment_and_ci": _deployment_and_ci(scan),
        "tests": _test_evidence(scan),
        "documentation": _documentation_evidence(scan),
        "ignored_directories": list(scan.ignored_directories),
        "unreadable_directories": list(scan.unreadable_directories),
        "ignored_directory_names": sorted(IGNORED_DIRECTORY_NAMES, key=_sort_key),
    }


def render_json(inventory: Mapping[str, Any]) -> str:
    """Render an inventory as stable, human-readable JSON."""

    text = json.dumps(inventory, ensure_ascii=False, indent=2, allow_nan=False)
    # Show undecodable filename bytes as literal escapes. Doubling the slash
    # keeps JSON decoders from recreating an unpaired surrogate.
    return re.sub(r"[\ud800-\udfff]", lambda m: f"\\\\u{ord(m[0]):04x}", text)


def _single_line(value: str) -> str:
    text = re.sub(r"\r\n?|\n", " ", value)
    # Make terminal controls, line separators and bidi overrides visible.
    return re.sub(
        r"[\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]",
        lambda match: ascii(match[0])[1:-1],
        text,
    )


def _markdown_escape(value: Any) -> str:
    text = html.escape(_single_line(str(value)), quote=False)
    return re.sub(r"([\\|`\[\]])", r"\\\1", text)


def _markdown_code(value: str) -> str:
    text = _single_line(value)
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _markdown_table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    rendered_rows = list(rows)
    if not rendered_rows:
        return "_None detected._"
    lines = [
        "| " + " | ".join(_markdown_escape(header) for header in headers) + " |",
        "| " + " | ".join("---" for _header in headers) + " |",
    ]
    for row in rendered_rows:
        lines.append("| " + " | ".join(_markdown_escape(value) for value in row) + " |")
    return "\n".join(lines)


def render_markdown(inventory: Mapping[str, Any]) -> str:
    """Render an inventory as a compact evidence report."""

    summary = inventory["summary"]
    unreadable_directories = inventory.get("unreadable_directories", [])
    sections = [
        "# Repository inventory",
        "",
        f"- Root: {_markdown_code(inventory['root'])}",
        f"- Files scanned: {summary['files_scanned']}",
        f"- Directories scanned: {summary['directories_scanned']}",
        f"- Ignored directories encountered: {summary['ignored_directories']}",
        "- Scan coverage: {}".format(
            "complete"
            if not unreadable_directories
            else f"incomplete, {len(unreadable_directories)} directories could not be read"
        ),
        "",
        "## Top-level structure",
        "",
        _markdown_table(
            ("Path", "Type", "Files", "Bytes"),
            (
                (item["path"], item["type"], item["files"], item["bytes"])
                for item in inventory["top_level_structure"]
            ),
        ),
        "",
        "## Language distribution",
        "",
        "Share is calculated over recognized files only; unrecognized file types are excluded from the denominator.",
        "",
        _markdown_table(
            ("Language", "Files", "Bytes", "Share of recognized files"),
            (
                (
                    item["language"],
                    item["files"],
                    item["bytes"],
                    f"{item['share_percent']:.1f}%",
                )
                for item in inventory["language_distribution"]
            ),
        ),
        "",
        "## Manifests and lockfiles",
        "",
        _markdown_table(
            ("Path", "Kind", "Ecosystem"),
            [
                (item["path"], "manifest", item["ecosystem"])
                for item in inventory["manifests"]
            ]
            + [
                (item["path"], "lockfile", item["ecosystem"])
                for item in inventory["lockfiles"]
            ],
        ),
        "",
        "## Entry candidates",
        "",
        _markdown_table(
            ("Path", "Evidence"),
            ((item["path"], item["evidence"]) for item in inventory["entry_candidates"]),
        ),
        "",
        "## Data and migrations",
        "",
        _markdown_table(
            ("Path", "Type", "Evidence"),
            (
                (item["path"], item["type"], item["evidence"])
                for item in inventory["data_and_migrations"]
            ),
        ),
        "",
        "## Deployment and CI",
        "",
        _markdown_table(
            ("Path", "Category", "Evidence"),
            (
                (item["path"], item["category"], item["evidence"])
                for item in inventory["deployment_and_ci"]
            ),
        ),
        "",
        "## Tests",
        "",
        _markdown_table(
            ("Path", "Type", "Evidence"),
            ((item["path"], item["type"], item["evidence"]) for item in inventory["tests"]),
        ),
        "",
        "## Documentation",
        "",
        _markdown_table(
            ("Path", "Type", "Evidence"),
            (
                (item["path"], item["type"], item["evidence"])
                for item in inventory["documentation"]
            ),
        ),
        "",
        "## Ignored directories",
        "",
        "\n".join(f"- {_markdown_code(path)}" for path in inventory["ignored_directories"])
        if inventory["ignored_directories"]
        else "_None encountered._",
    ]
    if unreadable_directories:
        sections += [
            "",
            "## Unreadable directories",
            "",
            "Nothing below these directories was scanned, so this report is incomplete.",
            "",
            "\n".join(f"- {_markdown_code(path)}" for path in unreadable_directories),
        ]
    report = "\n".join(sections) + "\n"
    return report.encode("utf-8", "backslashreplace").decode("utf-8")


def _directory_argument(value: str) -> Path:
    if not value.strip() or "\0" in value:
        raise argparse.ArgumentTypeError("root must be a non-empty directory path")
    path = Path(value).expanduser()
    if not path.exists():
        raise argparse.ArgumentTypeError(f"root does not exist: {path}")
    if not path.is_dir():
        raise argparse.ArgumentTypeError(f"root is not a directory: {path}")
    return path


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Read-only repository inventory for architecture reconnaissance."
    )
    parser.add_argument(
        "root",
        nargs="?",
        default=Path("."),
        type=_directory_argument,
        help="repository root to inspect (default: current directory)",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="output format (default: markdown)",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parse_args(argv)
        inventory = build_inventory(args.root)
        if args.format == "json":
            print(render_json(inventory))
        else:
            print(render_markdown(inventory), end="")
    except (ValueError, OSError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # Redirected output on Windows otherwise defaults to the local code page.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
