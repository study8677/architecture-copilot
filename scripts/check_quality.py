#!/usr/bin/env python3
"""Deterministic quality gates for the architecture-copilot repository."""

from __future__ import annotations

import ast
import json
import ntpath
import re
import sys
import unicodedata
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]
SLUG = re.compile(r"[a-z0-9][a-z0-9-]*")
# YAML allows the indentation digit before or after the chomping indicator.
BLOCK_HEADER = re.compile(r"[>|](?:[1-9][-+]?|[-+][1-9]?)?(?:\s+#.*)?")
CASE_FIELDS = {"id", "category", "prompt", "expected", "forbidden"}
FIXTURE_FIELDS = {"id", "cwd", "mode", "requirements"}
REQUIRED_CASES = (
    "repository-audit-inspect-first",
    "evolution-signal-driven",
    "direct-notification-minimal",
)
REQUIRED_FIXTURE_MODES = {
    "repository-audit-inspect-first": "read-only",
    "nontrigger-nextjs-config-fix": "disposable-write",
}


def _parse_test_source(path: str, source: str) -> tuple[ast.Module | None, list[str]]:
    """Parse a Python test file without executing it, returning the error as text."""
    try:
        return ast.parse(source, filename=path), []
    except SyntaxError as exc:
        return None, [f"{path}:{exc.lineno or 1}: cannot parse Python test file: {exc.msg}"]


def _nested_test_errors(tree: ast.Module, path: str) -> list[str]:
    errors: list[str] = []

    def visit(node: ast.AST, inside_def: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if inside_def and child.name.startswith("test_"):
                    errors.append(
                        f"nested test definition {child.name} in {path}:{child.lineno}"
                    )
                visit(child, True)
            else:
                visit(child, inside_def)

    visit(tree, False)
    return errors


def _duplicate_test_errors(tree: ast.Module, path: str) -> list[str]:
    # A second method with the same name silently replaces the first, so the
    # tests it held stop running. Only direct methods of one class count:
    # helpers and the same name in two different classes are both valid.
    errors: list[str] = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                seen: dict[str, int] = {}
                for item in child.body:
                    if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        continue
                    if not item.name.startswith("test_"):
                        continue
                    if item.name not in seen:
                        seen[item.name] = item.lineno
                        continue
                    errors.append(
                        f"duplicate test definition {child.name}.{item.name} "
                        f"in {path}:{seen[item.name]} and {path}:{item.lineno}"
                    )
            visit(child)

    visit(tree)
    return errors


def find_nested_test_defs(path: str, source: str) -> list[str]:
    """Report test_* defs nested inside another function or method without executing code."""
    tree, errors = _parse_test_source(path, source)
    return errors if tree is None else _nested_test_errors(tree, path)


def find_duplicate_test_defs(path: str, source: str) -> list[str]:
    """Report two direct test_* methods of one class sharing a name, without executing code."""
    tree, errors = _parse_test_source(path, source)
    return errors if tree is None else _duplicate_test_errors(tree, path)


def _validate_list(value: object, label: str, field: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        return [f"{label} {field} must be a non-empty list of non-blank strings"]
    if len({item.strip() for item in value}) != len(value):
        return [f"{label} has duplicate {field} entries"]
    return []


def _valid_cwd(value: str, root: Path | None, mode: object) -> bool:
    if not value or value != value.strip():
        return False
    # A drive in any component can change the base when joining on Windows.
    if "\\" in value or ":" in value:
        return False
    # Reject controls and Unicode line/paragraph separators, preserving interior spaces.
    if any(unicodedata.category(ch) in {"Cc", "Cs", "Zl", "Zp"} for ch in value):
        return False
    path = PureWindowsPath(value)
    if path.anchor or any(part.strip() == ".." for part in path.parts):
        return False
    if hasattr(ntpath, "isreserved"):
        if ntpath.isreserved(value):
            return False
    elif re.search(r'[<>"|?*]', value) or any(
        part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved() for part in path.parts
    ):
        return False
    if root is None:
        return True
    try:
        base = root.resolve(strict=True)
        if not base.is_dir():
            return False
        directory = base
        for part in path.parts:
            candidate = directory / part
            try:
                candidate.lstat()
            except FileNotFoundError:
                # A disposable fixture may be injected later by the runner.
                return mode == "disposable-write"
            directory = candidate.resolve(strict=True)
            if not directory.is_relative_to(base) or not directory.is_dir():
                return False
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def validate_case_fixture(case: dict, label: str, *, root: Path | None = None) -> list[str]:
    """Check fixture metadata. Supply root to also verify resolved paths."""
    if "fixture" not in case:
        return []
    fixture = case["fixture"]
    if not isinstance(fixture, dict):
        return [f"{label} fixture must be an object"]
    errors = []
    unknown = fixture.keys() - FIXTURE_FIELDS
    if unknown:
        errors.append(f"{label} unknown fixture fields: {sorted(unknown)}")
    for field in ("id", "cwd", "mode"):
        value = fixture.get(field)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{label} fixture.{field} must be a non-empty string")
        elif field == "id" and not SLUG.fullmatch(value):
            errors.append(f"{label} invalid fixture.id: {value!r}")
        elif field == "mode" and value not in ("read-only", "disposable-write"):
            errors.append(f"{label} invalid fixture.mode: {value!r}")
        elif field == "cwd" and not _valid_cwd(value, root, fixture.get("mode")):
            errors.append(f"{label} invalid fixture.cwd: {value!r}")
    errors.extend(_validate_list(fixture.get("requirements"), label, "fixture.requirements"))
    return errors


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def _validate_cases(raw: str, root: Path, errors: list[str]) -> int:
    try:
        cases = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        errors.append(f"evals/cases.json is invalid JSON: {exc}")
        cases = []

    if not isinstance(cases, list):
        errors.append("evals/cases.json must contain a top-level list")
        cases = []
    if len(cases) < 10:
        errors.append(f"expected at least 10 behavior eval cases, found {len(cases)}")

    case_ids: set[str] = set()
    fixture_ids: set[str] = set()
    categories: list[str] = []
    for index, case in enumerate(cases, 1):
        label = f"eval case #{index}"
        if not isinstance(case, dict):
            errors.append(f"{label} must be an object")
            continue
        missing = CASE_FIELDS - case.keys()
        unknown = case.keys() - CASE_FIELDS - {"fixture"}
        if missing:
            errors.append(f"{label} is missing fields: {sorted(missing)}")
        if unknown:
            errors.append(f"{label} unknown fields: {sorted(unknown)}")
        if "id" in case:
            case_id = case["id"]
            if not isinstance(case_id, str) or not SLUG.fullmatch(case_id):
                errors.append(f"{label} has an invalid id: {case_id!r}")
            elif case_id in case_ids:
                errors.append(f"duplicate eval case id: {case_id}")
            else:
                case_ids.add(case_id)
        for field in ("category", "prompt"):
            if field not in case:
                continue
            value = case[field]
            if not isinstance(value, str) or not value.strip():
                errors.append(f"{label} {field} must be a non-empty string")
            elif field == "category":
                categories.append(value)
        for field in ("expected", "forbidden"):
            if field in case:
                errors.extend(_validate_list(case[field], label, field))
        errors.extend(validate_case_fixture(case, label, root=root))
        fixture = case.get("fixture")
        if isinstance(case.get("id"), str):
            mode = REQUIRED_FIXTURE_MODES.get(case["id"])
            if mode and (not isinstance(fixture, dict) or fixture.get("mode") != mode):
                errors.append(f"{case['id']} requires a {mode} fixture")
        fixture_id = fixture.get("id") if isinstance(fixture, dict) else None
        if isinstance(fixture_id, str) and SLUG.fullmatch(fixture_id):
            if fixture_id in fixture_ids:
                errors.append(f"{label} duplicate fixture id: {fixture_id}")
            fixture_ids.add(fixture_id)

    for case_id in REQUIRED_CASES:
        if case_id not in case_ids:
            errors.append(f"missing eval case required by rubric: {case_id}")

    required_category_prefixes = [
        "trigger.forward-design",
        "trigger.review",
        "trigger.repository-audit",
        "trigger.evolution",
        "trigger.direct-solution",
        "non-trigger.implementation",
    ]
    for prefix in required_category_prefixes:
        if not any(category == prefix or category.startswith(prefix + ".") for category in categories):
            errors.append(f"behavior evals are missing category prefix: {prefix}")
    if sum(category.startswith("non-trigger.") for category in categories) < 3:
        errors.append("rubric requires at least 3 non-trigger cases")
    return len(cases)


def _has_description(lines: list[str]) -> bool:
    # The scalar may start on the key's line or on a later indented line.
    values = (line.strip() for line in lines)
    first = next((value for value in values if value and not value.startswith("#")), "")
    if BLOCK_HEADER.fullmatch(first):
        # Inside a block scalar an indented '#' is literal text.
        return any(values)
    text = " ".join([first, *values]).strip()
    return bool(text) and not re.fullmatch(
        r"""(?:'\s*'|"\s*"|~|null|Null|NULL|\[\s*\]|\{\s*\})(?:\s+#.*)?""", text
    )


def _check_frontmatter(skill: str, errors: list[str]) -> None:
    # The skill uses a small YAML subset: two top-level fields and a possibly
    # folded description. Only a standalone delimiter can close the header.
    lines = skill.splitlines()
    if not lines or lines[0] != "---":
        errors.append("SKILL.md must start with YAML frontmatter")
        return
    if "---" not in lines[1:]:
        errors.append("SKILL.md frontmatter is not closed")
        return
    fields = {}
    key = None
    description_lines = []
    for line in lines[1:lines.index("---", 1)]:
        if not line.strip() or line.startswith("#"):
            continue
        if line.startswith(" ") and key == "description":
            description_lines.append(line)
            continue
        key, sep, value = line.partition(":")
        if (
            not sep
            or (value and not value[0].isspace())
            or key not in ("name", "description")
            or key in fields
        ):
            errors.append("SKILL.md frontmatter must contain only name and description")
            key = None
            continue
        fields[key] = value.strip()
    if fields.get("name") != "architecture-copilot":
        errors.append("SKILL.md name must be architecture-copilot")
    if not _has_description([fields.get("description", ""), *description_lines]):
        errors.append("SKILL.md description must be non-empty")


def run_checks(root: Path = ROOT) -> tuple[list[str], dict[str, int]]:
    errors: list[str] = []
    contents: dict[str, str] = {}

    def read(relative: str) -> str:
        if relative not in contents:
            try:
                path = (root / relative).resolve(strict=True)
                if not path.is_relative_to(root.resolve(strict=True)) or not path.is_file():
                    raise ValueError("expected a regular file inside the repository")
                contents[relative] = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                errors.append(f"missing required file: {relative}")
                contents[relative] = ""
            except (OSError, RuntimeError, ValueError) as exc:
                errors.append(f"cannot read {relative}: {exc}")
                contents[relative] = ""
        return contents[relative]

    required_files = [
        "skills/architecture-copilot/SKILL.md",
        "skills/architecture-copilot/agents/openai.yaml",
        "skills/architecture-copilot/references/repository-review.md",
        "skills/architecture-copilot/assets/architecture-review-template.md",
        "skills/architecture-copilot/assets/adr-template.md",
        "skills/architecture-copilot/scripts/repo_inventory.py",
        "evals/cases.json",
        "evals/rubric.md",
        ".github/workflows/quality.yml",
        "AGENTS.md",
        ".cursor/rules/architecture-copilot.mdc",
    ]
    for required in required_files:
        read(required)

    skill = read("skills/architecture-copilot/SKILL.md")
    _check_frontmatter(skill, errors)

    surfaces = {
        "SKILL.md": skill,
        "AGENTS.md": read("AGENTS.md"),
        "Cursor rule": read(".cursor/rules/architecture-copilot.mdc"),
    }
    shared_anchors = [
        "现有仓库架构体检",
        "已观察",
        "推断",
        "未知",
        "高杠杆",
        "可落地规格",
        "eval 门禁",
        "升级架构必须由信号触发",
        "八个阶段",
    ]
    for surface_name, content in surfaces.items():
        for anchor in shared_anchors:
            if anchor not in content:
                errors.append(f"{surface_name} is missing shared capability anchor: {anchor}")
        if "修 bug" not in content or "不要" not in content:
            errors.append(f"{surface_name} must preserve the non-architecture implementation boundary")

    openai_yaml = read("skills/architecture-copilot/agents/openai.yaml")
    for field in ("display_name:", "short_description:", "default_prompt:"):
        if field not in openai_yaml:
            errors.append(f"agents/openai.yaml is missing {field}")
    if "$architecture-copilot" not in openai_yaml:
        errors.append("agents/openai.yaml default_prompt must mention $architecture-copilot")

    repository_review = read("skills/architecture-copilot/references/repository-review.md")
    for anchor in ("先检查，后提问", "已观察", "推断", "未知", "主数据流", "杠杆参考值"):
        if anchor not in repository_review:
            errors.append(f"repository-review.md is missing workflow anchor: {anchor}")
    if "scripts/repo_inventory.py" not in skill:
        errors.append("SKILL.md must route repository audits through the bundled inventory script")

    catalog: dict[str, str] = {}
    for line in skill.splitlines():
        if not line.startswith("|"):
            continue
        columns = [part.strip() for part in line.strip().strip("|").split("|")]
        if len(columns) != 4:
            continue
        slug, reference_pack = columns[1], columns[3]
        if not SLUG.fullmatch(slug):
            continue
        if not SLUG.fullmatch(reference_pack):
            errors.append(f"catalog row {slug} has invalid reference pack: {reference_pack}")
            continue
        if slug in catalog:
            errors.append(f"duplicate catalog slug: {slug}")
        catalog[slug] = reference_pack

    if len(catalog) < 30:
        errors.append(f"expected at least 30 system catalog entries, found {len(catalog)}")

    for slug, reference_pack in sorted(catalog.items()):
        relative = f"skills/architecture-copilot/references/{reference_pack}.md"
        reference = read(relative)
        if f"(`{slug}`)" not in reference:
            errors.append(f"catalog entry {slug} is not present in {reference_pack}.md")

    case_count = _validate_cases(read("evals/cases.json"), root, errors)
    rubric = read("evals/rubric.md")
    for case_id in REQUIRED_CASES:
        if f"`{case_id}`" not in rubric:
            errors.append(f"evals/rubric.md must reference {case_id}")
    for anchor in ("通过门槛", "失败", "证据", "独立"):
        if anchor not in rubric:
            errors.append(f"evals/rubric.md is missing rubric anchor: {anchor}")

    stale_patterns = {
        "fixed Chinese tutorial count": r"26\s*章",
        "fixed Chinese template count": r"25\s*个模板",
        "fixed English tutorial count": r"26-chapter",
        "fixed English template count": r"25\s+templates",
    }
    readmes = read("README.md") + "\n" + read("README_en.md") + "\n" + read("INSTALL.md")
    for label, pattern in stale_patterns.items():
        if re.search(pattern, readmes, re.IGNORECASE):
            errors.append(f"user-facing docs contain {label}; use upstream-relative wording")

    inventory_test = "tests/test_repo_inventory.py"
    if (root / inventory_test).exists():
        tree, parse_errors = _parse_test_source(inventory_test, read(inventory_test))
        errors.extend(parse_errors)
        if tree is not None:
            errors.extend(_nested_test_errors(tree, inventory_test))
            errors.extend(_duplicate_test_errors(tree, inventory_test))

    return errors, {"catalog": len(catalog), "cases": case_count, "anchors": len(shared_anchors)}


def main(root: Path = ROOT) -> int:
    errors, counts = run_checks(root)
    if errors:
        print("quality checks failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1

    print(
        "quality checks passed: "
        f"{counts['catalog']} catalog entries, {counts['cases']} behavior eval cases, "
        f"{counts['anchors']} cross-surface anchors"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
