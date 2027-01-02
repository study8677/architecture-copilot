import errno
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT_PATH = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "architecture-copilot"
    / "scripts"
    / "repo_inventory.py"
)
SPEC = importlib.util.spec_from_file_location("repo_inventory", SCRIPT_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("could not load repo_inventory.py")
repo_inventory = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = repo_inventory
SPEC.loader.exec_module(repo_inventory)


def write_file(root, relative_path, content=""):
    path = root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def evidence_paths(inventory, key):
    return {item["path"] for item in inventory[key]}


def normalized_inventory_outputs(root):
    """Build an inventory for ``root`` and render it with the root normalized."""
    inventory = repo_inventory.build_inventory(root)
    inventory["root"] = "."
    return repo_inventory.render_json(inventory), repo_inventory.render_markdown(inventory)


def assert_inventory_order_independent(test_case, files):
    """Build fresh fixtures forward and reversed and compare their full outputs.

    ``files`` is a sequence of (relative path, size) pairs. Returns the shared
    normalized (rendered_json, markdown) pair for feature-specific assertions.
    """
    outputs = []
    for order in (list(files), list(reversed(list(files)))):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative_path, size in order:
                write_file(root, relative_path, "x" * size)
            outputs.append(normalized_inventory_outputs(root))

    test_case.assertEqual(outputs[0], outputs[1])
    return outputs[0]


def assert_named_root_order_independent(test_case, root_name, files):
    """Like ``assert_inventory_order_independent`` for a scan root with a given name."""
    outputs = []
    for order in (list(files), list(reversed(list(files)))):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / root_name
            root.mkdir()
            for relative_path, size in order:
                write_file(root, relative_path, "x" * size)
            outputs.append(normalized_inventory_outputs(root))

    test_case.assertEqual(outputs[0], outputs[1])
    return outputs[0]


def assert_entry_candidates(test_case, outputs, expected):
    """Assert the exact, ordered entry candidates in both reports.

    ``outputs`` is a (rendered_json, markdown) pair, and ``expected`` a sequence
    of (path, evidence) pairs. An empty sequence expects the empty section.
    """
    rendered_json, markdown = outputs
    test_case.assertEqual(
        json.loads(rendered_json)["entry_candidates"],
        [{"path": path, "evidence": evidence} for path, evidence in expected],
    )
    escape = repo_inventory._markdown_escape
    table = ["| Path | Evidence |", "| --- | --- |"]
    table += [f"| {escape(path)} | {escape(evidence)} |" for path, evidence in expected]
    section = markdown.split("## Entry candidates\n", 1)[1].split("\n## ", 1)[0]
    test_case.assertEqual(
        section.strip().splitlines(), table if expected else ["_None detected._"]
    )


class RepositoryInventoryTests(unittest.TestCase):
    def test_detects_repository_architecture_evidence(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "src/main.py", "print('hello')\n")
            write_file(root, "src/app.ts", "export const app = true;\n")
            write_file(root, "apps/web/app/page.tsx", "export default function Page() {}\n")
            write_file(
                root,
                "package.json",
                json.dumps({"name": "fixture", "main": "src/app.ts"}),
            )
            write_file(root, "package-lock.json", "{}\n")
            write_file(root, "pyproject.toml", "[project]\nname = 'fixture'\n")
            write_file(root, "migrations/001_init.sql", "create table example(id int);\n")
            write_file(root, ".github/workflows/ci.yml", "name: CI\n")
            write_file(root, "Dockerfile", "FROM scratch\n")
            write_file(root, "tests/test_app.py", "def test_app():\n    assert True\n")
            write_file(root, "README.md", "# Fixture\n")
            write_file(root, "docs/architecture.md", "# Architecture\n")

            inventory = repo_inventory.build_inventory(root)

            top_level = {item["path"] for item in inventory["top_level_structure"]}
            self.assertIn("src", top_level)
            self.assertIn("migrations", top_level)

            languages = {
                item["language"]: item["files"]
                for item in inventory["language_distribution"]
            }
            self.assertEqual(languages["Python"], 2)
            self.assertEqual(languages["TypeScript"], 2)
            self.assertEqual(languages["SQL"], 1)

            self.assertEqual(
                evidence_paths(inventory, "manifests"),
                {"package.json", "pyproject.toml"},
            )
            self.assertEqual(
                evidence_paths(inventory, "lockfiles"), {"package-lock.json"}
            )
            self.assertIn("src/main.py", evidence_paths(inventory, "entry_candidates"))
            self.assertIn("src/app.ts", evidence_paths(inventory, "entry_candidates"))
            self.assertIn(
                "apps/web/app/page.tsx", evidence_paths(inventory, "entry_candidates")
            )
            self.assertIn("migrations", evidence_paths(inventory, "data_and_migrations"))
            self.assertIn(
                "migrations/001_init.sql",
                evidence_paths(inventory, "data_and_migrations"),
            )
            self.assertIn(
                ".github/workflows/ci.yml",
                evidence_paths(inventory, "deployment_and_ci"),
            )
            self.assertIn("Dockerfile", evidence_paths(inventory, "deployment_and_ci"))
            self.assertIn("tests/test_app.py", evidence_paths(inventory, "tests"))
            self.assertIn("README.md", evidence_paths(inventory, "documentation"))
            self.assertIn(
                "docs/architecture.md", evidence_paths(inventory, "documentation")
            )

    def test_cypress_component_filenames_are_test_evidence(self):
        components = ["src/A.cy.js", "src/B.cy.jsx", "src/C.cy.ts", "src/D.CY.TsX"]
        excluded = [
            "src/A.cy.json", "src/B.cy.jsx.bak", "src/C.cys.ts", "node_modules/D.cy.tsx",
        ]
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            for path in reversed(components + excluded + ["tests/E.cy.ts", "tests/cypress.config.ts"]):
                write_file(root, path)

            expected = [
                (path, "file", "test filename pattern") for path in components
            ] + [
                ("tests", "directory", "test directory name"),
                ("tests/cypress.config.ts", "file", "test framework configuration"),
                ("tests/E.cy.ts", "file", "file under test directory"),
            ]
            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            self.assertEqual(
                [(row["path"], row["type"], row["evidence"]) for row in json.loads(report)["tests"]],
                expected,
            )
            markdown = repo_inventory.render_markdown(inventory)
            rows = [f"| {path} | {kind} | {reason} |" for path, kind, reason in expected]
            self.assertEqual([line for line in markdown.splitlines() if line in rows], rows)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_cypress_configuration_filenames_are_test_evidence(self):
        configs = [
            "apps/web/cypress.config.cjs",
            "apps/web/cypress.config.cts",
            "apps/web/cypress.config.mjs",
            "apps/web/CYPRESS.CONFIG.MTS",
            "cypress.config.js",
            "cypress.config.ts",
        ]
        lookalikes = [
            "apps/web/cypress.config.ts.bak",
            "cypress.config.example.js",
            "cypress.json",
            "node_modules/pkg/cypress.config.ts",
        ]
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            for path in configs + lookalikes + ["vitest.config.ts"]:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            json_tests = json.loads(repo_inventory.render_json(inventory))["tests"]
            expected_paths = configs + ["vitest.config.ts"]
            self.assertEqual(
                json_tests,
                [
                    {"path": path, "type": "file", "evidence": "test framework configuration"}
                    for path in expected_paths
                ],
            )
            markdown_rows = [
                line
                for line in repo_inventory.render_markdown(inventory).splitlines()
                if line.endswith("| test framework configuration |")
            ]
            self.assertEqual(
                markdown_rows,
                [f"| {path} | file | test framework configuration |" for path in expected_paths],
            )

    def test_vitest_configuration_filenames_are_test_evidence(self):
        configs = [
            "apps/web/vitest.config.cjs",
            "apps/web/vitest.config.cts",
            "apps/web/vitest.config.mjs",
            "apps/web/VITEST.CONFIG.MTS",
            "vitest.config.js",
            "vitest.config.ts",
        ]
        lookalikes = [
            "apps/web/vitest.config.ts.bak",
            "vitest.config.json",
            "vitest.config.example.js",
            "node_modules/pkg/vitest.config.mts",
        ]
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            for path in configs + lookalikes + ["jest.config.ts"]:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            json_tests = json.loads(repo_inventory.render_json(inventory))["tests"]
            expected_paths = [
                "apps/web/vitest.config.cjs",
                "apps/web/vitest.config.cts",
                "apps/web/vitest.config.mjs",
                "apps/web/VITEST.CONFIG.MTS",
                "jest.config.ts",
                "vitest.config.js",
                "vitest.config.ts",
            ]
            self.assertEqual(
                json_tests,
                [
                    {"path": path, "type": "file", "evidence": "test framework configuration"}
                    for path in expected_paths
                ],
            )
            markdown_rows = [
                line
                for line in repo_inventory.render_markdown(inventory).splitlines()
                if line.endswith("| test framework configuration |")
            ]
            self.assertEqual(
                markdown_rows,
                [f"| {path} | file | test framework configuration |" for path in expected_paths],
            )

    def test_mocha_configuration_filenames_are_test_evidence(self):
        configs = [
            ".mocharc.cjs",
            ".mocharc.js",
            ".mocharc.json",
            ".mocharc.jsonc",
            ".mocharc.mjs",
            ".mocharc.yaml",
            ".mocharc.yml",
            "apps/web/.MOCHARC.JSON",
            "apps/web/.mocharc.mjs",
            "apps/web/test/.mocharc.yml",
        ]
        lookalikes = [
            ".mocharc",
            ".mocharc.json.bak",
            ".mocharc.toml",
            ".mocharc.ts",
            "apps/web/my.mocharc.json",
            "mocharc.json",
            "node_modules/pkg/.mocharc.json",
        ]
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            for path in configs + lookalikes:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            json_tests = json.loads(repo_inventory.render_json(inventory))["tests"]
            self.assertEqual(
                json_tests,
                [
                    {"path": path, "type": "file", "evidence": "test framework configuration"}
                    for path in configs[:-1]
                ]
                + [
                    {"path": "apps/web/test", "type": "directory", "evidence": "test directory name"},
                    {"path": configs[-1], "type": "file", "evidence": "test framework configuration"},
                ],
            )
            markdown_rows = [
                line
                for line in repo_inventory.render_markdown(inventory).splitlines()
                if line.endswith("| test framework configuration |")
            ]
            self.assertEqual(
                markdown_rows,
                [f"| {path} | file | test framework configuration |" for path in configs],
            )

    def test_javascript_framework_routes_are_ranked_once_at_any_depth(self):
        for prefix in ("", "apps/web/"):
            with self.subTest(prefix=prefix), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                routes = [
                    prefix + path + ext
                    for path in ("app/page.", "pages/index.")
                    for ext in ("js", "jsx", "tsx")
                ]
                for path in routes + [prefix + "other/index.js", "main.js"]:
                    write_file(root, path)

                def candidates(root):
                    return [
                        (item["path"], item["evidence"])
                        for item in repo_inventory.build_inventory(root)["entry_candidates"]
                    ]

                expected = [(path, "framework web route entry") for path in routes]
                expected.append(("main.js", "common JavaScript entry filename"))
                self.assertEqual(candidates(root), expected)

                manifest = prefix + "package.json"
                write_file(root, manifest, json.dumps({"main": "pages/index.js"}))
                target = prefix + "pages/index.js"
                self.assertEqual(
                    candidates(root),
                    [(target, f"referenced by main field in {manifest}")]
                    + [item for item in expected if item[0] != target],
                )

    def test_sveltekit_root_page_is_a_framework_route_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entries = {
                "src/routes/+page.svelte",
                "apps/web/src/routes/+page.svelte",
            }
            excluded = (
                "src/routes/about/+page.svelte",
                "src/routes/+layout.svelte",
                "src/routes/+page.svelte.bak",
                "src/lib/Component.svelte",
                "other/src/routes/+page.ts",
                "node_modules/pkg/src/routes/+page.svelte",
            )
            for path in entries | set(excluded):
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            self.assertEqual(
                json.loads(report)["entry_candidates"],
                [
                    {"path": "apps/web/src/routes/+page.svelte", "evidence": "framework web route entry"},
                    {"path": "src/routes/+page.svelte", "evidence": "framework web route entry"},
                ],
            )
            markdown = repo_inventory.render_markdown(inventory)
            for path in entries:
                self.assertEqual(
                    markdown.splitlines().count(f"| {path} | framework web route entry |"), 1
                )
            for path in excluded:
                self.assertNotIn(f"| {path} |", markdown)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_javascript_and_typescript_main_module_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            js = "common JavaScript entry filename"
            ts = "common TypeScript entry filename"
            expected = [
                ("nested/main.mts", "referenced by main field in nested/package.json"),
                ("main.cjs", js),
                ("main.cts", ts),
                ("main.js", js),
                ("main.mjs", js),
                ("main.mts", ts),
                ("main.ts", ts),
                ("nested/MAIN.CJS", js),
                ("nested/main.cts", ts),
                ("nested/main.mjs", js),
            ]
            for path, _ in reversed(expected):
                write_file(root, path)
            write_file(root, "nested/package.json", json.dumps({"main": "main.mts"}))
            for path in ("main.cjs.bak", "nested/notmain.mjs", "node_modules/main.cts"):
                write_file(root, path)

            assert_entry_candidates(self, normalized_inventory_outputs(root), expected)

    def test_javascript_and_typescript_server_module_candidates(self):
        server = "common server entry filename"
        expected = [
            ("src/server.mjs", "referenced by main field in package.json"),
            ("bin/server.cts", "file in top-level bin directory"),
            ("api/server.cts", server),
            ("server.cjs", server),
            ("server.js", server),
            ("server.mjs", server),
            ("server.mts", server),
            ("server.ts", server),
        ]
        files = [(path, "") for path, _ in expected]
        files.append(("package.json", json.dumps({"main": "./src/server.mjs"})))
        files.extend((path, "") for path in (
            "myserver.mjs", "server.test.cts", "server.cjs.bak",
            "server.mts.map", "node_modules/pkg/server.mjs",
        ))
        outputs = []
        for order in (files, reversed(files)):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for path, content in order:
                    write_file(root, path, content)
                outputs.append(normalized_inventory_outputs(root))

        self.assertEqual(outputs[0], outputs[1])
        assert_entry_candidates(self, outputs[0], expected)

    def test_cargo_bin_layout_requires_a_root_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in (
                "src/main.rs",
                "src/bin/check.rs",
                "src/bin/render/main.rs",
                "src/bin/render/helper.rs",
                "src/bin/README.md",
                "src/bin/check.rs.bak",
                "docs/src/bin/example.rs",
                "nested/Cargo.toml",
                "target/src/bin/ignored/main.rs",
            ):
                write_file(root, path)

            def assert_candidates(expected):
                outputs = normalized_inventory_outputs(root)
                assert_entry_candidates(self, outputs, expected)
                self.assertIn("target", json.loads(outputs[0])["ignored_directories"])

            main = ("src/main.rs", "Rust binary entry at src/main.rs")
            assert_candidates([main, ("src/bin/render/main.rs", "Rust executable entry filename")])

            write_file(root, "Cargo.toml")
            reason = "conventional Cargo binary layout under src/bin"
            assert_candidates([("src/bin/check.rs", reason), ("src/bin/render/main.rs", reason), main])

    def test_entry_candidate_helper_compares_both_complete_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            inventory = repo_inventory.build_inventory(Path(directory))

        def outputs(json_rows, markdown_rows):
            def report(rows):
                entries = [{"path": path, "evidence": evidence} for path, evidence in rows]
                return {**inventory, "entry_candidates": entries}

            return (
                repo_inventory.render_json(report(json_rows)),
                repo_inventory.render_markdown(report(markdown_rows)),
            )

        first = ("main.js", "common JavaScript entry filename")
        second = ("odd|`name`\nmain.ts", "a \\ [reason]")
        expected = [first, second]
        good = outputs(expected, expected)
        assert_entry_candidates(self, good, expected)
        self.assertIn("| odd\\|\\`name\\` main.ts | a \\\\ \\[reason\\] |", good[1].splitlines())
        assert_entry_candidates(self, outputs([], []), [])

        for label, rows in (
            ("duplicate", [first, first, second]),
            ("missing", [first]),
            ("empty", []),
            ("reordered", [second, first]),
            ("incorrect evidence", [first, (second[0], "another reason")]),
        ):
            for report, differing in (
                ("json", outputs(rows, expected)),
                ("markdown", outputs(expected, rows)),
            ):
                with self.subTest(rows=label, report=report):
                    with self.assertRaises(AssertionError):
                        assert_entry_candidates(self, differing, expected)

        for report, differing in (
            ("json", outputs([first], [])),
            ("markdown", outputs([], [first])),
        ):
            with self.subTest(rows="unexpected", report=report):
                with self.assertRaises(AssertionError):
                    assert_entry_candidates(self, differing, [])

    def test_documentation_filename_prefix_alone_is_not_evidence(self):
        source = {
            "src/designTokens.ts", "src/security.py", "src/agents.js",
            "src/skillTree.rs", "bin/designTool", "bin/security", "src/security.html.ts",
            "templates/securityForm.html", "src/designTokens.html", "notes.txt",
        }
        document_files = {
            "README", "README_CN.md", "guide/README.html", "CONTRIBUTING.txt",
            ".cursor/rules/architecture-copilot.mdc", "guide/Design.MARKDOWN",
            "overview.rst", "notes.adoc", "docs/agents.js", "mkdocs.yml", "docusaurus.config.js",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in source | document_files:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)

            self.assertEqual(evidence_paths(inventory, "documentation"), document_files | {"docs"})

    def test_named_quarto_documents_in_json_and_markdown(self):
        named = "well-known project documentation filename"
        under_docs = "file under documentation or architecture directory"
        expected = [
            ("CHANGELOG.qmd", "file", named),
            ("docs", "directory", "documentation or architecture directory name"),
            ("docs/analysis.qmd", "file", under_docs),
            ("docs/README.qmd", "file", under_docs),
            ("guide/Design.qmd", "file", named),
            ("guide/README_zh.qmd", "file", named),
            ("notes.md", "file", "documentation markup file"),
            ("overview.rst", "file", "documentation markup file"),
            ("pkg/Contributing.QmD", "file", named),
            ("README.md", "file", named),
            ("README.qmd", "file", named),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path, kind, _ in reversed(expected):
                if kind == "file":
                    write_file(root, path)
            for path in (
                "analysis.qmd", "src/charts.QMD", "reports/quarterly.qmd",
                "README.qmd.bak", "CONTRIBUTING.qmd.orig",
                "node_modules/pkg/README.qmd", "build/CONTRIBUTING.qmd",
            ):
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            rendered_json = repo_inventory.render_json(inventory)
            data = json.loads(rendered_json)
            self.assertEqual(data["ignored_directories"], ["build", "node_modules"])
            self.assertEqual(
                data["documentation"],
                [
                    {"path": path, "type": kind, "evidence": reason}
                    for path, kind, reason in expected
                ],
            )

            markdown = repo_inventory.render_markdown(inventory)
            section = markdown.split("## Documentation\n", 1)[1].split("\n## ", 1)[0]
            self.assertEqual(
                section.strip().splitlines()[2:],
                [f"| {path} | {kind} | {reason} |" for path, kind, reason in expected],
            )

            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(repo_inventory.render_json(repeated), rendered_json)
            self.assertEqual(repo_inventory.render_markdown(repeated), markdown)

    def test_only_yaml_compose_files_are_deployment_evidence(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            ordinary = {"src/compose.ts", "src/compose.test.ts", "docs/docker-compose.md"}
            compose = {
                "compose.yaml",
                "docker-compose.yml",
                "ops/compose.prod.yaml",
                "ops/Docker-Compose.Override.YML",
            }
            for path in ordinary | compose:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)

            self.assertEqual(inventory["summary"]["files_scanned"], len(ordinary | compose))
            self.assertEqual(evidence_paths(inventory, "deployment_and_ci"), compose)
            self.assertIn("src/compose.test.ts", evidence_paths(inventory, "tests"))
            self.assertIn("docs/docker-compose.md", evidence_paths(inventory, "documentation"))

    def test_terraform_json_configuration_is_explicit_deployment_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            terraform = {
                "main.tf",
                "main.tf.json",
                "modules/web/backend.tf.json",
                "modules/web/EXTRA.TF.JSON",
                "infra/main.tf.json",
            }
            generic = {"infra/settings.json", "infra/variables.tfvars.json"}
            ordinary = {
                "settings.json",
                "terraform.tfvars.json",
                "modules/web/variables.tfvars.json",
                "modules/web/backend.tf.json.bak",
            }
            for path in terraform | generic | ordinary:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)

            evidence = {
                item["path"]: (item["category"], item["evidence"])
                for item in inventory["deployment_and_ci"]
            }
            expected = {path: ("deployment", "Terraform configuration") for path in terraform}
            expected.update({
                path: ("deployment", "configuration under infrastructure directory")
                for path in generic
            })
            expected["infra"] = ("deployment", "infrastructure or deployment directory name")
            self.assertEqual(evidence, expected)

    def test_azure_bicep_files_are_deployment_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            expected = {
                "main.bicep": "Azure Bicep template",
                "parameters.BICEPPARAM": "Azure Bicep parameter file",
                "ops/modules/network.BICEP": "Azure Bicep template",
                "ops/modules/network.bicepparam": "Azure Bicep parameter file",
                "main.tf": "Terraform configuration",
                "ops/stack.tf.json": "Terraform configuration",
            }
            ordinary = {
                "main.bicep.bak",
                "ops/params.bicepparam.example",
                "ops/module.bicep.txt",
                "ops/params.bicepparam.json",
                "notes.bicep.md",
            }
            ignored = {".git/ignored.BICEPPARAM", "node_modules/pkg/ignored.bicep"}
            sizes = {
                "main.bicep": 10,
                "ops/modules/network.BICEP": 20,
                "main.tf": 40,
                "ops/stack.tf.json": 11,
                "ops/params.bicepparam.json": 5,
                "notes.bicep.md": 4,
            }
            for path in sorted(set(expected) | ordinary | ignored):
                write_file(root, path, "x" * sizes.get(path, 100))

            languages = [
                {"language": "Bicep", "files": 2, "bytes": 30, "share_percent": 33.3},
                {"language": "JSON", "files": 2, "bytes": 16, "share_percent": 33.3},
                {"language": "Terraform", "files": 1, "bytes": 40, "share_percent": 16.7},
                {"language": "Markdown", "files": 1, "bytes": 4, "share_percent": 16.7},
            ]

            inventory = repo_inventory.build_inventory(root)
            json_text = repo_inventory.render_json(inventory)
            data = json.loads(json_text)
            items = data["deployment_and_ci"]
            self.assertEqual(data["summary"]["files_scanned"], len(expected) + len(ordinary))
            self.assertEqual(data["language_distribution"], languages)
            self.assertEqual(len(items), len(expected))
            self.assertEqual(
                {item["path"]: (item["category"], item["evidence"]) for item in items},
                {path: ("deployment", reason) for path, reason in expected.items()},
            )
            markdown = repo_inventory.render_markdown(inventory)
            for row in languages:
                self.assertIn(
                    f"| {row['language']} | {row['files']} | {row['bytes']} | {row['share_percent']:.1f}% |",
                    markdown,
                )
            section = markdown.split("## Deployment and CI\n", 1)[1].split("\n## Tests", 1)[0]
            for path, reason in expected.items():
                self.assertEqual(section.count(f"| {path} | deployment | {reason} |"), 1)
            for path in ordinary | ignored:
                self.assertNotIn(f"| {path} |", section)

            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(repo_inventory.render_json(repeated), json_text)
            self.assertEqual(repo_inventory.render_markdown(repeated), markdown)

    def test_pulumi_project_manifests_in_json_and_markdown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = {
                "Pulumi.yaml",
                "Pulumi.yml",
                "apps/web/Pulumi.yaml",
                "apps/api/Pulumi.yml",
                "infra/Pulumi.yaml",
            }
            ordinary = {
                "Pulumi.dev.yaml",
                "apps/api/Pulumi.yml.example",
                "examples/pulumi.yaml",
                "Pulumi.json",
            }
            stack = "infra/Pulumi.prod.yml"
            for path in projects | ordinary | {stack}:
                write_file(root, path)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            inventory = json.loads(output.getvalue())
            expected = {path: "Pulumi project configuration" for path in projects}
            expected[stack] = "configuration under infrastructure directory"
            expected["infra"] = "infrastructure or deployment directory name"
            self.assertEqual(
                {item["path"]: item["evidence"] for item in inventory["deployment_and_ci"]},
                expected,
            )

            markdown = repo_inventory.render_markdown(inventory)
            section = markdown.split("## Deployment and CI\n", 1)[1].split("\n## Tests", 1)[0]
            for path, reason in expected.items():
                self.assertIn(f"| {path} | deployment | {reason} |", section)
            for path in ordinary:
                self.assertNotIn(path, section)

    def test_helm_chart_manifest_is_explicit_deployment_evidence(self):
        charts = {"Chart.yaml", "services/web/Chart.yaml", "charts/api/Chart.yaml"}
        ordinary = {
            "Chart.yml", "lower/chart.yaml", "Chart.yaml.bak", "Chart.example.yaml",
            "services/web/values.yaml", "services/web/Chart.yml",
        }
        generic = {"charts/api/values.yaml", "charts/api/Chart.yml"}
        ignored = {"node_modules/pkg/Chart.yaml", ".git/Chart.yaml"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in charts | ordinary | generic | ignored:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            expected = {path: "Helm chart manifest" for path in charts}
            expected.update({
                path: "configuration under infrastructure directory" for path in generic
            })
            expected["charts"] = "infrastructure or deployment directory name"
            data = json.loads(repo_inventory.render_json(inventory))
            self.assertEqual(data["summary"]["files_scanned"], len(charts | ordinary | generic))
            self.assertEqual(
                {item["path"]: item["evidence"] for item in data["deployment_and_ci"]},
                expected,
            )
            markdown = repo_inventory.render_markdown(inventory)
            section = markdown.split("## Deployment and CI\n", 1)[1].split("\n## Tests", 1)[0]
            for path, reason in expected.items():
                self.assertIn(f"| {path} | deployment | {reason} |", section)
            for path in ordinary | ignored:
                self.assertNotIn(f"| {path} |", section)

    def test_wrangler_json_configurations_are_deployment_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wrangler = {
                "wrangler.toml",
                "wrangler.json",
                "wrangler.jsonc",
                "apps/api/wrangler.json",
                "apps/api/wrangler.jsonc",
            }
            ordinary = {
                "wrangler.jsonc.bak",
                "wrangler.example.json",
                "docs/wrangler.json.md",
            }
            for path in wrangler | ordinary:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)

            evidence = {
                item["path"]: (item["category"], item["evidence"])
                for item in inventory["deployment_and_ci"]
            }
            expected = {
                path: ("deployment", "deployment platform configuration")
                for path in wrangler
            }
            self.assertEqual(evidence, expected)

            markdown = repo_inventory.render_markdown(inventory)
            section = markdown.split("## Deployment and CI\n", 1)[1]
            section = section.split("\n## Tests", 1)[0]
            for path in wrangler:
                self.assertIn(f"| {path} | deployment | deployment platform configuration |", section)
            for path in ordinary:
                self.assertNotIn(path, section)

    def test_serverless_configuration_formats_are_deployment_evidence(self):
        extensions = ("yaml", "yml", "json", "toml", "js", "mjs", "cjs", "ts")
        configs = [f"serverless.{ext}" for ext in extensions]
        configs.extend(f"apps/api/Serverless.{ext.upper()}" for ext in extensions)
        excluded = [
            "serverless.json.bak", "apps/api/serverless.example.ts", "serverless.jsonc",
            "src/my-serverless.js", "node_modules/pkg/serverless.mjs",
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in configs + excluded:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            paths = sorted(configs, key=str.casefold)
            reason = "deployment platform configuration"
            data = json.loads(repo_inventory.render_json(inventory))
            self.assertEqual(
                data["deployment_and_ci"],
                [{"path": path, "category": "deployment", "evidence": reason} for path in paths],
            )
            markdown = repo_inventory.render_markdown(inventory)
            section = markdown.split("## Deployment and CI\n", 1)[1].split("\n## Tests", 1)[0]
            self.assertEqual(
                section.strip().splitlines()[2:],
                [f"| {path} | deployment | {reason} |" for path in paths],
            )

    def test_railway_configuration_formats_are_deployment_evidence(self):
        ordinary = {
            "src/railway.ts",
            "railway.ts",
            "railway.example.toml",
            "railway.json.example",
            "railway.ts.example",
            "apps/api/.railway/railway.ts",
        }
        variant_groups = [
            {"railway.json", "railway.toml", ".railway/railway.ts"},
            {"RAILWAY.JSON", "Railway.TOML"},
        ]
        for railway in variant_groups:
            with self.subTest(railway=sorted(railway)), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for path in railway | ordinary:
                    write_file(root, path)

                inventory = repo_inventory.build_inventory(root)

                evidence = {
                    item["path"]: (item["category"], item["evidence"])
                    for item in inventory["deployment_and_ci"]
                }
                expected = {
                    path: ("deployment", "deployment platform configuration")
                    for path in railway
                }
                self.assertEqual(evidence, expected)

                markdown = repo_inventory.render_markdown(inventory)
                section = markdown.split("## Deployment and CI\n", 1)[1]
                section = section.split("\n## Tests", 1)[0]
                for path in railway:
                    self.assertIn(
                        f"| {path} | deployment | deployment platform configuration |",
                        section,
                    )
                for path in ordinary:
                    self.assertNotIn(f"| {path} |", section)

    def test_python_requirements_manifests_exclude_requirements_documents(self):
        manifests = {
            "requirements.txt",
            "requirements-dev.in",
            "requirements.prod.txt",
            "requirements_test.txt",
            "requirements3.txt",
            "nested/Requirements.TXT",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in manifests | {
                "docs/RequirementsAnalysis.txt",
                "docs/RequirementsReview.txt",
                "requirementsdoc.in",
                "requirements.md",
            }:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)

            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in inventory["manifests"]},
                {path: "Python" for path in manifests},
            )

    def test_fsharp_program_entry_candidates_in_json_and_markdown(self):
        entries = ["Program.fs", "src/app/PROGRAM.FS", "src/cli/Program.cs"]
        excluded = ["Program.fs.bak", "OtherProgram.fs", "Program.fsi", "node_modules/Program.fs"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in entries + excluded:
                write_file(root, path)
            write_file(root, "src/app/App.fsproj")

            inventory = repo_inventory.build_inventory(root)
            data = json.loads(repo_inventory.render_json(inventory))
            reason = ".NET application entry filename"
            self.assertEqual(
                data["entry_candidates"],
                [{"path": path, "evidence": reason} for path in entries],
            )
            self.assertEqual(data["manifests"], [{"path": "src/app/App.fsproj", "ecosystem": ".NET"}])
            counts = {row["language"]: row["files"] for row in data["language_distribution"]}
            self.assertEqual(counts["F#"], 4)

            markdown = repo_inventory.render_markdown(inventory)
            for path in entries:
                self.assertIn(f"| {path} | {reason} |", markdown)
            for path in excluded:
                self.assertNotIn(f"| {path} | {reason} |", markdown)

    def test_dotnet_solution_manifests_include_slnx(self):
        manifests = {
            "src/app.csproj",
            "src/library.fsproj",
            "src/legacy.sln",
            "src/tools.vbproj",
            "modern.slnx",
            "nested/Modern.SLNX",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in manifests | {"solution.slnx.txt", "notes.txt"}:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)

            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in inventory["manifests"]},
                {path: ".NET" for path in manifests},
            )

    def test_nuget_central_package_manifests_in_json_and_markdown(self):
        manifests = {
            "Directory.Packages.props",
            "src/api/Directory.Packages.props",
            "lib/DIRECTORY.PACKAGES.PROPS",
            "src/api/app.csproj",
        }
        excluded = {"Directory.Build.props", "src/Directory.Packages.props.example"}
        lockfile = "src/api/packages.lock.json"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in manifests | excluded | {lockfile}:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            data = json.loads(repo_inventory.render_json(inventory))
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in data["manifests"]},
                {path: ".NET" for path in manifests},
            )
            self.assertEqual(data["lockfiles"], [{"path": lockfile, "ecosystem": ".NET"}])

            markdown = repo_inventory.render_markdown(inventory)
            for path in manifests:
                self.assertIn(f"| {path} | manifest | .NET |", markdown)
            self.assertIn(f"| {lockfile} | lockfile | .NET |", markdown)
            for path in excluded:
                self.assertNotIn(f"| {path} | manifest |", markdown)

    def test_dotnet_packages_config_in_json_and_markdown(self):
        manifests = {"packages.config", "src/Packages.Config", "src/app.csproj"}
        lockfile = "src/packages.lock.json"
        excluded = {
            "NuGet.Config", "packages.config.bak", "mypackages.config", "node_modules/packages.config",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in manifests | excluded | {lockfile}:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            data = json.loads(report)
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in data["manifests"]},
                {path: ".NET" for path in manifests},
            )
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in data["lockfiles"]},
                {lockfile: ".NET"},
            )
            markdown = repo_inventory.render_markdown(inventory)
            for path in manifests:
                self.assertIn(f"| {path} | manifest | .NET |", markdown)
            self.assertIn(f"| {lockfile} | lockfile | .NET |", markdown)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_dotnet_tool_manifests_in_json_and_markdown(self):
        manifests = {
            ".config/dotnet-tools.json",
            "dotnet-tools.json",
            "src/api/.config/DotNet-Tools.JSON",
            "src/api/app.csproj",
        }
        lockfile = "src/api/packages.lock.json"
        similar = {
            ".config/dotnet-tools.json.bak",
            ".config/dotnet-tools.local.json",
            "dotnet-tool.json",
            "my-dotnet-tools.json",
        }
        ignored = {"node_modules/pkg/.config/dotnet-tools.json", "vendor/dotnet-tools.json"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in manifests | similar | ignored | {lockfile}:
                write_file(root, path, "{}\n")

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            data = json.loads(report)
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in data["manifests"]},
                {path: ".NET" for path in manifests},
            )
            self.assertEqual(data["lockfiles"], [{"path": lockfile, "ecosystem": ".NET"}])

            markdown = repo_inventory.render_markdown(inventory)
            for path in manifests:
                self.assertIn(f"| {path} | manifest | .NET |", markdown)
            self.assertIn(f"| {lockfile} | lockfile | .NET |", markdown)
            for path in similar | ignored:
                self.assertNotIn(f"| {path} | manifest |", markdown)

            # Manifest evidence must not change how JSON files are counted.
            with mock.patch.dict(repo_inventory.MANIFEST_FILES):
                repo_inventory.MANIFEST_FILES.pop("dotnet-tools.json", None)
                unclassified = repo_inventory.build_inventory(root)
            self.assertEqual(inventory["language_distribution"], unclassified["language_distribution"])

            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_zig_manifests_in_json_and_markdown(self):
        manifests = [
            {"path": "build.zig.zon", "ecosystem": "Zig"},
            {"path": "go.mod", "ecosystem": "Go"},
            {"path": "lib/BUILD.Zig.ZON", "ecosystem": "Zig"},
        ]
        excluded = ["data.zon", "build.zig.zon.bak", "mybuild.zig.zon", "vendor/build.zig.zon"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for item in reversed(manifests):
                write_file(root, item["path"])
            for path in excluded + ["src/main.zig"]:
                write_file(root, path)

            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            inventory = json.loads(output.getvalue())
            self.assertEqual(inventory["manifests"], manifests)
            languages = {item["language"]: item["files"] for item in inventory["language_distribution"]}
            self.assertEqual(languages["Zig"], 1)

            markdown = repo_inventory.render_markdown(inventory)
            rows = [line for line in markdown.splitlines() if " | manifest | " in line]
            self.assertEqual(
                rows,
                [f"| {item['path']} | manifest | {item['ecosystem']} |" for item in manifests],
            )

    def test_clojure_deps_edn_manifests_in_json_and_markdown(self):
        manifests = {"deps.edn", "lib/DEPS.EDN", "nested/deps.edn"}
        excluded = {
            "data.edn",
            "deps.edn.bak",
            "mydeps.edn",
            "nested/deps.edn~",
            "vendor/deps.edn",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in manifests | excluded:
                write_file(root, path, "{:paths [\"src\"]}\n")

            inventories = []
            for _ in range(2):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(
                        repo_inventory.main([str(root), "--format", "json"]), 0
                    )
                inventories.append(json.loads(output.getvalue()))
            # Repeated inventory output is stable.
            self.assertEqual(inventories[0]["manifests"], inventories[1]["manifests"])
            inventory = inventories[0]
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in inventory["manifests"]},
                {path: "Clojure" for path in manifests},
            )
            self.assertEqual(inventory["lockfiles"], [])

            markdown = repo_inventory.render_markdown(inventory)
            for path in manifests:
                self.assertIn(f"| {path} | manifest | Clojure |", markdown)
            for path in excluded:
                self.assertNotIn(f"| {path} | manifest |", markdown)
                self.assertNotIn(f"| {path} | lockfile |", markdown)

    def test_leiningen_project_clj_manifests_in_json_and_markdown(self):
        fixtures = [
            ("project.clj", 12),
            ("lib/PROJECT.CLJ", 12),
            ("apps/worker/project.clj", 12),
            ("deps.edn", 12),
            ("lib/DEPS.EDN", 12),
            ("src/core.clj", 12),
            ("project.clj.bak", 12),
            ("myproject.clj", 12),
            ("apps/worker/project.clj~", 12),
            ("vendor/project.clj", 12),
            ("node_modules/demo/project.clj", 12),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, fixtures)
        inventory = json.loads(rendered_json)
        self.assertEqual(
            {item["path"]: item["ecosystem"] for item in inventory["manifests"]},
            {
                "project.clj": "Clojure",
                "lib/PROJECT.CLJ": "Clojure",
                "apps/worker/project.clj": "Clojure",
                "deps.edn": "Clojure",
                "lib/DEPS.EDN": "Clojure",
            },
        )
        self.assertEqual(inventory["lockfiles"], [])
        clojure = next(
            row for row in inventory["language_distribution"] if row["language"] == "Clojure"
        )
        self.assertEqual(clojure["files"], 5)
        for path in ("project.clj", "lib/PROJECT.CLJ", "apps/worker/project.clj"):
            self.assertIn(f"| {path} | manifest | Clojure |", markdown)
        for path in ("project.clj.bak", "myproject.clj", "apps/worker/project.clj~", "vendor/project.clj", "node_modules/demo/project.clj"):
            self.assertNotIn(f"| {path} | manifest |", markdown)
            self.assertNotIn(f"| {path} | lockfile |", markdown)

    def test_named_cabal_manifests_in_json_and_markdown(self):
        paths = [
            "demo.cabal", "lib/Utils.CABAL", "stack.yaml.lock", "src/Main.hs",
            ".cabal", "lib/demo.cabal.bak", "cabal.project", "notcabal",
            "node_modules/vendor/ignored.cabal",
        ]
        outputs = []
        for order in (paths, reversed(paths)):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for path in order:
                    write_file(root, path, "data")
                inventory = repo_inventory.build_inventory(root)
                inventory["root"] = "."
                outputs.append(
                    (repo_inventory.render_json(inventory), repo_inventory.render_markdown(inventory))
                )

        self.assertEqual(outputs[0], outputs[1])
        rendered_json, markdown = outputs[0]
        data = json.loads(rendered_json)
        self.assertEqual(data["manifests"], [
            {"path": "demo.cabal", "ecosystem": "Haskell Cabal"},
            {"path": "lib/Utils.CABAL", "ecosystem": "Haskell Cabal"},
        ])
        self.assertEqual(data["lockfiles"], [{"path": "stack.yaml.lock", "ecosystem": "Haskell Stack"}])
        self.assertEqual(data["language_distribution"], [
            {"language": "Haskell", "files": 1, "bytes": 4, "share_percent": 100.0},
        ])
        self.assertEqual(
            [line for line in markdown.splitlines() if "| manifest |" in line or "| lockfile |" in line],
            [
                "| demo.cabal | manifest | Haskell Cabal |",
                "| lib/Utils.CABAL | manifest | Haskell Cabal |",
                "| stack.yaml.lock | lockfile | Haskell Stack |",
            ],
        )

    def test_go_workspace_manifests_in_json_and_markdown(self):
        manifests = {"go.work", "nested/go.work", "app/go.mod", "lib/go.mod"}
        lockfiles = {
            "lib/go.sum", "go.work.sum", "nested/go.work.sum", "app/GO.WORK.SUM",
        }
        lookalikes = {
            "go.work.bak", "nested/notgo.work", "go.work.sum.bak", "nested/notgo.work.sum",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in manifests | lockfiles | lookalikes:
                write_file(root, path)

            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            inventory = json.loads(output.getvalue())
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in inventory["manifests"]},
                {path: "Go" for path in manifests},
            )
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in inventory["lockfiles"]},
                {path: "Go" for path in lockfiles},
            )

            markdown = repo_inventory.render_markdown(inventory)
            for path in manifests:
                self.assertIn(f"| {path} | manifest | Go |", markdown)
            for path in lockfiles:
                self.assertIn(f"| {path} | lockfile | Go |", markdown)
            for path in lookalikes:
                self.assertNotIn(f"| {path} | manifest |", markdown)
                self.assertNotIn(f"| {path} | lockfile |", markdown)

    def test_gradle_caches_are_pruned_without_hiding_project_files(self):
        project = [
            ("build.gradle", 10),
            ("app/settings.gradle.kts", 20),
            ("gradle/libs.versions.toml", 30),
            ("gradle/wrapper/gradle-wrapper.properties", 40),
            ("gradle/wrapper/gradle-wrapper.jar", 50),
            (".gradle-notes/main.py", 60),
            ("app/src/Main.java", 70),
        ]
        cache = [
            (".gradle/Main.java", 100),
            (".gradle/build.gradle", 100),
            ("app/.gradle/main.py", 100),
            ("app/.gradle/gradle.lockfile", 100),
        ]
        baseline = json.loads(assert_inventory_order_independent(self, project)[0])
        inventory = json.loads(assert_inventory_order_independent(self, project + cache)[0])

        self.assertEqual(inventory["summary"]["files_scanned"], len(project))
        self.assertEqual(inventory["ignored_directories"], [".gradle", "app/.gradle"])
        self.assertEqual(inventory["summary"]["ignored_directories"], 2)
        for field in ("top_level_structure", "language_distribution", "manifests",
                      "lockfiles", "entry_candidates"):
            with self.subTest(field=field):
                self.assertEqual(inventory[field], baseline[field])

    def test_jekyll_caches_are_pruned_without_hiding_site_files(self):
        project = [
            ("_config.yml", 10),
            ("_posts/2024-01-01-hello.md", 20),
            ("site/_config.yml", 30),
            ("site/index.md", 40),
            ("docs/.jekyll-cache", 50),
            (".jekyll-cache-notes/notes.md", 60),
        ]
        cache = [
            (".jekyll-cache/index.html", 100),
            (".jekyll-cache/main.py", 100),
            ("site/.jekyll-cache/index.html", 100),
            ("site/.jekyll-cache/main.py", 100),
        ]
        baseline_json, baseline_markdown = assert_inventory_order_independent(
            self, project
        )
        inventory_json, markdown = assert_inventory_order_independent(
            self, project + cache
        )
        baseline = json.loads(baseline_json)
        inventory = json.loads(inventory_json)

        self.assertEqual(inventory["summary"]["files_scanned"], len(project))
        self.assertEqual(
            inventory["ignored_directories"], [".jekyll-cache", "site/.jekyll-cache"]
        )
        self.assertEqual(inventory["summary"]["ignored_directories"], 2)
        for key, value in baseline["summary"].items():
            if key != "ignored_directories":
                with self.subTest(summary=key):
                    self.assertEqual(inventory["summary"][key], value)
        for field in ("top_level_structure", "language_distribution", "manifests",
                      "lockfiles", "entry_candidates"):
            with self.subTest(field=field):
                self.assertEqual(inventory[field], baseline[field])
        for relative_path, _size in cache:
            self.assertNotIn(relative_path, inventory_json)
            self.assertNotIn(relative_path, markdown)
        self.assertIn("- `.jekyll-cache`", markdown)
        self.assertIn("- `site/.jekyll-cache`", markdown)
        self.assertNotIn("- `.jekyll-cache`", baseline_markdown)

    def test_yardoc_caches_are_pruned_without_hiding_ruby_files(self):
        project = [
            (".yardopts", 10),
            ("lib/app.rb", 120),
            ("spec/app_spec.rb", 80),
            ("gems/core/lib/core.rb", 90),
            ("docs/.yardoc", 50),
            (".yardoc-notes/notes.md", 60),
        ]
        cache = [
            (".yardoc/checksums", 100),
            (".yardoc/objects/root.dat", 100),
            (".yardoc/index.html", 100),
            ("gems/core/.yardoc/checksums", 100),
            ("gems/core/.yardoc/helper.py", 100),
        ]
        baseline_json, baseline_markdown = assert_inventory_order_independent(
            self, project
        )
        inventory_json, markdown = assert_inventory_order_independent(
            self, project + cache
        )
        baseline = json.loads(baseline_json)
        inventory = json.loads(inventory_json)

        self.assertEqual(inventory["summary"]["files_scanned"], len(project))
        self.assertEqual(
            inventory["ignored_directories"], [".yardoc", "gems/core/.yardoc"]
        )
        self.assertEqual(inventory["summary"]["ignored_directories"], 2)
        for key, value in baseline["summary"].items():
            if key != "ignored_directories":
                with self.subTest(summary=key):
                    self.assertEqual(inventory["summary"][key], value)
        for field in (
            "top_level_structure",
            "language_distribution",
            "manifests",
            "lockfiles",
            "entry_candidates",
            "tests",
            "documentation",
        ):
            with self.subTest(field=field):
                self.assertEqual(inventory[field], baseline[field])
        languages = {
            entry["language"]: entry["files"]
            for entry in inventory["language_distribution"]
        }
        self.assertEqual(languages.get("Ruby"), 3)
        self.assertIn("spec/app_spec.rb", evidence_paths(inventory, "tests"))
        self.assertIn("docs/.yardoc", inventory_json)
        self.assertIn(".yardopts", inventory_json)
        self.assertIn(".yardoc-notes", inventory_json)
        self.assertIn(f"- Files scanned: {len(project)}", markdown)
        for relative_path, _size in cache:
            self.assertNotIn(relative_path, inventory_json)
            self.assertNotIn(relative_path, markdown)
        self.assertIn("- `.yardoc`", markdown)
        self.assertIn("- `gems/core/.yardoc`", markdown)
        self.assertNotIn("- `.yardoc`", baseline_markdown)

    def test_gradle_settings_manifests_in_json_and_markdown(self):
        manifests = [
            "app/build.gradle.kts",
            "build.gradle",
            "included/settings.gradle",
            "settings.gradle",
            "settings.gradle.kts",
            "tools/settings.gradle.kts",
            "Workspace/Settings.Gradle.KTS",
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in reversed(manifests):
                write_file(root, path)
            write_file(root, "gradle.lockfile")

            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            inventory = json.loads(output.getvalue())
            self.assertEqual(
                inventory["manifests"],
                [{"path": path, "ecosystem": "Gradle"} for path in manifests],
            )
            self.assertEqual(
                inventory["lockfiles"],
                [{"path": "gradle.lockfile", "ecosystem": "Gradle"}],
            )
            self.assertEqual(
                {item["language"]: item["files"] for item in inventory["language_distribution"]},
                {"Groovy": 3, "Kotlin": 4},
            )

            markdown = repo_inventory.render_markdown(inventory)
            self.assertEqual(
                [line for line in markdown.splitlines() if line.endswith(" | Gradle |")],
                [f"| {path} | manifest | Gradle |" for path in manifests]
                + ["| gradle.lockfile | lockfile | Gradle |"],
            )

    def test_gradle_version_catalog_is_manifest_evidence(self):
        manifests = [
            "gradle/libs.versions.toml",
            "services/api/Gradle/Libs.Versions.TOML",
            "tools/gradle/libs.versions.toml",
        ]
        excluded = (
            "libs.versions.toml",
            "mygradle/libs.versions.toml",
            "gradle/custom-versions.toml",
            "gradle/libs.versions.toml.bak",
            "gradle/libs.versions.toml.example",
            "node_modules/gradle/libs.versions.toml",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in manifests + list(excluded):
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            self.assertEqual(
                json.loads(report)["manifests"],
                [{"path": path, "ecosystem": "Gradle"} for path in manifests],
            )
            self.assertEqual(json.loads(report)["lockfiles"], [])
            markdown = repo_inventory.render_markdown(inventory)
            section = markdown.split("## Manifests and lockfiles\n", 1)[1].split("\n## ", 1)[0]
            self.assertEqual(
                [line for line in section.splitlines() if line.startswith("|")],
                [
                    "| Path | Kind | Ecosystem |",
                    "| --- | --- | --- |",
                    "| gradle/libs.versions.toml | manifest | Gradle |",
                    "| services/api/Gradle/Libs.Versions.TOML | manifest | Gradle |",
                    "| tools/gradle/libs.versions.toml | manifest | Gradle |",
                ],
            )
            for path in excluded:
                self.assertNotIn(f"| {path} |", section)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_gradle_version_catalog_is_classified_by_relative_path(self):
        # A repository checked out into a directory named ``gradle`` must not
        # treat its root-level libs.versions.toml as gradle/libs.versions.toml.
        manifests = [
            "gradle/libs.versions.toml",
            "services/api/Gradle/Libs.Versions.TOML",
            "tools/gradle/libs.versions.toml",
        ]
        excluded = (
            "libs.versions.toml",
            "services/api/libs.versions.toml",
            "mygradle/libs.versions.toml",
            "gradle/custom-versions.toml",
            "gradle/libs.versions.toml.bak",
            "gradle/libs.versions.toml.example",
            "node_modules/gradle/libs.versions.toml",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "gradle"
            for path in manifests + list(excluded):
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            self.assertEqual(
                json.loads(report)["manifests"],
                [{"path": path, "ecosystem": "Gradle"} for path in manifests],
            )
            self.assertEqual(json.loads(report)["lockfiles"], [])
            markdown = repo_inventory.render_markdown(inventory)
            section = markdown.split("## Manifests and lockfiles\n", 1)[1].split("\n## ", 1)[0]
            self.assertEqual(
                [line for line in section.splitlines() if line.startswith("|")],
                [
                    "| Path | Kind | Ecosystem |",
                    "| --- | --- | --- |",
                    "| gradle/libs.versions.toml | manifest | Gradle |",
                    "| services/api/Gradle/Libs.Versions.TOML | manifest | Gradle |",
                    "| tools/gradle/libs.versions.toml | manifest | Gradle |",
                ],
            )
            for path in excluded:
                self.assertNotIn(f"| {path} |", section)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_gradle_settings_exclude_lookalikes_and_ignored_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in (
                "settings.gradle.bak",
                "nested/settings.gradle.kts.example",
                "notsettings.gradle",
                "nested/custom.settings.gradle.kts",
                "build/settings.gradle",
                "nested/vendor/settings.gradle.kts",
            ):
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            self.assertEqual(inventory["manifests"], [])
            self.assertEqual(inventory["lockfiles"], [])
            self.assertEqual(inventory["ignored_directories"], ["build", "nested/vendor"])

    def test_crystal_shards_files_in_json_and_markdown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in (
                "shard.yml", "shard.lock", "app/Shard.YML", "app/SHARD.Lock",
                "shard.yml.bak", "app/shard.lock.bak", "shards.yml", "shard.yaml",
                "other-shard.lock", "vendor/shard.yml", "app/build/shard.lock",
                "go.mod", "go.sum",
            ):
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            data = json.loads(report)
            self.assertEqual(data["manifests"], [
                {"path": "app/Shard.YML", "ecosystem": "Crystal Shards"},
                {"path": "go.mod", "ecosystem": "Go"},
                {"path": "shard.yml", "ecosystem": "Crystal Shards"},
            ])
            self.assertEqual(data["lockfiles"], [
                {"path": "app/SHARD.Lock", "ecosystem": "Crystal Shards"},
                {"path": "go.sum", "ecosystem": "Go"},
                {"path": "shard.lock", "ecosystem": "Crystal Shards"},
            ])
            markdown = repo_inventory.render_markdown(inventory)
            rows = [
                line for line in markdown.splitlines()
                if " | manifest | " in line or " | lockfile | " in line
            ]
            self.assertEqual(rows, [
                f"| {item['path']} | {kind} | {item['ecosystem']} |"
                for kind in ("manifest", "lockfile")
                for item in data[kind + "s"]
            ])
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_bundler_gems_rb_files_in_json_and_markdown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in (
                "gems.rb", "gems.locked", "app/Gems.RB", "app/GEMS.Locked",
                "Gemfile", "Gemfile.lock", "lib/app.rb",
                "gems.rb.bak", "app/gems.locked.bak", "gem.rb", "gems.lock",
                "my-gems.rb", "vendor/gems.rb", "app/build/gems.locked",
            ):
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            data = json.loads(report)
            self.assertEqual(data["manifests"], [
                {"path": "app/Gems.RB", "ecosystem": "Ruby"},
                {"path": "Gemfile", "ecosystem": "Ruby"},
                {"path": "gems.rb", "ecosystem": "Ruby"},
            ])
            self.assertEqual(data["lockfiles"], [
                {"path": "app/GEMS.Locked", "ecosystem": "Ruby"},
                {"path": "Gemfile.lock", "ecosystem": "Ruby"},
                {"path": "gems.locked", "ecosystem": "Ruby"},
            ])
            self.assertEqual(
                [(item["language"], item["files"]) for item in data["language_distribution"]],
                [("Ruby", 5)],
            )
            markdown = repo_inventory.render_markdown(inventory)
            rows = [
                line for line in markdown.splitlines()
                if " | manifest | " in line or " | lockfile | " in line
            ]
            self.assertEqual(rows, [
                f"| {item['path']} | {kind} | {item['ecosystem']} |"
                for kind in ("manifest", "lockfile")
                for item in data[kind + "s"]
            ])
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_nix_flake_files_in_json_and_markdown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in (
                "nested/FLAKE.lock", "nested/Flake.NIX", "flake.nix", "flake.lock",
                "default.nix", "flake.lock.bak", "notflake.nix", "vendor/flake.nix",
                "vendor/flake.lock", "go.mod", "go.sum",
            ):
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            data = json.loads(report)
            self.assertEqual(data["manifests"], [
                {"path": "flake.nix", "ecosystem": "Nix"},
                {"path": "go.mod", "ecosystem": "Go"},
                {"path": "nested/Flake.NIX", "ecosystem": "Nix"},
            ])
            self.assertEqual(data["lockfiles"], [
                {"path": "flake.lock", "ecosystem": "Nix"},
                {"path": "go.sum", "ecosystem": "Go"},
                {"path": "nested/FLAKE.lock", "ecosystem": "Nix"},
            ])
            markdown = repo_inventory.render_markdown(inventory)
            for kind in ("manifest", "lockfile"):
                for item in data[kind + "s"]:
                    self.assertIn(f"| {item['path']} | {kind} | {item['ecosystem']} |", markdown)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_sbt_build_manifests_in_json_and_markdown(self):
        manifests = [
            ("app/build.gradle.kts", "Gradle"),
            ("build.gradle", "Gradle"),
            ("build.sbt", "sbt"),
            ("modules/core/Build.SBT", "sbt"),
            ("pom.xml", "Maven"),
            ("samples/build.sbt", "sbt"),
        ]
        lockfile = "gradle.lockfile"
        excluded = (
            "build.sbt.bak",
            "nested/notbuild.sbt",
            "nested/build.sbt.example",
            "project/plugins.sbt",
            "build/build.sbt",
            "nested/target/Build.SBT",
            "node_modules/build.sbt",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path, _ in reversed(manifests):
                write_file(root, path)
            for path in excluded + (lockfile,):
                write_file(root, path)
            write_file(root, "src/Main.scala", "object Main {}\n")

            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            inventory = json.loads(output.getvalue())
            self.assertEqual(
                inventory["manifests"],
                [{"path": path, "ecosystem": ecosystem} for path, ecosystem in manifests],
            )
            self.assertEqual(
                inventory["lockfiles"],
                [{"path": lockfile, "ecosystem": "Gradle"}],
            )
            self.assertEqual(
                inventory["ignored_directories"],
                ["build", "nested/target", "node_modules"],
            )
            self.assertEqual(
                [item["files"] for item in inventory["language_distribution"]
                 if item["language"] == "Scala"],
                [1],
            )

            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(repo_inventory.main([str(root), "--format", "markdown"]), 0)
            markdown = output.getvalue()
            evidence = markdown.split("## Manifests and lockfiles", 1)[1].split("\n## ", 1)[0]
            self.assertEqual(
                [
                    line for line in evidence.splitlines()
                    if " | manifest | " in line or " | lockfile | " in line
                ],
                [f"| {path} | manifest | {ecosystem} |" for path, ecosystem in manifests]
                + [f"| {lockfile} | lockfile | Gradle |"],
            )
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(inventory, json.loads(repo_inventory.render_json(repeated)))
            self.assertEqual(markdown.strip(), repo_inventory.render_markdown(repeated).strip())

    def test_bazel_module_files_in_json_and_markdown(self):
        manifests = {"MODULE.bazel", "nested/MODULE.bazel", "app/module.BAZEL"}
        lockfiles = {"MODULE.bazel.lock", "nested/MODULE.bazel.lock"}
        lookalikes = {
            "MODULE.bazel.bak", "nested/notMODULE.bazel",
            "MODULE.bazel.lock.bak", "nested/MODULE.bazel.lock.example",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in manifests | lockfiles | lookalikes | {"go.mod", "go.sum"}:
                write_file(root, path)

            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            inventory = json.loads(output.getvalue())
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in inventory["manifests"]},
                {**{path: "Bazel" for path in manifests}, "go.mod": "Go"},
            )
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in inventory["lockfiles"]},
                {**{path: "Bazel" for path in lockfiles}, "go.sum": "Go"},
            )

            markdown = repo_inventory.render_markdown(inventory)
            for path in manifests:
                self.assertIn(f"| {path} | manifest | Bazel |", markdown)
            for path in lockfiles:
                self.assertIn(f"| {path} | lockfile | Bazel |", markdown)
            for path in lookalikes:
                self.assertNotIn(f"| {path} | manifest |", markdown)
                self.assertNotIn(f"| {path} | lockfile |", markdown)

    def test_renv_lockfiles_in_json_and_markdown(self):
        expected = {"renv.lock": "R", "analysis/RENV.Lock": "R", "uv.lock": "Python"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in (*expected, "renv.lock.bak", "notrenv.lock", "node_modules/renv.lock"):
                write_file(root, path)

            def inventory_json():
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
                return output.getvalue()

            first = inventory_json()
            self.assertEqual(first, inventory_json())
            inventory = json.loads(first)
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in inventory["lockfiles"]},
                expected,
            )
            markdown = repo_inventory.render_markdown(inventory)
            for path, ecosystem in expected.items():
                self.assertIn(f"| {path} | lockfile | {ecosystem} |", markdown)

    def test_pnpm_workspace_manifests_in_json_and_markdown(self):
        manifests = {
            "pnpm-workspace.yaml",
            "nested/pnpm-workspace.yaml",
            "apps/web/package.json",
            "package.json",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in manifests | {
                "apps/web/pnpm-lock.yaml",
                "pnpm-workspace.yaml.bak",
                "nested/not-pnpm-workspace.yaml",
            }:
                write_file(root, path)

            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            inventory = json.loads(output.getvalue())
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in inventory["manifests"]},
                {
                    "pnpm-workspace.yaml": "pnpm",
                    "nested/pnpm-workspace.yaml": "pnpm",
                    "apps/web/package.json": "Node.js",
                    "package.json": "Node.js",
                },
            )
            self.assertEqual(evidence_paths(inventory, "lockfiles"), {"apps/web/pnpm-lock.yaml"})

            markdown = repo_inventory.render_markdown(inventory)
            for path in ("pnpm-workspace.yaml", "nested/pnpm-workspace.yaml"):
                self.assertIn(f"| {path} | manifest | pnpm |", markdown)
            self.assertIn("| apps/web/pnpm-lock.yaml | lockfile | pnpm |", markdown)
            self.assertNotIn("| pnpm-workspace.yaml.bak | manifest |", markdown)
            self.assertNotIn("| nested/not-pnpm-workspace.yaml | manifest |", markdown)

    def test_npm_shrinkwrap_is_npm_lockfile_evidence(self):
        cases = {
            "shrinkwrap alone": {"npm-shrinkwrap.json", "apps/web/npm-shrinkwrap.json"},
            "both npm lockfiles": {"package-lock.json", "npm-shrinkwrap.json"},
            "unrelated filename": set(),
        }
        for case, lockfiles in cases.items():
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary_directory:
                root = Path(temporary_directory)
                write_file(root, "src/npm-shrinkwrap.json.bak", "{}\n")
                for path in lockfiles:
                    write_file(root, path, "{}\n")

                inventory = repo_inventory.build_inventory(root)

                self.assertEqual(evidence_paths(inventory, "lockfiles"), lockfiles)
                self.assertEqual({item["ecosystem"] for item in inventory["lockfiles"]}, {"npm"} if lockfiles else set())

    def test_deno_lock_is_deno_lockfile_evidence(self):
        cases = {
            "root lockfile": ("deno.lock", "deno.lock"),
            "nested uppercase lockfile": ("app/DENO.LOCK", "app/DENO.LOCK"),
        }
        for case, (rel_path, expected_path) in cases.items():
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary_directory:
                root = Path(temporary_directory)
                write_file(root, "deno.json", "{}\n")
                write_file(root, "pnpm-lock.yaml", "lockfileVersion: 9\n")
                write_file(root, "deno.lock.example", "{}\n")
                write_file(root, "custom.lock", "{}\n")
                write_file(root, rel_path, "{}\n")

                inventory = repo_inventory.build_inventory(root)
                rendered_json = json.loads(repo_inventory.render_json(inventory))
                markdown = repo_inventory.render_markdown(inventory)

                expected_locks = {expected_path: "Deno", "pnpm-lock.yaml": "pnpm"}
                self.assertEqual(
                    {item["path"]: item["ecosystem"] for item in inventory["lockfiles"]},
                    expected_locks,
                )
                self.assertEqual(
                    {item["path"]: item["ecosystem"] for item in rendered_json["lockfiles"]},
                    expected_locks,
                )
                self.assertEqual(evidence_paths(inventory, "manifests"), {"deno.json"})
                self.assertIn(f"| {expected_path} | lockfile | Deno |", markdown)
                self.assertIn("| pnpm-lock.yaml | lockfile | pnpm |", markdown)
                self.assertIn("| deno.json | manifest | Deno |", markdown)
                self.assertNotIn("| deno.lock.example | lockfile |", markdown)
                self.assertNotIn("| custom.lock | lockfile |", markdown)

    def test_terraform_lock_hcl_is_terraform_lockfile_evidence(self):
        cases = {
            "root lockfile": (".terraform.lock.hcl", ".terraform.lock.hcl"),
            "nested uppercase lockfile": (
                "infra/prod/.TERRAFORM.LOCK.HCL",
                "infra/prod/.TERRAFORM.LOCK.HCL",
            ),
        }
        for case, (rel_path, expected_path) in cases.items():
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary_directory:
                root = Path(temporary_directory)
                write_file(root, "infra/main.tf", 'terraform {}\n')
                write_file(root, "pnpm-lock.yaml", "lockfileVersion: 9\n")
                write_file(root, "terraform.lock.hcl", "# missing leading dot\n")
                write_file(root, ".terraform.lock.hcl.bak", "# backup\n")
                write_file(root, "custom.terraform.lock.hcl", "# suffix lookalike\n")
                write_file(root, "node_modules/pkg/.terraform.lock.hcl", "# ignored\n")
                write_file(root, rel_path, "# lockfile\n")

                inventory = repo_inventory.build_inventory(root)
                rendered_json = json.loads(repo_inventory.render_json(inventory))
                markdown = repo_inventory.render_markdown(inventory)

                expected_locks = {
                    expected_path: "Terraform",
                    "pnpm-lock.yaml": "pnpm",
                }
                self.assertEqual(
                    {item["path"]: item["ecosystem"] for item in inventory["lockfiles"]},
                    expected_locks,
                )
                self.assertEqual(
                    {
                        item["path"]: item["ecosystem"]
                        for item in rendered_json["lockfiles"]
                    },
                    expected_locks,
                )
                self.assertIn(
                    "infra/main.tf", evidence_paths(inventory, "deployment_and_ci")
                )
                self.assertIn(
                    f"| {expected_path} | lockfile | Terraform |", markdown
                )
                self.assertIn("| pnpm-lock.yaml | lockfile | pnpm |", markdown)
                self.assertNotIn("| terraform.lock.hcl | lockfile |", markdown)
                self.assertNotIn("| .terraform.lock.hcl.bak | lockfile |", markdown)
                self.assertNotIn("| custom.terraform.lock.hcl | lockfile |", markdown)
                self.assertNotIn(
                    "| node_modules/pkg/.terraform.lock.hcl | lockfile |", markdown
                )

    def test_pep751_pylock_files_are_python_lockfile_evidence(self):
        lockfiles = {
            "app/PYLOCK.TEST.TOML": "Python",
            "Pipfile.lock": "Python",
            "poetry.lock": "Python",
            "project/pylock.ci.toml": "Python",
            "pylock.toml": "Python",
            "uv.lock": "Python",
        }
        manifests = {"pyproject.toml": "Python"}
        excluded = {
            "pylock..toml",
            "pylock.ci.toml.bak",
            "pylock.md",
        }
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            for path in set(lockfiles) | set(manifests) | excluded:
                write_file(root, path)

            json_stdout = io.StringIO()
            with redirect_stdout(json_stdout):
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            inventory = json.loads(json_stdout.getvalue())

            self.assertEqual(
                inventory["summary"]["files_scanned"],
                len(lockfiles) + len(manifests) + len(excluded),
            )
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in inventory["manifests"]},
                manifests,
            )
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in inventory["lockfiles"]},
                lockfiles,
            )
            self.assertEqual(
                [item["path"] for item in inventory["lockfiles"]],
                [
                    "app/PYLOCK.TEST.TOML",
                    "Pipfile.lock",
                    "poetry.lock",
                    "project/pylock.ci.toml",
                    "pylock.toml",
                    "uv.lock",
                ],
            )
            self.assertEqual(
                evidence_paths(inventory, "documentation"),
                {"pylock.md"},
            )

            markdown_stdout = io.StringIO()
            with redirect_stdout(markdown_stdout):
                self.assertEqual(
                    repo_inventory.main([str(root), "--format", "markdown"]), 0
                )
            markdown = markdown_stdout.getvalue()
            section = markdown.split("## Manifests and lockfiles\n", 1)[1]
            section = section.split("\n## Entry candidates", 1)[0]
            table_lines = [line for line in section.splitlines() if line.startswith("|")]
            self.assertEqual(
                table_lines,
                [
                    "| Path | Kind | Ecosystem |",
                    "| --- | --- | --- |",
                    "| pyproject.toml | manifest | Python |",
                    "| app/PYLOCK.TEST.TOML | lockfile | Python |",
                    "| Pipfile.lock | lockfile | Python |",
                    "| poetry.lock | lockfile | Python |",
                    "| project/pylock.ci.toml | lockfile | Python |",
                    "| pylock.toml | lockfile | Python |",
                    "| uv.lock | lockfile | Python |",
                ],
            )
            for path in excluded:
                self.assertNotIn(path, section)

    def test_conda_lock_yml_is_conda_lockfile_evidence(self):
        files = [
            ("conda-lock.yml", 10),
            ("env/CONDA-LOCK.YML", 20),
            ("services/api/Conda-Lock.yml", 30),
            ("environment.yml", 40),
            ("pyproject.toml", 50),
            ("conda-lock.yml.bak", 60),
            ("conda-lock.yaml", 70),
            ("my-conda-lock.yml", 80),
            ("conda-lock.yml.example", 90),
            (".conda-lock.yml", 100),
            ("node_modules/conda-lock.yml", 110),
            ("vendor/conda-lock.yml", 120),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 10)
        self.assertEqual(data["ignored_directories"], ["node_modules", "vendor"])
        self.assertEqual(
            {item["path"]: item["ecosystem"] for item in data["manifests"]},
            {"environment.yml": "Python", "pyproject.toml": "Python"},
        )
        self.assertEqual(
            {item["path"]: item["ecosystem"] for item in data["lockfiles"]},
            {
                "conda-lock.yml": "Conda",
                "env/CONDA-LOCK.YML": "Conda",
                "services/api/Conda-Lock.yml": "Conda",
            },
        )
        self.assertEqual(
            [item["path"] for item in data["lockfiles"]],
            [
                "conda-lock.yml",
                "env/CONDA-LOCK.YML",
                "services/api/Conda-Lock.yml",
            ],
        )
        self.assertEqual(
            {item["language"]: item["files"] for item in data["language_distribution"]},
            {"YAML": 7, "TOML": 1},
        )
        section = markdown.split("## Manifests and lockfiles\n", 1)[1]
        section = section.split("\n## Entry candidates", 1)[0]
        table_lines = [line for line in section.splitlines() if line.startswith("|")]
        self.assertEqual(
            table_lines,
            [
                "| Path | Kind | Ecosystem |",
                "| --- | --- | --- |",
                "| environment.yml | manifest | Python |",
                "| pyproject.toml | manifest | Python |",
                "| conda-lock.yml | lockfile | Conda |",
                "| env/CONDA-LOCK.YML | lockfile | Conda |",
                "| services/api/Conda-Lock.yml | lockfile | Conda |",
            ],
        )
        for path in (
            "conda-lock.yml.bak",
            "conda-lock.yaml",
            "my-conda-lock.yml",
            "conda-lock.yml.example",
            ".conda-lock.yml",
            "node_modules/conda-lock.yml",
            "vendor/conda-lock.yml",
        ):
            self.assertNotIn(path, section)

    def test_stack_lockfiles_are_exact_dependency_evidence(self):
        lockfiles = {
            "apps/service/stack.yaml.lock": "Haskell Stack",
            "packages/lib/STACK.YAML.LOCK": "Haskell Stack",
            "pnpm-lock.yaml": "pnpm",
            "stack.yaml.lock": "Haskell Stack",
        }
        manifests = {"pyproject.toml": "Python"}
        excluded = {
            "stack.yaml",
            "stack.yml.lock",
            "custom-stack.yaml.lock",
            "stack.yaml.lock.bak",
            "stack.yaml.lock.example",
            "other.yaml.lock",
            "node_modules/stack.yaml.lock",
            "build/stack.yaml.lock",
        }
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            for path in set(lockfiles) | set(manifests) | excluded:
                write_file(root, path)

            def render(format_name):
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(
                        repo_inventory.main([str(root), "--format", format_name]), 0
                    )
                return output.getvalue()

            json_output = render("json")
            inventory = json.loads(json_output)
            self.assertEqual(
                [(item["path"], item["ecosystem"]) for item in inventory["lockfiles"]],
                list(lockfiles.items()),
            )
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in inventory["manifests"]},
                manifests,
            )
            markdown = render("markdown")
            section = markdown.split("## Manifests and lockfiles\n", 1)[1]
            section = section.split("\n## Entry candidates", 1)[0]
            self.assertEqual(
                [line for line in section.splitlines() if line.startswith("|")],
                [
                    "| Path | Kind | Ecosystem |",
                    "| --- | --- | --- |",
                    "| pyproject.toml | manifest | Python |",
                    "| apps/service/stack.yaml.lock | lockfile | Haskell Stack |",
                    "| packages/lib/STACK.YAML.LOCK | lockfile | Haskell Stack |",
                    "| pnpm-lock.yaml | lockfile | pnpm |",
                    "| stack.yaml.lock | lockfile | Haskell Stack |",
                ],
            )
            self.assertEqual(render("json"), json_output)
            self.assertEqual(render("markdown"), markdown)

    def test_exact_containerfile_names_are_container_build_evidence(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            build_files = {"Containerfile", "services/api/CONTAINERFILE"}
            excluded_files = {
                "Containerfile.md",
                ".containerignore",
                "services/api/.containerignore",
            }
            for path in build_files | excluded_files:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)

            self.assertEqual(
                evidence_paths(inventory, "deployment_and_ci"), build_files
            )
            languages = {
                item["language"]: item["files"]
                for item in inventory["language_distribution"]
            }
            self.assertEqual(languages.get("Dockerfile"), 2)

    def test_named_dockerfiles_are_container_build_evidence(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "Dockerfile", "x" * 10)
            write_file(root, "docker/build.Dockerfile", "x" * 20)
            write_file(root, "docker/lint.dockerfile", "x" * 30)
            write_file(root, "services/api/API.DOCKERFILE", "x" * 40)
            write_file(root, "main.py", "x" * 100)
            write_file(root, ".Dockerfile", "x" * 11)
            write_file(root, ".dockerignore", "x" * 12)
            write_file(root, "docker/build.Dockerfile.dockerignore", "x" * 13)
            write_file(root, "docker/build.Dockerfile.bak", "x" * 14)
            write_file(root, "node_modules/vendor.Dockerfile", "x" * 500)

            inventory = repo_inventory.build_inventory(root)
            data = json.loads(repo_inventory.render_json(inventory))
            build_files = {
                "Dockerfile",
                "docker/build.Dockerfile",
                "docker/lint.dockerfile",
                "services/api/API.DOCKERFILE",
            }
            self.assertEqual(evidence_paths(inventory, "deployment_and_ci"), build_files)
            self.assertEqual(
                [item["path"] for item in data["deployment_and_ci"]],
                sorted(build_files, key=str.casefold),
            )
            expected = [
                {"language": "Dockerfile", "files": 4, "bytes": 100, "share_percent": 80.0},
                {"language": "Python", "files": 1, "bytes": 100, "share_percent": 20.0},
            ]
            self.assertEqual(data["language_distribution"], expected)
            markdown = repo_inventory.render_markdown(inventory)
            for path in build_files:
                self.assertIn(path, markdown)
            for row in expected:
                self.assertIn(
                    f"| {row['language']} | {row['files']} | {row['bytes']} | {row['share_percent']}% |",
                    markdown,
                )

    def test_dockerfile_ignore_sidecars_are_not_deployment_evidence(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            build_files = {"Dockerfile", "Dockerfile.prod"}
            ignore_files = {
                ".dockerignore",
                "Dockerfile.dockerignore",
                "Dockerfile.prod.dockerignore",
                "services/api/DockerFile.Dev.DockerIgnore",
            }
            for path in build_files | ignore_files:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)

            self.assertEqual(
                inventory["summary"]["files_scanned"], len(build_files | ignore_files)
            )
            self.assertEqual(evidence_paths(inventory, "deployment_and_ci"), build_files)

    def test_only_direct_workflow_yaml_files_are_ci_evidence(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workflows = {
                ".github/workflows/ci.yml",
                ".github/workflows/release.yaml",
            }
            non_workflows = {
                ".github/workflows/README.md",
                ".github/workflows/fixtures/nested.yml",
            }
            for path in workflows | non_workflows:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)

            self.assertEqual(
                inventory["summary"]["files_scanned"],
                len(workflows | non_workflows),
            )
            self.assertEqual(
                evidence_paths(inventory, "deployment_and_ci"), workflows
            )
            self.assertIn(
                ".github/workflows/README.md",
                evidence_paths(inventory, "documentation"),
            )

    def test_root_drone_configuration_is_ci_evidence(self):
        expected = {
            ".drone.yml": ("ci", "Drone CI configuration"),
            ".github/workflows/ci.yml": ("ci", "GitHub Actions workflow"),
            "compose.yaml": ("deployment", "container composition file"),
        }
        ordinary = {
            "services/api/.drone.yml",
            ".drone.yml.bak",
            ".drone.yaml",
            "drone.yml",
            ".drone.yml.example",
            "node_modules/pkg/.drone.yml",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in expected.keys() | ordinary:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            data = json.loads(repo_inventory.render_json(inventory))
            self.assertEqual(
                {item["path"]: (item["category"], item["evidence"]) for item in data["deployment_and_ci"]},
                expected,
            )
            markdown = repo_inventory.render_markdown(inventory)
            section = markdown.split("## Deployment and CI\n", 1)[1].split("\n## Tests", 1)[0]
            for path, (category, evidence) in expected.items():
                self.assertIn(f"| {path} | {category} | {evidence} |", section)
            for path in ordinary:
                self.assertNotIn(f"| {path} |", section)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(data, json.loads(repo_inventory.render_json(repeated)))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_drone_root_filename_is_case_sensitive(self):
        for name in (".DRONE.YML", ".Drone.yml"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                write_file(root, name)
                self.assertEqual(repo_inventory.build_inventory(root)["deployment_and_ci"], [])

    def test_only_root_circleci_configs_are_ci_evidence(self):
        for config_name in ("config.yml", "config.yaml"):
            with self.subTest(config_name=config_name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                config = ".circleci/" + config_name
                ordinary = {
                    ".circleci/README.md",
                    ".circleci/scripts/build.sh",
                    ".circleci/fixtures/example.json",
                    ".circleci/fixtures/config.yml",
                    "examples/.circleci/config.yml",
                }
                expected = {
                    config: ("ci", "CircleCI configuration"),
                    ".github/workflows/ci.yml": ("ci", "GitHub Actions workflow"),
                    "compose.yaml": ("deployment", "container composition file"),
                }
                for path in ordinary | expected.keys():
                    write_file(root, path)

                inventory = repo_inventory.build_inventory(root)
                data = json.loads(repo_inventory.render_json(inventory))
                by_path = {
                    item["path"]: (item["category"], item["evidence"])
                    for item in data["deployment_and_ci"]
                }
                self.assertEqual(by_path, expected)

                markdown = repo_inventory.render_markdown(inventory)
                section = markdown.split("## Deployment and CI\n", 1)[1]
                section = section.split("\n## Tests", 1)[0]
                for path, (category, evidence) in expected.items():
                    self.assertIn(f"| {path} | {category} | {evidence} |", section)
                for path in ordinary:
                    self.assertNotIn(path, section)
                self.assertIn(".circleci/README.md", evidence_paths(inventory, "documentation"))

    def test_only_root_travis_yml_is_ci_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in (
                ".travis.yml",
                "examples/.travis.yml",
                ".travis.yml.bak",
                "travis.yml",
                ".travis.yaml",
                "infra/.travis.yml",
                "vendor/.travis.yml",
            ):
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)

        data = json.loads(repo_inventory.render_json(inventory))
        self.assertIn("vendor", data["ignored_directories"])
        expected = [
            (".travis.yml", "ci", "Travis CI configuration filename"),
            ("infra", "deployment", "infrastructure or deployment directory name"),
            ("infra/.travis.yml", "deployment", "configuration under infrastructure directory"),
        ]
        self.assertEqual(
            [(item["path"], item["category"], item["evidence"]) for item in data["deployment_and_ci"]],
            expected,
        )
        markdown = repo_inventory.render_markdown(inventory)
        section = markdown.split("## Deployment and CI\n", 1)[1].split("\n## Tests", 1)[0]
        self.assertEqual(
            section.strip().splitlines()[2:],
            [f"| {path} | {category} | {evidence} |" for path, category, evidence in expected],
        )

    def test_travis_root_filename_is_case_sensitive(self):
        for name in (".Travis.yml", ".travis.YML"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                write_file(root, name)
                self.assertEqual(repo_inventory.build_inventory(root)["deployment_and_ci"], [])

    def test_cirrus_ci_configuration_only_at_root(self):
        files = [
            (".cirrus.yml", 1), (".github/workflows/.cirrus.yml", 2),
            ("infra/.cirrus.yml", 3), ("docs/.cirrus.yml", 4),
            ("cirrus.yml", 5), (".cirrus.yml.bak", 6), (".cirrus.yaml", 7),
            ("node_modules/.cirrus.yml", 99),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        expected = [
            (".cirrus.yml", "ci", "Cirrus CI configuration"),
            (".github/workflows/.cirrus.yml", "ci", "GitHub Actions workflow"),
            ("infra", "deployment", "infrastructure or deployment directory name"),
            ("infra/.cirrus.yml", "deployment", "configuration under infrastructure directory"),
        ]
        self.assertEqual(data["deployment_and_ci"], [
            {"path": path, "category": category, "evidence": evidence}
            for path, category, evidence in expected
        ])
        section = markdown.split("## Deployment and CI\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(section.strip().splitlines(), [
            "| Path | Category | Evidence |",
            "| --- | --- | --- |",
            *(f"| {path} | {category} | {evidence} |" for path, category, evidence in expected),
        ])
        self.assertEqual(data["language_distribution"], [
            {"language": "YAML", "files": 6, "bytes": 22, "share_percent": 100.0},
        ])
        self.assertIn("| YAML | 6 | 22 | 100.0% |", markdown)

    def test_only_root_woodpecker_files_are_ci_evidence(self):
        paths = (
            ".woodpecker.yml", ".woodpecker.yaml",
            "examples/.woodpecker.yml", "examples/.woodpecker.yaml",
            "woodpecker.yml", "woodpecker.yaml",
            ".woodpecker.yml.bak", ".woodpecker.yaml.bak",
            "node_modules/pkg/.woodpecker.yml", "vendor/.woodpecker.yaml",
            ".github/workflows/check.yml", "infra/main.tf",
        )
        expected_rows = [
            (".github/workflows/check.yml", "ci", "GitHub Actions workflow"),
            (".woodpecker.yaml", "ci", "Woodpecker CI configuration"),
            (".woodpecker.yml", "ci", "Woodpecker CI configuration"),
            ("infra", "deployment", "infrastructure or deployment directory name"),
            ("infra/main.tf", "deployment", "Terraform configuration"),
        ]
        for order in (paths, paths[::-1]):
            with self.subTest(first=order[0]), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for path in order:
                    write_file(root, path, "x")

                inventory = repo_inventory.build_inventory(root)
                data = json.loads(repo_inventory.render_json(inventory))
                self.assertEqual(data["language_distribution"], [
                    {"language": "YAML", "files": 7, "bytes": 7, "share_percent": 87.5},
                    {"language": "Terraform", "files": 1, "bytes": 1, "share_percent": 12.5},
                ])
                self.assertEqual(data["deployment_and_ci"], [
                    {"path": path, "category": category, "evidence": evidence}
                    for path, category, evidence in expected_rows
                ])
                markdown = repo_inventory.render_markdown(inventory)
                section = markdown.split("## Deployment and CI\n", 1)[1].split("\n## Tests", 1)[0]
                self.assertEqual(section.strip().splitlines(), [
                    "| Path | Category | Evidence |", "| --- | --- | --- |",
                    *(f"| {path} | {category} | {evidence} |" for path, category, evidence in expected_rows),
                ])

    def test_buildkite_default_pipeline_paths_are_ci_evidence(self):
        default_paths = {
            stem + suffix
            for stem in ("buildkite", ".buildkite/pipeline", "buildkite/pipeline")
            for suffix in (".yml", ".yaml", ".json")
        }
        # Matched by filename at any depth before the default paths were added.
        nested_filename = "services/api/buildkite.yml"
        unrelated_paths = {
            "docs/pipeline.yml",
            "pipeline.yml",
            ".buildkite/README.md",
            ".buildkite/deploy.yml",
            ".buildkite/fixtures/pipeline.yml",
            "buildkite/fixtures/pipeline.json",
            "examples/.buildkite/pipeline.yml",
            "examples/buildkite.json",
        }

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            for relative_path in default_paths | {nested_filename} | unrelated_paths:
                write_file(root, relative_path)

            inventory = repo_inventory.build_inventory(root)

        ci_evidence = {
            item["path"]: item["evidence"]
            for item in inventory["deployment_and_ci"]
            if item["category"] == "ci"
        }
        expected = {path: "Buildkite pipeline configuration" for path in default_paths}
        expected[nested_filename] = "CI configuration filename"
        self.assertEqual(ci_evidence, expected)

    def test_ignored_directories_are_pruned_from_all_evidence(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "src/main.py", "print('kept')\n")
            ignored_files = (
                ".next/server/app.js",
                ".git/config",
                ".venv/lib/ghost.py",
                "build/generated.py",
                "dist/bundle.js",
                "node_modules/pkg/index.js",
                "vendor/library.rb",
            )
            for relative_path in ignored_files:
                write_file(root, relative_path, "ignored\n")

            inventory = repo_inventory.build_inventory(root)
            serialised = repo_inventory.render_json(inventory)

            for relative_path in ignored_files:
                self.assertNotIn(relative_path, serialised)
            self.assertEqual(inventory["summary"]["files_scanned"], 1)
            self.assertEqual(
                set(inventory["ignored_directories"]),
                {".next", ".git", ".venv", "build", "dist", "node_modules", "vendor"},
            )
            self.assertEqual(
                inventory["language_distribution"][0]["language"], "Python"
            )
            self.assertEqual(inventory["language_distribution"][0]["files"], 1)

    def test_python_virtualenv_with_pyvenv_cfg_is_pruned(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "app.ts", "export const ok = true;\n")
            pruned_files = (
                "venv/pyvenv.cfg",
                "venv/lib/site-packages/demo/__init__.py",
                "venv/lib/site-packages/demo/__main__.py",
                "services/api/venv/pyvenv.cfg",
                "services/api/venv/lib/site-packages/pkg/main.py",
                "env/pyvenv.cfg",
                "env/lib/site-packages/other/__main__.py",
            )
            for relative_path in pruned_files:
                write_file(root, relative_path, "ignored\n")

            inventory = repo_inventory.build_inventory(root)
            serialised = repo_inventory.render_json(inventory)

            for relative_path in pruned_files:
                self.assertNotIn(relative_path, serialised)
            self.assertEqual(inventory["summary"]["files_scanned"], 1)
            self.assertEqual(inventory["summary"]["ignored_directories"], 3)
            self.assertEqual(
                set(inventory["ignored_directories"]),
                {"env", "services/api/venv", "venv"},
            )
            self.assertEqual(
                [item["path"] for item in inventory["top_level_structure"]],
                ["app.ts", "services"],
            )
            self.assertEqual(
                [
                    (item["language"], item["files"], item["share_percent"])
                    for item in inventory["language_distribution"]
                ],
                [("TypeScript", 1, 100.0)],
            )
            self.assertEqual(
                inventory["entry_candidates"],
                [{"path": "app.ts", "evidence": "common application entry filename"}],
            )
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("- `venv`", markdown)
            self.assertIn("- `services/api/venv`", markdown)
            self.assertIn("- `env`", markdown)

    def test_ordinary_venv_directory_without_pyvenv_cfg_is_preserved(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "app.ts", "export const ok = true;\n")
            write_file(root, "venv/helper.py", "def helper():\n    return 1\n")
            write_file(root, "venv/main.py", "print('hello')\n")
            write_file(
                root,
                "nested/venv/pyvenv.cfg/not_a_marker.py",
                "VALUE = 1\n",
            )

            inventory = repo_inventory.build_inventory(root)

            self.assertEqual(inventory["ignored_directories"], [])
            self.assertEqual(inventory["summary"]["files_scanned"], 4)
            self.assertEqual(inventory["summary"]["ignored_directories"], 0)
            top_level = {
                item["path"]: item["files"]
                for item in inventory["top_level_structure"]
            }
            self.assertEqual(top_level["venv"], 2)
            self.assertEqual(
                [
                    (item["language"], item["files"], item["share_percent"])
                    for item in inventory["language_distribution"]
                ],
                [("Python", 3, 75.0), ("TypeScript", 1, 25.0)],
            )
            self.assertEqual(
                evidence_paths(inventory, "entry_candidates"),
                {"app.ts", "venv/main.py"},
            )

    def test_cli_supports_json_and_markdown_output(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "README.md", "# Fixture\n")

            json_stdout = io.StringIO()
            with redirect_stdout(json_stdout):
                exit_code = repo_inventory.main([str(root), "--format", "json"])
            self.assertEqual(exit_code, 0)
            json_payload = json.loads(json_stdout.getvalue())
            self.assertEqual(json_payload["root"], str(root.resolve()))
            self.assertIn("documentation", json_payload)

            markdown_stdout = io.StringIO()
            with redirect_stdout(markdown_stdout):
                exit_code = repo_inventory.main(
                    [str(root), "--format", "markdown"]
                )
            self.assertEqual(exit_code, 0)
            markdown = markdown_stdout.getvalue()
            self.assertIn("# Repository inventory", markdown)
            self.assertIn("## Language distribution", markdown)
            self.assertIn("## Deployment and CI", markdown)
            self.assertIn("README.md", markdown)


    def test_markdown_escapes_pipes_and_flattens_newlines_while_json_preserves_them(self):
        raw_evidence = "A|B\nC"
        inventory = {
            "schema_version": 1,
            "root": "/synthetic/repo",
            "summary": {
                "files_scanned": 1,
                "directories_scanned": 0,
                "ignored_directories": 0,
            },
            "top_level_structure": [],
            "language_distribution": [],
            "manifests": [],
            "lockfiles": [],
            "entry_candidates": [],
            "data_and_migrations": [],
            "deployment_and_ci": [],
            "tests": [],
            "documentation": [
                {
                    "path": "docs/notes.md",
                    "type": "markdown",
                    "evidence": raw_evidence,
                }
            ],
            "ignored_directories": [],
            "ignored_directory_names": [],
        }

        markdown = repo_inventory.render_markdown(inventory)
        doc_section = markdown.split("## Documentation\n\n", 1)[1].split("\n\n## ", 1)[0]
        table_lines = [line for line in doc_section.splitlines() if line.startswith("|")]
        self.assertEqual(len(table_lines), 3)
        data_row = table_lines[2]
        cells = [
            cell.strip()
            for cell in re.split(r"(?<!\\)\|", data_row.strip().strip("|"))
        ]
        self.assertEqual(cells, ["docs/notes.md", "markdown", r"A\|B C"])

        parsed_json = json.loads(repo_inventory.render_json(inventory))
        self.assertEqual(parsed_json["documentation"][0]["evidence"], raw_evidence)

    def test_markdown_escape_normalizes_cr_and_crlf_line_breaks(self):
        cases = [
            ("A|B\nC", r"A\|B C"),
            ("A|B\r\nC", r"A\|B C"),
            ("A|B\rC", r"A\|B C"),
            ("A|B\r\nC\nD\rE", r"A\|B C D E"),
        ]
        for raw_evidence, expected_cell in cases:
            with self.subTest(raw_evidence=raw_evidence):
                inventory = {
                    "schema_version": 1,
                    "root": "/synthetic/repo",
                    "summary": {
                        "files_scanned": 1,
                        "directories_scanned": 0,
                        "ignored_directories": 0,
                    },
                    "top_level_structure": [],
                    "language_distribution": [],
                    "manifests": [],
                    "lockfiles": [],
                    "entry_candidates": [],
                    "data_and_migrations": [],
                    "deployment_and_ci": [],
                    "tests": [],
                    "documentation": [
                        {
                            "path": "docs/notes.md",
                            "type": "markdown",
                            "evidence": raw_evidence,
                        }
                    ],
                    "ignored_directories": [],
                    "ignored_directory_names": [],
                }

                markdown = repo_inventory.render_markdown(inventory)
                doc_section = markdown.split("## Documentation\n\n", 1)[1].split("\n\n## ", 1)[0]
                table_lines = [line for line in doc_section.splitlines() if line.startswith("|")]
                self.assertEqual(len(table_lines), 3)
                data_row = table_lines[2]
                cells = [
                    cell.strip()
                    for cell in re.split(r"(?<!\\)\|", data_row.strip().strip("|"))
                ]
                self.assertEqual(cells, ["docs/notes.md", "markdown", expected_cell])

                parsed_json = json.loads(repo_inventory.render_json(inventory))
                self.assertEqual(parsed_json["documentation"][0]["evidence"], raw_evidence)

    def test_language_distribution_counts_javascript_and_typescript_modules(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "index.cjs", "x" * 10)
            write_file(root, "entry.mjs", "x" * 20)
            write_file(root, "config.cts", "x" * 30)
            write_file(root, "module.MTS", "x" * 40)
            write_file(root, "types.ts", "x" * 50)
            write_file(root, "unknown.xyz", "x" * 60)

            inventory = repo_inventory.build_inventory(root)
            self.assertEqual(
                inventory["language_distribution"],
                [
                    {"language": "TypeScript", "files": 3, "bytes": 120, "share_percent": 60.0},
                    {"language": "JavaScript", "files": 2, "bytes": 30, "share_percent": 40.0},
                ],
            )

    def test_language_distribution_counts_jupyter_notebooks(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "analysis.ipynb", "x" * 10)
            write_file(root, "notebooks/explore.IPYNB", "x" * 20)
            write_file(root, "app.py", "x" * 30)
            write_file(root, "data.json", "x" * 40)
            write_file(root, "analysis.ipynb.bak", "x" * 5)
            write_file(root, ".ipynb_checkpoints/analysis-checkpoint.ipynb", "x" * 5)
            write_file(root, "notebooks/.ipynb_checkpoints/explore-checkpoint.ipynb", "x" * 5)
            write_file(root, "node_modules/.ipynb_checkpoints/ignored.ipynb", "x" * 5)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            distribution = [
                {"language": "Jupyter Notebook", "files": 2, "bytes": 30, "share_percent": 50.0},
                {"language": "JSON", "files": 1, "bytes": 40, "share_percent": 25.0},
                {"language": "Python", "files": 1, "bytes": 30, "share_percent": 25.0},
            ]
            self.assertEqual(inventory["summary"]["files_scanned"], 5)
            self.assertEqual(json.loads(report)["language_distribution"], distribution)
            markdown = repo_inventory.render_markdown(inventory)
            for row in distribution:
                self.assertIn(
                    f"| {row['language']} | {row['files']} | {row['bytes']} | {row['share_percent']}% |",
                    markdown,
                )
            self.assertEqual(
                set(inventory["ignored_directories"]),
                {".ipynb_checkpoints", "notebooks/.ipynb_checkpoints", "node_modules"},
            )
            self.assertNotIn("analysis-checkpoint.ipynb", markdown)
            self.assertNotIn("explore-checkpoint.ipynb", markdown)
            language_section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
            self.assertEqual(
                [line for line in language_section.splitlines() if line.startswith("|")],
                [
                    "| Language | Files | Bytes | Share of recognized files |",
                    "| --- | --- | --- | --- |",
                    "| Jupyter Notebook | 2 | 30 | 50.0% |",
                    "| JSON | 1 | 40 | 25.0% |",
                    "| Python | 1 | 30 | 25.0% |",
                ],
            )
            self.assertNotIn("analysis.ipynb.bak", language_section)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_language_distribution_counts_graphql_files(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "schema.graphql", "x" * 10)
            write_file(root, "src/api/queries.GQL", "x" * 20)
            write_file(root, "services/ops/schema.GraphQL", "x" * 30)
            write_file(root, "src/main/resources/graphql/schema.graphqls", "x" * 40)
            write_file(root, "src/main/resources/graphql/types/user.gqls", "x" * 50)
            write_file(root, "services/ops/admin.GraphQLs", "x" * 60)
            write_file(root, "src/api/types.GQLS", "x" * 70)
            write_file(root, "src/client.ts", "x" * 100)
            write_file(root, "schema.graphql.bak", "x" * 5)
            write_file(root, "schema.graphqls.bak", "x" * 5)
            write_file(root, "src/api/types.gqls.bak", "x" * 5)
            write_file(root, "node_modules/generated.graphql", "x" * 5)
            write_file(root, "target/classes/graphql/schema.graphqls", "x" * 5)
            write_file(root, "build/generated/types.gqls", "x" * 5)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            distribution = [
                {"language": "GraphQL", "files": 7, "bytes": 280, "share_percent": 87.5},
                {"language": "TypeScript", "files": 1, "bytes": 100, "share_percent": 12.5},
            ]
            self.assertEqual(json.loads(report)["language_distribution"], distribution)
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| GraphQL | 7 | 280 | 87.5% |", markdown)
            self.assertIn("| TypeScript | 1 | 100 | 12.5% |", markdown)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_language_distribution_counts_htm_files_as_html(self):
        files = [
            ("home.htm", 10),
            ("pages/About.HTM", 20),
            ("index.html", 30),
            ("src/util.ts", 40),
            ("home.htm.bak", 5),
            ("notes.htmx", 5),
            ("notes.ht", 5),
            ("node_modules/pkg/index.htm", 5),
            ("build/out.htm", 5),
        ]
        reports = []
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            for ordered in (files, files[::-1]):
                for name, size in ordered:
                    write_file(root, name, "x" * size)

                inventory = repo_inventory.build_inventory(root)
                self.assertEqual(inventory["summary"]["files_scanned"], 7)
                self.assertEqual(evidence_paths(inventory, "entry_candidates"), {"index.html"})
                self.assertEqual(evidence_paths(inventory, "documentation"), set())
                report = repo_inventory.render_json(inventory)
                self.assertEqual(
                    json.loads(report)["language_distribution"],
                    [
                        {"language": "HTML", "files": 3, "bytes": 60, "share_percent": 75.0},
                        {"language": "TypeScript", "files": 1, "bytes": 40, "share_percent": 25.0},
                    ],
                )
                markdown = repo_inventory.render_markdown(inventory)
                section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
                self.assertEqual(
                    [line for line in section.splitlines() if line.startswith("|")],
                    [
                        "| Language | Files | Bytes | Share of recognized files |",
                        "| --- | --- | --- | --- |",
                        "| HTML | 3 | 60 | 75.0% |",
                        "| TypeScript | 1 | 40 | 25.0% |",
                    ],
                )
                reports.append((report, markdown))
                shutil.rmtree(root)
        self.assertEqual(reports[0], reports[1])

    def test_language_distribution_counts_fortran_files(self):
        for python_bytes in (15, 40):
            with self.subTest(python_bytes=python_bytes), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                write_file(root, "main.f90", "x" * 10)
                write_file(root, "src/solver.F90", "x" * 20)
                write_file(root, "app.py", "x" * python_bytes)
                write_file(root, "main.f901", "x" * 5)
                write_file(root, "main.f90.bak", "x" * 7)
                write_file(root, "src/solver.F90.example", "x" * 9)
                write_file(root, "node_modules/generated.f90", "x" * 50)
                write_file(root, "vendor/generated.F90", "x" * 60)

                inventory = repo_inventory.build_inventory(root)
                self.assertEqual(inventory["summary"]["files_scanned"], 6)
                self.assertEqual(
                    json.loads(repo_inventory.render_json(inventory))["language_distribution"],
                    [
                        {"language": "Fortran", "files": 2, "bytes": 30, "share_percent": 66.7},
                        {"language": "Python", "files": 1, "bytes": python_bytes, "share_percent": 33.3},
                    ],
                )
                markdown = repo_inventory.render_markdown(inventory)
                section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
                self.assertEqual(
                    [line for line in section.splitlines() if line.startswith("|")],
                    [
                        "| Language | Files | Bytes | Share of recognized files |",
                        "| --- | --- | --- | --- |",
                        "| Fortran | 2 | 30 | 66.7% |",
                        f"| Python | 1 | {python_bytes} | 33.3% |",
                    ],
                )

    def test_language_distribution_counts_modern_fortran_suffixes(self):
        files = [
            ("main.f90", 10),
            ("src/solver.F90", 20),
            ("math.f95", 3),
            ("src/math.F95", 5),
            ("mesh.f03", 7),
            ("src/mesh.F03", 11),
            ("grid.f08", 13),
            ("src/grid.F08", 17),
            ("app.py", 200),
            ("src/client.ts", 40),
            ("math.f951", 50),
            ("mesh.f03x", 51),
            ("grid.f089", 52),
            ("math.f95.bak", 53),
            ("mesh.F03.orig", 54),
            ("grid.f08.example", 55),
            ("node_modules/generated.f95", 56),
            ("vendor/generated.F03", 57),
            (".git/generated.f08", 58),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 16)
        self.assertEqual(
            data["language_distribution"],
            [
                {"language": "Fortran", "files": 8, "bytes": 86, "share_percent": 80.0},
                {"language": "Python", "files": 1, "bytes": 200, "share_percent": 10.0},
                {"language": "TypeScript", "files": 1, "bytes": 40, "share_percent": 10.0},
            ],
        )
        self.assertIn("| Fortran | 8 | 86 | 80.0% |", markdown)
        self.assertIn("| Python | 1 | 200 | 10.0% |", markdown)
        self.assertIn("| TypeScript | 1 | 40 | 10.0% |", markdown)

    def test_language_distribution_counts_plantuml_sources(self):
        files = [
            ("overview.pu", 11),
            ("docs/flows/login.PUML", 19),
            ("docs/notes.puml.md", 7),
            (".pu", 5),
            ("docs/.puml", 5),
            ("overview.pu.bak", 5),
            ("docs/login.puml.png", 5),
            ("node_modules/pkg/ignored.puml", 5),
            (".git/ignored.pu", 5),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        self.assertEqual(
            json.loads(rendered_json)["language_distribution"],
            [
                {"language": "PlantUML", "files": 2, "bytes": 30, "share_percent": 66.7},
                {"language": "Markdown", "files": 1, "bytes": 7, "share_percent": 33.3},
            ],
        )
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| PlantUML | 2 | 30 | 66.7% |",
            "| Markdown | 1 | 7 | 33.3% |",
        ])

    def test_language_distribution_counts_julia_files(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "src/model.jl", "x" * 10)
            write_file(root, "scripts/solve.JL", "x" * 20)
            write_file(root, "app.py", "x" * 40)
            write_file(root, "src/model.jl.bak", "x" * 5)
            write_file(root, "node_modules/pkg/model.jl", "x" * 5)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            distribution = [
                {"language": "Julia", "files": 2, "bytes": 30, "share_percent": 66.7},
                {"language": "Python", "files": 1, "bytes": 40, "share_percent": 33.3},
            ]
            self.assertEqual(json.loads(report)["language_distribution"], distribution)
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| Julia | 2 | 30 | 66.7% |", markdown)
            self.assertIn("| Python | 1 | 40 | 33.3% |", markdown)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_language_distribution_counts_haskell_files(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "src/Main.hs", "x" * 10)
            write_file(root, "lib/Literate.LHS", "x" * 20)
            write_file(root, "app.py", "x" * 40)
            write_file(root, "src/Main.hs.bak", "x" * 5)
            write_file(root, "src/Main.hs.example", "x" * 5)
            write_file(root, "node_modules/pkg/Main.hs", "x" * 5)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            distribution = [
                {"language": "Haskell", "files": 2, "bytes": 30, "share_percent": 66.7},
                {"language": "Python", "files": 1, "bytes": 40, "share_percent": 33.3},
            ]
            self.assertEqual(inventory["summary"]["files_scanned"], 5)
            self.assertEqual(json.loads(report)["language_distribution"], distribution)
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| Haskell | 2 | 30 | 66.7% |", markdown)
            self.assertIn("| Python | 1 | 40 | 33.3% |", markdown)
            language_section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
            self.assertEqual(
                [line for line in language_section.splitlines() if line.startswith("|")],
                [
                    "| Language | Files | Bytes | Share of recognized files |",
                    "| --- | --- | --- | --- |",
                    "| Haskell | 2 | 30 | 66.7% |",
                    "| Python | 1 | 40 | 33.3% |",
                ],
            )
            self.assertNotIn("Main.hs.bak", language_section)
            self.assertNotIn("Main.hs.example", language_section)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_language_distribution_counts_haskell_boot_files(self):
        files = [
            ("src/Main.hs", 10),
            ("lib/Literate.LHS", 20),
            ("src/A.hs-boot", 30),
            ("lib/B.LHS-BOOT", 40),
            ("app.py", 200),
            (".hs-boot", 5),
            ("lib/.lhs-boot", 5),
            ("src/A.hs-boot.bak", 5),
            ("lib/B.lhs-boot.example", 5),
            ("src/A.hi-boot", 5),
            ("src/A.o-boot", 5),
            ("node_modules/pkg/A.hs-boot", 5),
            ("vendor/pkg/B.lhs-boot", 5),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        self.assertEqual(
            json.loads(rendered_json)["language_distribution"],
            [
                {"language": "Haskell", "files": 4, "bytes": 100, "share_percent": 80.0},
                {"language": "Python", "files": 1, "bytes": 200, "share_percent": 20.0},
            ],
        )
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(
            [line for line in section.splitlines() if line.startswith("|")],
            [
                "| Language | Files | Bytes | Share of recognized files |",
                "| --- | --- | --- | --- |",
                "| Haskell | 4 | 100 | 80.0% |",
                "| Python | 1 | 200 | 20.0% |",
            ],
        )

    def test_language_distribution_counts_python_stubs(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "server.py", "x" * 10)
            write_file(root, "src/worker.PYI", "x" * 20)
            write_file(root, "defs.pyi", "x" * 30)
            write_file(root, "module.pyi.example", "x" * 40)
            write_file(root, "other.js", "x" * 50)

            write_file(root, "node_modules/ignored.pyi", "x" * 60)

            inventory = repo_inventory.build_inventory(root)
            distribution = [
                {"language": "Python", "files": 3, "bytes": 60, "share_percent": 75.0},
                {"language": "JavaScript", "files": 1, "bytes": 50, "share_percent": 25.0},
            ]
            self.assertEqual(inventory["summary"]["files_scanned"], 5)
            self.assertEqual(
                json.loads(repo_inventory.render_json(inventory))["language_distribution"],
                distribution,
            )
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| Python | 3 | 60 | 75.0% |", markdown)
            self.assertIn("| JavaScript | 1 | 50 | 25.0% |", markdown)

    def test_language_distribution_counts_razor_views_and_components(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "Pages/Home.RaZoR", "x" * 10)
            write_file(root, "Views/Home/Index.CsHtml", "x" * 20)
            write_file(root, "Pages/Home.razor.cs", "x" * 40)
            write_file(root, "Index.cshtml.bak", "x")
            write_file(root, "node_modules/Hidden.razor", "x")

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            self.assertEqual(json.loads(report)["language_distribution"], [
                {"language": "Razor", "files": 2, "bytes": 30, "share_percent": 66.7},
                {"language": "C#", "files": 1, "bytes": 40, "share_percent": 33.3},
            ])
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| Razor | 2 | 30 | 66.7% |", markdown)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_language_distribution_counts_heex_templates(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            for name in ("app.ex", "test.exs", "view.eex", "page.heex", "lib/home.html.HEEx"):
                write_file(root, name, "x" * 10)
            write_file(root, "index.html", "x" * 20)
            write_file(root, "page.heex.bak", "x")
            write_file(root, "node_modules/view.heex", "x")

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            self.assertEqual(inventory["summary"]["files_scanned"], 7)
            self.assertEqual(json.loads(report)["language_distribution"], [
                {"language": "Elixir", "files": 5, "bytes": 50, "share_percent": 83.3},
                {"language": "HTML", "files": 1, "bytes": 20, "share_percent": 16.7},
            ])
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| Elixir | 5 | 50 | 83.3% |", markdown)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_language_distribution_counts_ocaml_files(self):
        files = [
            ("src/lexer.ml", 11),
            ("nested/signature.MLI", 19),
            ("src/main.py", 15),
            ("src/lexer.ml.bak", 40),
            ("src/lexer.ml2", 40),
            ("vendor/generated.ml", 40),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 5)
        self.assertEqual(data["language_distribution"], [
            {"language": "OCaml", "files": 2, "bytes": 30, "share_percent": 66.7},
            {"language": "Python", "files": 1, "bytes": 15, "share_percent": 33.3},
        ])
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| OCaml | 2 | 30 | 66.7% |",
            "| Python | 1 | 15 | 33.3% |",
        ])

    def test_language_distribution_counts_twig_templates(self):
        files = [
            ("index.html.twig", 1),
            ("views/A.TWIG", 3),
            ("mail.twig", 5),
            ("page.html", 7),
            ("controller.php", 11),
            (".twig", 5),
            ("mail.twig.bak", 7),
            ("vendor/pkg/template.twig", 13),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 7)
        self.assertEqual(data["language_distribution"], [
            {"language": "Twig", "files": 3, "bytes": 9, "share_percent": 60.0},
            {"language": "PHP", "files": 1, "bytes": 11, "share_percent": 20.0},
            {"language": "HTML", "files": 1, "bytes": 7, "share_percent": 20.0},
        ])
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| Twig | 3 | 9 | 60.0% |",
            "| PHP | 1 | 11 | 20.0% |",
            "| HTML | 1 | 7 | 20.0% |",
        ])

    def test_language_distribution_counts_nunjucks_templates(self):
        files = [
            ("index.njk", 2),
            ("views/Card.NJK", 5),
            ("layout.html.njk", 9),
            ("page.html", 11),
            ("mail.twig", 13),
            (".njk", 5),
            ("index.njk.bak", 7),
            ("views/Card.NJK.example", 3),
            ("vendor/pkg/demo.njk", 60),
            ("node_modules/pkg/demo.NJK", 30),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 8)
        self.assertEqual(data["language_distribution"], [
            {"language": "Nunjucks", "files": 3, "bytes": 16, "share_percent": 60.0},
            {"language": "Twig", "files": 1, "bytes": 13, "share_percent": 20.0},
            {"language": "HTML", "files": 1, "bytes": 11, "share_percent": 20.0},
        ])
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| Nunjucks | 3 | 16 | 60.0% |",
            "| Twig | 1 | 13 | 20.0% |",
            "| HTML | 1 | 11 | 20.0% |",
        ])

    def test_language_distribution_counts_handlebars_templates(self):
        files = [
            ("page.hbs", 12),
            ("views/Card.HANDLEBARS", 18),
            ("app.js", 50),
            ("views/x.html", 20),
            (".hbs", 4),
            (".handlebars", 6),
            ("page.hbs.bak", 8),
            ("views/Card.handlebars.example", 10),
            ("node_modules/generated.hbs", 30),
            ("vendor/pkg/demo.handlebars", 60),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 8)
        self.assertEqual(data["language_distribution"], [
            {"language": "Handlebars", "files": 2, "bytes": 30, "share_percent": 50.0},
            {"language": "JavaScript", "files": 1, "bytes": 50, "share_percent": 25.0},
            {"language": "HTML", "files": 1, "bytes": 20, "share_percent": 25.0},
        ])
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| Handlebars | 2 | 30 | 50.0% |",
            "| JavaScript | 1 | 50 | 25.0% |",
            "| HTML | 1 | 20 | 25.0% |",
        ])

    def test_language_distribution_counts_pug_templates(self):
        files = [
            ("index.pug", 4),
            ("views/Card.PUG", 8),
            ("layout.html.pug", 3),
            ("app.js", 50),
            ("views/x.html", 20),
            (".pug", 6),
            ("index.pug.bak", 10),
            ("views/Card.PUG.example", 12),
            ("node_modules/generated.pug", 30),
            ("vendor/pkg/demo.PUG", 60),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 8)
        self.assertEqual(data["language_distribution"], [
            {"language": "Pug", "files": 3, "bytes": 15, "share_percent": 60.0},
            {"language": "JavaScript", "files": 1, "bytes": 50, "share_percent": 20.0},
            {"language": "HTML", "files": 1, "bytes": 20, "share_percent": 20.0},
        ])
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| Pug | 3 | 15 | 60.0% |",
            "| JavaScript | 1 | 50 | 20.0% |",
            "| HTML | 1 | 20 | 20.0% |",
        ])

    def test_language_distribution_counts_ejs_templates(self):
        files = [
            ("home.ejs", 10), ("views/Card.EJS", 20),
            ("main.js", 90), ("index.html", 40),
            (".ejs", 5), ("home.ejs.bak", 7), ("views/Card.EJS.example", 9),
            ("node_modules/generated.ejs", 30), ("vendor/generated.EJS", 60),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 7)
        self.assertEqual(data["language_distribution"], [
            {"language": "EJS", "files": 2, "bytes": 30, "share_percent": 50.0},
            {"language": "JavaScript", "files": 1, "bytes": 90, "share_percent": 25.0},
            {"language": "HTML", "files": 1, "bytes": 40, "share_percent": 25.0},
        ])
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| EJS | 2 | 30 | 50.0% |",
            "| JavaScript | 1 | 90 | 25.0% |",
            "| HTML | 1 | 40 | 25.0% |",
        ])

    def test_language_distribution_counts_erb_templates(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "layout.erb", "x" * 10)
            write_file(root, "views/show.html.erb", "x" * 20)
            write_file(root, "views/partial.ErB", "x" * 30)
            write_file(root, "index.html", "x" * 40)
            write_file(root, "app.rb", "x" * 50)
            write_file(root, "layout.erb.bak", "x")
            write_file(root, "vendor/show.html.erb", "x")

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            self.assertEqual(json.loads(report)["language_distribution"], [
                {"language": "ERB", "files": 3, "bytes": 60, "share_percent": 60.0},
                {"language": "Ruby", "files": 1, "bytes": 50, "share_percent": 20.0},
                {"language": "HTML", "files": 1, "bytes": 40, "share_percent": 20.0},
            ])
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| ERB | 3 | 60 | 60.0% |", markdown)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_language_distribution_counts_haml_templates(self):
        files = [
            ("index.haml", 2),
            ("views/Card.HAML", 4),
            ("show.html.haml", 9),
            ("page.html", 11),
            ("index.erb", 13),
            (".haml", 5),
            ("index.haml.bak", 7),
            ("views/Card.HAML.example", 3),
            ("vendor/pkg/demo.haml", 60),
            ("node_modules/pkg/demo.HAML", 30),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 8)
        self.assertEqual(data["language_distribution"], [
            {"language": "Haml", "files": 3, "bytes": 15, "share_percent": 60.0},
            {"language": "ERB", "files": 1, "bytes": 13, "share_percent": 20.0},
            {"language": "HTML", "files": 1, "bytes": 11, "share_percent": 20.0},
        ])
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| Haml | 3 | 15 | 60.0% |",
            "| ERB | 1 | 13 | 20.0% |",
            "| HTML | 1 | 11 | 20.0% |",
        ])

    def test_language_distribution_counts_named_odin_files(self):
        files = [
            ("app.odin", 3),
            ("src/lib.ODIN", 7),
            ("app.py", 5),
            ("run.sh", 4),
            (".odin", 3),
            ("app.odin.bak", 5),
            ("vendor/generated.odin", 29),
            ("node_modules/pkg/demo.ODIN", 31),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 6)
        self.assertEqual(data["ignored_directories"], ["node_modules", "vendor"])
        self.assertEqual(data["language_distribution"], [
            {"language": "Odin", "files": 2, "bytes": 10, "share_percent": 50.0},
            {"language": "Python", "files": 1, "bytes": 5, "share_percent": 25.0},
            {"language": "Shell", "files": 1, "bytes": 4, "share_percent": 25.0},
        ])
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| Odin | 2 | 10 | 50.0% |",
            "| Python | 1 | 5 | 25.0% |",
            "| Shell | 1 | 4 | 25.0% |",
        ])

    def test_language_distribution_counts_named_typst_files(self):
        files = [
            ("paper.typ", 11),
            ("chapters/Intro.TYP", 7),
            ("app.py", 13),
            (".typ", 3),
            ("notes.typ.bak", 5),
            ("vendor/generated.typ", 29),
            ("node_modules/pkg/demo.TYP", 31),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 5)
        self.assertEqual(data["ignored_directories"], ["node_modules", "vendor"])
        self.assertEqual(data["language_distribution"], [
            {"language": "Typst", "files": 2, "bytes": 18, "share_percent": 66.7},
            {"language": "Python", "files": 1, "bytes": 13, "share_percent": 33.3},
        ])
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| Typst | 2 | 18 | 66.7% |",
            "| Python | 1 | 13 | 33.3% |",
        ])

    def test_language_distribution_counts_named_lean_files(self):
        files = [
            ("Main.lean", 11),
            ("src/Defs.LEAN", 7),
            ("lib/Data.LeAn", 9),
            ("app.py", 13),
            ("run.sh", 5),
            (".lean", 3),
            ("src/.lean", 4),
            ("Main.lean~", 5),
            ("Main.lean.bak", 6),
            ("src/Defs.LEAN.example", 8),
            (".git/ignored.lean", 17),
            ("vendor/generated.lean", 29),
            ("node_modules/pkg/demo.LEAN", 31),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 10)
        self.assertEqual(data["ignored_directories"], [".git", "node_modules", "vendor"])
        self.assertEqual(data["language_distribution"], [
            {"language": "Lean", "files": 3, "bytes": 27, "share_percent": 60.0},
            {"language": "Python", "files": 1, "bytes": 13, "share_percent": 20.0},
            {"language": "Shell", "files": 1, "bytes": 5, "share_percent": 20.0},
        ])
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| Lean | 3 | 27 | 60.0% |",
            "| Python | 1 | 13 | 20.0% |",
            "| Shell | 1 | 5 | 20.0% |",
        ])

    def test_language_distribution_counts_json_lines_files(self):
        files = [
            ("logs/events.jsonl", 11),
            ("data/export.NDJSON", 7),
            ("data/samples.JsonL", 9),
            ("config.json", 5),
            ("config.jsonc", 4),
            ("deno.jsonc", 3),
            (".jsonl", 3),
            (".ndjson", 3),
            ("events.jsonl.bak", 5),
            ("events.jsonl.gz", 5),
            ("vendor/generated.jsonl", 29),
            ("node_modules/pkg/demo.NDJSON", 31),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 10)
        self.assertEqual(data["ignored_directories"], ["node_modules", "vendor"])
        self.assertEqual(data["language_distribution"], [
            {"language": "JSON Lines", "files": 3, "bytes": 27, "share_percent": 50.0},
            {"language": "JSONC", "files": 2, "bytes": 7, "share_percent": 33.3},
            {"language": "JSON", "files": 1, "bytes": 5, "share_percent": 16.7},
        ])
        # JSON/JSONC counts stay, and deno.jsonc is still a Deno manifest.
        self.assertEqual(data["manifests"], [{"path": "deno.jsonc", "ecosystem": "Deno"}])
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| JSON Lines | 3 | 27 | 50.0% |",
            "| JSONC | 2 | 7 | 33.3% |",
            "| JSON | 1 | 5 | 16.7% |",
        ])

    def test_language_distribution_counts_justfile_recipes(self):
        files = [
            ("Justfile", 2),
            ("tools/JUSTFILE", 5),
            ("ci/.justfile", 11),
            ("Makefile", 13),
            ("run.sh", 7),
            ("Justfile.bak", 17),
            ("test.justfile", 19),
            ("justfile-example", 23),
            ("vendor/justfile", 60),
            ("node_modules/justfile", 30),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 8)
        self.assertEqual(data["language_distribution"], [
            {"language": "Just", "files": 3, "bytes": 18, "share_percent": 60.0},
            {"language": "Makefile", "files": 1, "bytes": 13, "share_percent": 20.0},
            {"language": "Shell", "files": 1, "bytes": 7, "share_percent": 20.0},
        ])
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| Just | 3 | 18 | 60.0% |",
            "| Makefile | 1 | 13 | 20.0% |",
            "| Shell | 1 | 7 | 20.0% |",
        ])

    def test_language_distribution_counts_erlang_modules_and_headers(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "server.erl", "x" * 10)
            write_file(root, "src/worker.ERL", "x" * 20)
            write_file(root, "defs.hrl", "x" * 30)
            write_file(root, "module.erl.example", "x" * 40)
            write_file(root, "other.py", "x" * 50)

            inventory = repo_inventory.build_inventory(root)
            distribution = [
                {"language": "Erlang", "files": 3, "bytes": 60, "share_percent": 75.0},
                {"language": "Python", "files": 1, "bytes": 50, "share_percent": 25.0},
            ]
            self.assertEqual(inventory["summary"]["files_scanned"], 5)
            self.assertEqual(
                json.loads(repo_inventory.render_json(inventory))["language_distribution"],
                distribution,
            )
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| Erlang | 3 | 60 | 75.0% |", markdown)
            self.assertIn("| Python | 1 | 50 | 25.0% |", markdown)

    def test_language_distribution_counts_erlang_leex_and_yecc_specs(self):
        files = [
            ("src/app.erl", 10),
            ("include/defs.HRL", 20),
            ("src/lexer.xrl", 30),
            ("parser/Rules.YRL", 40),
            ("app.py", 200),
            (".xrl", 5),
            ("parser/.yrl", 5),
            ("src/lexer.xrl.bak", 5),
            ("parser/Rules.yrl.example", 5),
            ("node_modules/pkg/lexer.xrl", 5),
            ("vendor/pkg/rules.yrl", 5),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        self.assertEqual(
            json.loads(rendered_json)["language_distribution"],
            [
                {"language": "Erlang", "files": 4, "bytes": 100, "share_percent": 80.0},
                {"language": "Python", "files": 1, "bytes": 200, "share_percent": 20.0},
            ],
        )
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(
            [line for line in section.splitlines() if line.startswith("|")],
            [
                "| Language | Files | Bytes | Share of recognized files |",
                "| --- | --- | --- | --- |",
                "| Erlang | 4 | 100 | 80.0% |",
                "| Python | 1 | 200 | 20.0% |",
            ],
        )

    def test_language_distribution_counts_crystal_source_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_file(root, "main.cr", "x" * 10)
            write_file(root, "src/lib.CR", "x" * 20)
            write_file(root, "shard.yml", "x" * 40)
            write_file(root, "shard.lock")
            write_file(root, "other.py", "x" * 50)
            for path in ("main.cr.bak", "src/lib.crx", "vendor/ignored.cr"):
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            data = json.loads(report)
            self.assertEqual(data["language_distribution"], [
                {"language": "Crystal", "files": 2, "bytes": 30, "share_percent": 50.0},
                {"language": "Python", "files": 1, "bytes": 50, "share_percent": 25.0},
                {"language": "YAML", "files": 1, "bytes": 40, "share_percent": 25.0},
            ])
            self.assertEqual(data["manifests"], [{"path": "shard.yml", "ecosystem": "Crystal Shards"}])
            self.assertEqual(data["lockfiles"], [{"path": "shard.lock", "ecosystem": "Crystal Shards"}])
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| Crystal | 2 | 30 | 50.0% |", markdown)
            self.assertIn("| YAML | 1 | 40 | 25.0% |", markdown)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_language_distribution_counts_elm_source_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_file(root, "src/Main.elm", "x" * 10)
            write_file(root, "src/Pages/Home.ELM", "x" * 20)
            write_file(root, "package.json", "x" * 40)
            write_file(root, "app.py", "x" * 50)
            for path in (
                "src/Main.elm.bak",
                "src/Main.elm~",
                "src/Main.elmi",
                "build/ignored.elm",
                "node_modules/ignored.elm",
            ):
                write_file(root, path, "x" * 5)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            data = json.loads(report)
            self.assertEqual(data["summary"]["files_scanned"], 7)
            self.assertEqual(
                data["language_distribution"],
                [
                    {"language": "Elm", "files": 2, "bytes": 30, "share_percent": 50.0},
                    {"language": "Python", "files": 1, "bytes": 50, "share_percent": 25.0},
                    {"language": "JSON", "files": 1, "bytes": 40, "share_percent": 25.0},
                ],
            )
            self.assertEqual(
                data["manifests"],
                [{"path": "package.json", "ecosystem": "Node.js"}],
            )
            markdown = repo_inventory.render_markdown(inventory)
            language_section = markdown.split("## Language distribution\n", 1)[1].split(
                "\n## ", 1
            )[0]
            self.assertEqual(
                [line for line in language_section.splitlines() if line.startswith("|")],
                [
                    "| Language | Files | Bytes | Share of recognized files |",
                    "| --- | --- | --- | --- |",
                    "| Elm | 2 | 30 | 50.0% |",
                    "| Python | 1 | 50 | 25.0% |",
                    "| JSON | 1 | 40 | 25.0% |",
                ],
            )
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_language_distribution_counts_zig_source_files(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "main.zig", "x" * 10)
            write_file(root, "src/io.ZIG", "x" * 20)
            write_file(root, "module.zig.example", "x" * 40)
            write_file(root, "other.py", "x" * 50)

            inventory = repo_inventory.build_inventory(root)
            distribution = [
                {"language": "Zig", "files": 2, "bytes": 30, "share_percent": 66.7},
                {"language": "Python", "files": 1, "bytes": 50, "share_percent": 33.3},
            ]
            self.assertEqual(inventory["summary"]["files_scanned"], 4)
            self.assertEqual(
                json.loads(repo_inventory.render_json(inventory))["language_distribution"],
                distribution,
            )
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| Zig | 2 | 30 | 66.7% |", markdown)
            self.assertIn("| Python | 1 | 50 | 33.3% |", markdown)

    def test_language_distribution_counts_groovy_and_gradle_scripts(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "main.groovy", "x" * 10)
            write_file(root, "src/Worker.GROOVY", "x" * 20)
            write_file(root, "build.gradle", "x" * 30)
            write_file(root, "scripts/custom.GRADLE", "x" * 40)
            write_file(root, "app/build.gradle.kts", "x" * 50)
            write_file(root, "helper.py", "x" * 60)
            write_file(root, "sample.gradle.example", "x" * 70)
            write_file(root, "sample.groovy.bak", "x" * 80)
            write_file(root, "node_modules/ignored.groovy", "x" * 90)

            inventory = repo_inventory.build_inventory(root)
            expected = [
                {"language": "Groovy", "files": 4, "bytes": 100, "share_percent": 66.7},
                {"language": "Python", "files": 1, "bytes": 60, "share_percent": 16.7},
                {"language": "Kotlin", "files": 1, "bytes": 50, "share_percent": 16.7},
            ]
            self.assertEqual(inventory["summary"]["files_scanned"], 8)
            self.assertEqual(
                json.loads(repo_inventory.render_json(inventory))["language_distribution"],
                expected,
            )
            self.assertEqual(
                evidence_paths(inventory, "manifests"),
                {"build.gradle", "app/build.gradle.kts"},
            )
            markdown = repo_inventory.render_markdown(inventory)
            for row in expected:
                self.assertIn(
                    f"| {row['language']} | {row['files']} | {row['bytes']} | {row['share_percent']}% |",
                    markdown,
                )

    def test_language_distribution_counts_named_groovy_aliases(self):
        files = [
            ("job.gvy", 2), ("src/Tasks.GY", 3), ("tools/shell.GSH", 5),
            ("script.groovy", 7), ("build.gradle", 11), ("app.py", 13),
            (".gvy", 17), (".gy", 19), (".gsh", 23),
            ("job.gvy.bak", 29), ("src/Tasks.gy.example", 31), ("shell.gsh~", 37),
            ("vendor/copy.gvy", 41), ("node_modules/copy.gsh", 43),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["language_distribution"], [
            {"language": "Groovy", "files": 5, "bytes": 28, "share_percent": 83.3},
            {"language": "Python", "files": 1, "bytes": 13, "share_percent": 16.7},
        ])
        self.assertEqual(data["manifests"], [{"path": "build.gradle", "ecosystem": "Gradle"}])
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| Groovy | 5 | 28 | 83.3% |",
            "| Python | 1 | 13 | 16.7% |",
        ])

    def test_language_distribution_counts_jsonc_separately_from_json(self):
        files = [
            ("deno.jsonc", 5),
            ("web/.mocharc.jsonc", 7),
            ("api/wrangler.jsonc", 9),
            ("src/settings.JSONC", 11),
            ("data.json", 16),
            ("main.py", 12),
            ("settings.jsonc.bak", 100),
            ("node_modules/vendor/config.jsonc", 200),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(
            data["language_distribution"],
            [
                {"language": "JSONC", "files": 4, "bytes": 32, "share_percent": 66.7},
                {"language": "JSON", "files": 1, "bytes": 16, "share_percent": 16.7},
                {"language": "Python", "files": 1, "bytes": 12, "share_percent": 16.7},
            ],
        )
        self.assertIn("deno.jsonc", evidence_paths(data, "manifests"))
        self.assertIn("web/.mocharc.jsonc", evidence_paths(data, "tests"))
        self.assertIn("api/wrangler.jsonc", evidence_paths(data, "deployment_and_ci"))
        self.assertIn("| JSONC | 4 | 32 | 66.7% |", markdown)

    def test_language_distribution_counts_hcl_excluding_terraform_lockfile(self):
        files = [
            ("packer.pkr.hcl", 10),
            ("deploy/service.HCL", 20),
            ("infra/main.tf", 15),
            (".terraform.lock.hcl", 40),
            ("packer.pkr.hcl.bak", 50),
            ("configs/notes.hcl.example", 60),
            ("node_modules/vendor/mod.hcl", 70),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(
            data["language_distribution"],
            [
                {"language": "HCL", "files": 2, "bytes": 30, "share_percent": 66.7},
                {"language": "Terraform", "files": 1, "bytes": 15, "share_percent": 33.3},
            ],
        )
        self.assertIn(".terraform.lock.hcl", evidence_paths(data, "lockfiles"))
        self.assertIn("| HCL | 2 | 30 | 66.7% |", markdown)
        self.assertIn("| Terraform | 1 | 15 | 33.3% |", markdown)

    def test_inventory_order_comparison_helper_detects_differing_outputs(self):
        files = [("src/main.py", 10), ("data.json", 20)]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path, size in files:
                write_file(root, path, "x" * size)

            first = normalized_inventory_outputs(root)
            # Repeated scans of the same fixture agree.
            self.assertEqual(first, normalized_inventory_outputs(root))

            # The helper renders with the root normalized, so the forward and
            # reverse creation orders compare equal on any platform.
            rendered_json, markdown = assert_inventory_order_independent(self, files)
            self.assertEqual(json.loads(rendered_json)["root"], ".")
            self.assertEqual((rendered_json, markdown), first)

            # A changed fixture output is detected by the full comparison.
            write_file(root, "data.json", "x" * 21)
            changed = normalized_inventory_outputs(root)
            self.assertNotEqual(first, changed)

        # The comparison covers both complete outputs: a difference in either
        # JSON or Markdown fails even though repeated scans of one fixture agree.
        for label, differing in (
            ("json-only", (changed[0], first[1])),
            ("markdown-only", (first[0], changed[1])),
            ("both", changed),
        ):
            with self.subTest(differing=label):
                with mock.patch(
                    __name__ + ".normalized_inventory_outputs", side_effect=[first, differing]
                ):
                    with self.assertRaises(AssertionError):
                        assert_inventory_order_independent(self, files)

    def test_language_distribution_counts_cuda_files(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "src/kernel.cu", "x" * 10)
            write_file(root, "include/Utils.CUH", "x" * 20)
            write_file(root, "src/main.cpp", "x" * 30)
            write_file(root, "include/shared.h", "x" * 40)
            write_file(root, "src/kernel.cu.bak", "x" * 5)
            write_file(root, "include/Utils.cuh.example", "x" * 5)
            write_file(root, "node_modules/pkg/kernel.cu", "x" * 5)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            distribution = [
                {"language": "CUDA", "files": 2, "bytes": 30, "share_percent": 50.0},
                {"language": "C/C++ Header", "files": 1, "bytes": 40, "share_percent": 25.0},
                {"language": "C++", "files": 1, "bytes": 30, "share_percent": 25.0},
            ]
            self.assertEqual(inventory["summary"]["files_scanned"], 6)
            self.assertEqual(json.loads(report)["language_distribution"], distribution)
            markdown = repo_inventory.render_markdown(inventory)
            language_section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
            self.assertEqual(
                [line for line in language_section.splitlines() if line.startswith("|")],
                [
                    "| Language | Files | Bytes | Share of recognized files |",
                    "| --- | --- | --- | --- |",
                    "| CUDA | 2 | 30 | 50.0% |",
                    "| C/C++ Header | 1 | 40 | 25.0% |",
                    "| C++ | 1 | 30 | 25.0% |",
                ],
            )
            self.assertNotIn("kernel.cu.bak", language_section)
            self.assertNotIn("Utils.cuh.example", language_section)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_language_distribution_counts_kornshell_files(self):
        files = {
            "cronexe.ksh": 10,
            "scripts/Backup.KSH": 20,
            "scripts/run.sh": 30,
            "scripts/env.bash": 40,
            "tools/login.zsh": 50,
            "tools/activate.fish": 60,
            "src/app.py": 40,
            ".ksh": 5,
            "scripts/cronexe.ksh.bak": 5,
            "scripts/cronexe.ksh.example": 5,
            "scripts/cronexe.ksh~": 5,
            "scripts/myksh": 5,
            "scripts/tool.kshx": 5,
            "build/out.ksh": 5,
            "node_modules/pkg/cronexe.ksh": 5,
        }
        expected_distribution = [
            {"language": "Shell", "files": 6, "bytes": 210, "share_percent": 85.7},
            {"language": "Python", "files": 1, "bytes": 40, "share_percent": 14.3},
        ]
        expected_rows = [
            "| Language | Files | Bytes | Share of recognized files |",
            "| --- | --- | --- | --- |",
            "| Shell | 6 | 210 | 85.7% |",
            "| Python | 1 | 40 | 14.3% |",
        ]
        reports = []
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            for ordered in (list(files.items()), list(reversed(list(files.items())))):
                for name, size in ordered:
                    write_file(root, name, "x" * size)

                inventory = repo_inventory.build_inventory(root)
                inventory["root"] = "."
                report = repo_inventory.render_json(inventory)
                markdown = repo_inventory.render_markdown(inventory)
                data = json.loads(report)
                self.assertEqual(data["summary"]["files_scanned"], 13)
                self.assertEqual(data["language_distribution"], expected_distribution)
                language_section = markdown.split("## Language distribution\n", 1)[1].split(
                    "\n## ", 1
                )[0]
                self.assertEqual(
                    [line for line in language_section.splitlines() if line.startswith("|")],
                    expected_rows,
                )
                self.assertNotIn("cronexe.ksh.bak", language_section)
                self.assertNotIn("tool.kshx", language_section)
                reports.append((report, markdown))
                shutil.rmtree(root)
        self.assertEqual(reports[0], reports[1])

    def test_language_distribution_counts_nix_files(self):
        files = [
            ("flake.nix", 10),
            ("default.nix", 20),
            ("nixos/shell.NIX", 30),
            ("flake.lock", 40),
            ("main.py", 40),
            (".nix", 5),
            ("default.nix.bak", 5),
            ("shell.nix.example", 5),
            ("flake.nix~", 5),
            ("mynix", 5),
            ("tool.nixx", 5),
            ("build/generated.nix", 5),
            ("node_modules/pkg/default.nix", 5),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["summary"]["files_scanned"], 11)
        self.assertEqual(
            data["language_distribution"],
            [
                {"language": "Nix", "files": 3, "bytes": 60, "share_percent": 75.0},
                {"language": "Python", "files": 1, "bytes": 40, "share_percent": 25.0},
            ],
        )
        self.assertEqual(data["manifests"], [{"path": "flake.nix", "ecosystem": "Nix"}])
        self.assertEqual(data["lockfiles"], [{"path": "flake.lock", "ecosystem": "Nix"}])
        language_section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(
            [line for line in language_section.splitlines() if line.startswith("|")],
            [
                "| Language | Files | Bytes | Share of recognized files |",
                "| --- | --- | --- | --- |",
                "| Nix | 3 | 60 | 75.0% |",
                "| Python | 1 | 40 | 25.0% |",
            ],
        )
        self.assertIn("| flake.nix | manifest | Nix |", markdown)
        self.assertIn("| flake.lock | lockfile | Nix |", markdown)

    def test_language_distribution_counts_fsharp_signature_files(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "main.fs", "x" * 7)
            write_file(root, "src/library.fsi", "x" * 20)
            write_file(root, "src/other.FSI", "x" * 30)
            write_file(root, "script.fsx", "x" * 7)
            write_file(root, "library.fsi.example", "x" * 100)
            write_file(root, "other.py", "x" * 16)
            write_file(root, "node_modules/vendor.fsi", "x" * 200)

            with self.subTest(format="json"), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
                inventory = json.loads(output.getvalue())
                self.assertEqual(inventory["summary"]["files_scanned"], 6)
                self.assertEqual(
                    inventory["language_distribution"],
                    [
                        {"language": "F#", "files": 4, "bytes": 64, "share_percent": 80.0},
                        {"language": "Python", "files": 1, "bytes": 16, "share_percent": 20.0},
                    ],
                )

            with self.subTest(format="markdown"), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(repo_inventory.main([str(root), "--format", "markdown"]), 0)
                markdown = output.getvalue()
                self.assertIn("| F# | 4 | 64 | 80.0% |", markdown)
                self.assertIn("| Python | 1 | 16 | 20.0% |", markdown)

    def test_language_distribution_counts_powershell_scripts_and_modules(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "deploy.ps1", "x" * 10)
            write_file(root, "scripts/Setup.PS1", "x" * 20)
            write_file(root, "modules/App.psm1", "x" * 30)
            write_file(root, "modules/Util.PSM1", "x" * 40)
            write_file(root, "scripts/deploy.ps1.bak", "x" * 100)
            write_file(root, "scripts/deploy.ps1.example", "x" * 100)
            write_file(root, "scripts/deploy.ps1~", "x" * 100)
            write_file(root, "modules/App.psd1", "x" * 100)
            write_file(root, "scripts/run.sh", "x" * 50)
            write_file(root, "src/main.py", "x" * 30)
            write_file(root, "node_modules/vendor.ps1", "x" * 200)

            with self.subTest(format="json"), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
                inventory = json.loads(output.getvalue())
                self.assertEqual(inventory["summary"]["files_scanned"], 10)
                self.assertEqual(
                    inventory["language_distribution"],
                    [
                        {"language": "PowerShell", "files": 4, "bytes": 100, "share_percent": 66.7},
                        {"language": "Shell", "files": 1, "bytes": 50, "share_percent": 16.7},
                        {"language": "Python", "files": 1, "bytes": 30, "share_percent": 16.7},
                    ],
                )

            with self.subTest(format="markdown"), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(repo_inventory.main([str(root), "--format", "markdown"]), 0)
                markdown = output.getvalue()
                powershell_row = "| PowerShell | 4 | 100 | 66.7% |"
                shell_row = "| Shell | 1 | 50 | 16.7% |"
                python_row = "| Python | 1 | 30 | 16.7% |"
                self.assertIn(powershell_row, markdown)
                self.assertIn(shell_row, markdown)
                self.assertIn(python_row, markdown)
                self.assertLess(markdown.index(powershell_row), markdown.index(shell_row))
                self.assertLess(markdown.index(shell_row), markdown.index(python_row))

    def test_visual_basic_sources_and_dotnet_manifest_in_mixed_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_file(root, "app.vbproj", "<Project />")
            write_file(root, "Main.vb", "x" * 12)
            write_file(root, "src/Library.VB", "x" * 18)
            write_file(root, "src/Helper.cs", "x" * 45)
            write_file(root, "template.vb.example", "x" * 50)
            write_file(root, "node_modules/ignored.vb", "x" * 100)

            inventory = repo_inventory.build_inventory(root)
            data = json.loads(repo_inventory.render_json(inventory))
            self.assertEqual(data["summary"]["files_scanned"], 5)
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in data["manifests"]},
                {"app.vbproj": ".NET"},
            )
            self.assertEqual(
                data["language_distribution"],
                [
                    {"language": "Visual Basic", "files": 2, "bytes": 30, "share_percent": 66.7},
                    {"language": "C#", "files": 1, "bytes": 45, "share_percent": 33.3},
                ],
            )
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| Visual Basic | 2 | 30 | 66.7% |", markdown)
            self.assertIn("| C# | 1 | 45 | 33.3% |", markdown)

    def test_language_distribution_counts_gnumakefile_by_exact_name(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_file(root, "GNUmakefile", "x" * 11)
            write_file(root, "src/GnuMakeFile", "x" * 12)
            write_file(root, "Makefile", "x" * 13)
            write_file(root, "src/Makefile.debug", "x" * 14)
            write_file(root, "GNUmakefile.example", "x" * 99)
            write_file(root, "main.py", "x" * 20)

            inventory = repo_inventory.build_inventory(root)
            data = json.loads(repo_inventory.render_json(inventory))
            self.assertEqual(data["summary"]["files_scanned"], 6)
            self.assertEqual(
                data["language_distribution"],
                [
                    {"language": "Makefile", "files": 4, "bytes": 50, "share_percent": 80.0},
                    {"language": "Python", "files": 1, "bytes": 20, "share_percent": 20.0},
                ],
            )
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| Makefile | 4 | 50 | 80.0% |", markdown)
            self.assertIn("| Python | 1 | 20 | 20.0% |", markdown)

    def test_makefile_markup_keeps_its_document_language(self):
        files = {
            "Makefile.md": "# Build help",
            "docs/MAKEFILE.RST": "Build help for Windows",
            "docs/Makefile.release.adoc": "= Release build",
            "Makefile": "all:",
            "GNUmakefile": "build:",
            "src/Makefile.debug": "debug:",
            "node_modules/pkg/Makefile.md": "# Ignored build notes",
        }
        expected = [
            {"language": "Makefile", "files": 3, "bytes": 16, "share_percent": 50.0},
            {"language": "reStructuredText", "files": 1, "bytes": 22, "share_percent": 16.7},
            {"language": "AsciiDoc", "files": 1, "bytes": 15, "share_percent": 16.7},
            {"language": "Markdown", "files": 1, "bytes": 12, "share_percent": 16.7},
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path, content in files.items():
                write_file(root, path, content)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            self.assertEqual(json.loads(report)["language_distribution"], expected)
            markdown = repo_inventory.render_markdown(inventory)
            for row in expected:
                self.assertIn(
                    f"| {row['language']} | {row['files']} | {row['bytes']} | {row['share_percent']:.1f}% |",
                    markdown,
                )

            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(repo_inventory.render_json(repeated), report)
            self.assertEqual(repo_inventory.render_markdown(repeated), markdown)

    def test_language_distribution_share_is_over_recognized_files_only(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "a.py", "0123456789")
            write_file(root, "b.py", "0123456789")
            write_file(root, "app.js", "x" * 980)
            write_file(root, "notes.xyz", "unrecognized")

            inventory = repo_inventory.build_inventory(root)
            self.assertEqual(
                inventory["language_distribution"],
                [
                    {
                        "language": "Python",
                        "files": 2,
                        "bytes": 20,
                        "share_percent": 66.7,
                    },
                    {
                        "language": "JavaScript",
                        "files": 1,
                        "bytes": 980,
                        "share_percent": 33.3,
                    },
                ],
            )

            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("Share of recognized files", markdown)
            self.assertIn("unrecognized file types are excluded", markdown)
            self.assertIn("| Python | 2 | 20 | 66.7% |", markdown)
            self.assertIn("| JavaScript | 1 | 980 | 33.3% |", markdown)

    def test_dockerfile_ignore_sidecars_are_excluded_from_language_distribution(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_files = {
                "src/main.py",
                "src/util.py",
                "Dockerfile",
                "services/api/Dockerfile.prod",
            }
            ignore_files = {
                ".dockerignore",
                "Dockerfile.dockerignore",
                "Dockerfile.prod.dockerignore",
                "services/api/DockerFile.Dev.DockerIgnore",
            }
            for path in source_files | ignore_files:
                write_file(root, path, "12345")

            inventory = repo_inventory.build_inventory(root)

            self.assertEqual(
                inventory["summary"]["files_scanned"], len(source_files | ignore_files)
            )
            self.assertEqual(
                inventory["language_distribution"],
                [
                    {
                        "language": "Dockerfile",
                        "files": 2,
                        "bytes": 10,
                        "share_percent": 50.0,
                    },
                    {
                        "language": "Python",
                        "files": 2,
                        "bytes": 10,
                        "share_percent": 50.0,
                    },
                ],
            )
            self.assertEqual(
                evidence_paths(inventory, "deployment_and_ci"),
                {"Dockerfile", "services/api/Dockerfile.prod"},
            )

    def test_package_entries_reuse_file_index_across_manifests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifests = {
                "package.json": {
                    "main": "./src/boot", "exports": "./src/boot.js", "bin": "./cli",
                },
                "packages/api/package.json": {
                    "module": "./entry", "bin": {"start": "./tools/run.js", "missing": "./tools/missing"},
                },
                "packages/ui/package.json": {"exports": "./src/public.js"},
                "packages/missing/package.json": {"exports": "./src/public"},
            }
            for path, payload in manifests.items():
                write_file(root, path, json.dumps(payload))
            for path in (
                "src/boot.js", "cli.js", "src/public.js", "src/server.js",
                "packages/api/entry.ts", "packages/api/tools/run.js", "packages/api/tools/missing.js",
                "packages/ui/src/public.js", "packages/missing/src/public.js",
            ):
                write_file(root, path)
            scan = repo_inventory.scan_repository(root)
            with mock.patch.object(repo_inventory, "_relative", wraps=repo_inventory._relative) as relative:
                candidates = repo_inventory._entry_candidates(scan)

            self.assertEqual(candidates, [
                {"path": "packages/api/entry.ts", "evidence": "referenced by module field in packages/api/package.json"},
                {"path": "packages/api/tools/run.js", "evidence": "referenced by bin field in packages/api/package.json"},
                {"path": "packages/ui/src/public.js", "evidence": "referenced by exports field in packages/ui/package.json"},
                {"path": "src/boot.js", "evidence": "referenced by main and exports fields in package.json"},
                {"path": "src/server.js", "evidence": "common server entry filename"},
            ])
            self.assertLessEqual(relative.call_count, 2 * len(scan.files) + len(manifests))

    def test_flutter_entry_candidates_require_a_project_pubspec(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in (
                "pubspec.yaml", "lib/main.dart", "test/main.dart", "lib/sub/main.dart",
                "apps/demo/pubspec.yaml", "apps/demo/lib/main.dart", "apps/other/lib/main.dart",
                "node_modules/demo/pubspec.yaml", "node_modules/demo/lib/main.dart",
            ):
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            evidence = "conventional Dart/Flutter lib/main.dart alongside pubspec.yaml"
            expected = [
                {"path": "apps/demo/lib/main.dart", "evidence": evidence},
                {"path": "lib/main.dart", "evidence": evidence},
            ]
            report = repo_inventory.render_json(inventory)
            self.assertEqual(json.loads(report)["entry_candidates"], expected)
            markdown = repo_inventory.render_markdown(inventory)
            for item in expected:
                self.assertIn(f"| {item['path']} | {evidence} |", markdown)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(report, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))

    def test_entry_scan_without_package_manifest_avoids_file_index(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_file(root, "src/main.py")
            write_file(root, "notes.txt")
            scan = repo_inventory.scan_repository(root)
            with mock.patch.object(repo_inventory, "_relative", wraps=repo_inventory._relative) as relative:
                candidates = repo_inventory._entry_candidates(scan)

            self.assertEqual([item["path"] for item in candidates], ["src/main.py"])
            self.assertLessEqual(relative.call_count, len(scan.files))

    def test_package_simple_string_exports_entry_candidates(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            # Root decoy sharing the same relative path as the nested package export
            write_file(root, "src/public.js", "export const decoy = true;\n")
            # Nested package with a simple string root export
            write_file(root, "packages/ui/src/public.js", "export const ui = true;\n")
            write_file(
                root,
                "packages/ui/package.json",
                json.dumps({"name": "ui", "exports": "./src/public.js"}),
            )
            # Nested package referencing a missing file
            write_file(
                root,
                "packages/missing/package.json",
                json.dumps({"name": "missing", "exports": "./src/missing.js"}),
            )
            # Extensionless simple string export does not fall back to .js sibling
            write_file(root, "packages/ext/src/public.js", "export const ext = true;\n")
            write_file(
                root,
                "packages/ext/package.json",
                json.dumps({"name": "ext", "exports": "./src/public"}),
            )
            # Directory simple string export does not fall back to index.js
            write_file(root, "packages/dir/entry/index.js", "export const dir = true;\n")
            write_file(
                root,
                "packages/dir/package.json",
                json.dumps({"name": "dir", "exports": "./entry"}),
            )
            # Legacy extensionless main fallback remains preserved
            write_file(root, "packages/legacy/lib/entry.js", "module.exports = {};\n")
            write_file(
                root,
                "packages/legacy/package.json",
                json.dumps({"name": "legacy", "main": "./lib/entry"}),
            )
            # Nested package with an unsupported conditional export object
            write_file(root, "packages/cond/src/esm.js", "export const esm = true;\n")
            write_file(root, "packages/cond/src/cjs.js", "module.exports = {};\n")
            write_file(
                root,
                "packages/cond/package.json",
                json.dumps(
                    {
                        "name": "cond",
                        "exports": {
                            "import": "./src/esm.js",
                            "require": "./src/cjs.js",
                        },
                    }
                ),
            )
            # Package where main and exports point to the same file (deduplication & ranking)
            write_file(root, "packages/both/src/shared.js", "export const shared = true;\n")
            write_file(
                root,
                "packages/both/package.json",
                json.dumps(
                    {
                        "name": "both",
                        "main": "./src/shared.js",
                        "exports": "./src/shared.js",
                    }
                ),
            )
            # Lower-ranked conventional entry file to verify ranking stays unchanged
            write_file(root, "src/server.js", "export const server = true;\n")

            inventory = repo_inventory.build_inventory(root)
            self.assertEqual(
                inventory["entry_candidates"],
                [
                    {
                        "path": "packages/both/src/shared.js",
                        "evidence": "referenced by main and exports fields in packages/both/package.json",
                    },
                    {
                        "path": "packages/legacy/lib/entry.js",
                        "evidence": "referenced by main field in packages/legacy/package.json",
                    },
                    {
                        "path": "packages/ui/src/public.js",
                        "evidence": "referenced by exports field in packages/ui/package.json",
                    },
                    {
                        "path": "src/server.js",
                        "evidence": "common server entry filename",
                    },
                ],
            )

    def test_package_root_export_map_entry_candidates(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            # Root decoy sharing the same relative path as the nested package export
            write_file(root, "src/public.js", "export const decoy = true;\n")
            # Root package with a simple root export map
            write_file(root, "src/root.js", "export const root = true;\n")
            write_file(
                root,
                "package.json",
                json.dumps({"name": "root", "exports": {".": "./src/root.js"}}),
            )
            # Nested package with a simple root export map
            write_file(root, "packages/ui/src/public.js", "export const ui = true;\n")
            write_file(
                root,
                "packages/ui/package.json",
                json.dumps({"name": "ui", "exports": {".": "./src/public.js"}}),
            )
            # Nested package with simple string export alongside root export maps
            write_file(root, "packages/str/src/public.js", "export const s = true;\n")
            write_file(
                root,
                "packages/str/package.json",
                json.dumps({"name": "str", "exports": "./src/public.js"}),
            )
            # Root export map with an additional subpath key only recognizes "."
            write_file(root, "packages/sub/src/public.js", "export const sub = true;\n")
            write_file(root, "packages/sub/src/utils.js", "export const utils = true;\n")
            write_file(
                root,
                "packages/sub/package.json",
                json.dumps(
                    {
                        "name": "sub",
                        "exports": {".": "./src/public.js", "./utils": "./src/utils.js"},
                    }
                ),
            )
            # Missing file target is ignored
            write_file(
                root,
                "packages/missing/package.json",
                json.dumps({"name": "missing", "exports": {".": "./src/missing.js"}}),
            )
            # Extensionless target does not fall back to .js sibling
            write_file(root, "packages/ext/src/public.js", "export const ext = true;\n")
            write_file(
                root,
                "packages/ext/package.json",
                json.dumps({"name": "ext", "exports": {".": "./src/public"}}),
            )
            # Directory target does not fall back to index.js
            write_file(root, "packages/dir/entry/index.js", "export const dir = true;\n")
            write_file(
                root,
                "packages/dir/package.json",
                json.dumps({"name": "dir", "exports": {".": "./entry"}}),
            )
            # Ignored path target is excluded
            write_file(root, "packages/ign/dist/public.js", "export const ign = true;\n")
            write_file(
                root,
                "packages/ign/package.json",
                json.dumps({"name": "ign", "exports": {".": "./dist/public.js"}}),
            )
            # Unsupported nested condition object, array, wildcard, and mixed keys
            write_file(root, "packages/cond/src/esm.js", "export const esm = true;\n")
            write_file(
                root,
                "packages/cond/package.json",
                json.dumps({"name": "cond", "exports": {".": {"import": "./src/esm.js"}}}),
            )
            write_file(root, "packages/arr/src/a.js", "export const a = true;\n")
            write_file(
                root,
                "packages/arr/package.json",
                json.dumps({"name": "arr", "exports": {".": ["./src/a.js"]}}),
            )
            write_file(root, "packages/wild/src/foo.js", "export const foo = true;\n")
            write_file(
                root,
                "packages/wild/package.json",
                json.dumps({"name": "wild", "exports": {".": "./src/*.js"}}),
            )
            write_file(root, "packages/mixed/src/public.js", "export const m = true;\n")
            write_file(root, "packages/mixed/src/esm.js", "export const e = true;\n")
            write_file(
                root,
                "packages/mixed/package.json",
                json.dumps(
                    {
                        "name": "mixed",
                        "exports": {".": "./src/public.js", "import": "./src/esm.js"},
                    }
                ),
            )
            # Target escaping repository root is rejected
            write_file(
                root,
                "packages/escape/package.json",
                json.dumps({"name": "escape", "exports": {".": "../../../outside.js"}}),
            )
            # Duplicate entries preserve main > exports > bin evidence ordering
            write_file(root, "packages/dup-main/src/shared.js", "export const d1 = true;\n")
            write_file(
                root,
                "packages/dup-main/package.json",
                json.dumps(
                    {
                        "name": "dup-main",
                        "main": "./src/shared.js",
                        "exports": {".": "./src/shared.js"},
                    }
                ),
            )
            write_file(root, "packages/dup-bin/src/shared.js", "export const d2 = true;\n")
            write_file(
                root,
                "packages/dup-bin/package.json",
                json.dumps(
                    {
                        "name": "dup-bin",
                        "exports": {".": "./src/shared.js"},
                        "bin": "./src/shared.js",
                    }
                ),
            )
            # Lower-ranked conventional entry stays after manifest entries
            write_file(root, "src/server.js", "export const server = true;\n")

            inventory = repo_inventory.build_inventory(root)
            self.assertEqual(
                inventory["entry_candidates"],
                [
                    {
                        "path": "packages/dup-bin/src/shared.js",
                        "evidence": "referenced by exports and bin fields in packages/dup-bin/package.json",
                    },
                    {
                        "path": "packages/dup-main/src/shared.js",
                        "evidence": "referenced by main and exports fields in packages/dup-main/package.json",
                    },
                    {
                        "path": "packages/str/src/public.js",
                        "evidence": "referenced by exports field in packages/str/package.json",
                    },
                    {
                        "path": "packages/sub/src/public.js",
                        "evidence": "referenced by exports field in packages/sub/package.json",
                    },
                    {
                        "path": "packages/ui/src/public.js",
                        "evidence": "referenced by exports field in packages/ui/package.json",
                    },
                    {
                        "path": "src/root.js",
                        "evidence": "referenced by exports field in package.json",
                    },
                    {
                        "path": "src/server.js",
                        "evidence": "common server entry filename",
                    },
                ],
            )

    def test_package_bin_requires_an_exact_file_without_affecting_main(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_file(root, "package.json", json.dumps({"bin": "./cli", "main": "./lib"}))
            write_file(root, "cli.js")
            write_file(root, "lib/index.js")
            write_file(root, "tools/package.json", json.dumps({"bin": {"start": "./runner"}}))
            write_file(root, "tools/runner/index.js")
            write_file(root, "app/package.json", json.dumps({"bin": "./scripts/run.js"}))
            write_file(root, "app/scripts/run.js")

            self.assertEqual(
                repo_inventory.build_inventory(root)["entry_candidates"],
                [
                    {
                        "path": "app/scripts/run.js",
                        "evidence": "referenced by bin field in app/package.json",
                    },
                    {
                        "path": "lib/index.js",
                        "evidence": "referenced by main field in package.json",
                    },
                ],
            )

    def test_nested_package_resolves_module_and_named_bin_relative_to_manifest(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            # Same-named files at repo root must not be attributed to the nested package
            write_file(root, "entry/module.mjs", "export const rootControl = true;\n")
            write_file(root, "cli/alpha.js", "console.log('root alpha');\n")
            write_file(root, "cli/beta", "console.log('root beta');\n")

            # Nested package with module, two named bin targets, and a missing target
            write_file(root, "packages/widget/entry/module.mjs", "export const widget = true;\n")
            write_file(root, "packages/widget/cli/alpha.js", "console.log('alpha');\n")
            write_file(root, "packages/widget/cli/beta", "console.log('beta');\n")
            write_file(
                root,
                "packages/widget/package.json",
                json.dumps(
                    {
                        "name": "widget",
                        "main": "./entry/missing.js",
                        "module": "./entry/module.mjs",
                        "bin": {
                            "widget-alpha": "./cli/alpha.js",
                            "widget-beta": "./cli/beta",
                        },
                    }
                ),
            )

            inventory = repo_inventory.build_inventory(root)
            self.assertEqual(
                inventory["entry_candidates"],
                [
                    {
                        "path": "packages/widget/cli/alpha.js",
                        "evidence": "referenced by bin field in packages/widget/package.json",
                    },
                    {
                        "path": "packages/widget/cli/beta",
                        "evidence": "referenced by bin field in packages/widget/package.json",
                    },
                    {
                        "path": "packages/widget/entry/module.mjs",
                        "evidence": "referenced by module field in packages/widget/package.json",
                    },
                ],
            )
            entry_paths = evidence_paths(inventory, "entry_candidates")
            self.assertNotIn("entry/module.mjs", entry_paths)
            self.assertNotIn("cli/alpha.js", entry_paths)
            self.assertNotIn("cli/beta", entry_paths)
            self.assertNotIn("packages/widget/entry/missing.js", entry_paths)

    def test_utf8_bom_package_manifests_preserve_entry_evidence_and_guards(self):
        expected_entries = [
            {
                "path": "cli/run.js",
                "evidence": "referenced by bin field in package.json",
            },
            {
                "path": "lib/launch.js",
                "evidence": "referenced by main field in package.json",
            },
            {
                "path": "packages/nested/bin/tool.js",
                "evidence": "referenced by bin field in packages/nested/package.json",
            },
            {
                "path": "packages/nested/esm/index.mjs",
                "evidence": "referenced by module field in packages/nested/package.json",
            },
            {
                "path": "packages/nested/lib/launch.js",
                "evidence": "referenced by main field in packages/nested/package.json",
            },
            {
                "path": "packages/ui/src/public.js",
                "evidence": "referenced by exports field in packages/ui/package.json",
            },
        ]

        inventories = {}
        for label, prefix in (("utf8", ""), ("utf8_bom", "\ufeff")):
            with self.subTest(encoding=label), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for target in (
                    "lib/launch.js",
                    "cli/run.js",
                    "packages/nested/lib/launch.js",
                    "packages/nested/esm/index.mjs",
                    "packages/nested/bin/tool.js",
                    "packages/ui/src/public.js",
                    "packages/malformed/lib/broken.js",
                    "packages/bom_only/lib/broken.js",
                    "packages/oversized/lib/huge.js",
                ):
                    write_file(root, target, "export const ok = true;\n")

                write_file(
                    root,
                    "package.json",
                    prefix
                    + json.dumps(
                        {
                            "name": "root-pkg",
                            "main": "./lib/launch.js",
                            "module": "./lib/missing.mjs",
                            "bin": "./cli/run.js",
                        }
                    ),
                )
                write_file(
                    root,
                    "packages/nested/package.json",
                    prefix
                    + json.dumps(
                        {
                            "name": "nested-pkg",
                            "main": "./lib/launch",
                            "module": "./esm/index.mjs",
                            "bin": {
                                "nested-tool": "./bin/tool.js",
                                "missing-tool": "./bin/missing.js",
                            },
                        }
                    ),
                )
                write_file(
                    root,
                    "packages/ui/package.json",
                    prefix + json.dumps({"name": "ui-pkg", "exports": "./src/public.js"}),
                )
                write_file(
                    root,
                    "packages/missing/package.json",
                    prefix + json.dumps({"name": "missing-pkg", "main": "./lib/missing.js"}),
                )
                write_file(
                    root,
                    "packages/malformed/package.json",
                    prefix + '{"main": "./lib/broken.js"',
                )
                write_file(root, "packages/bom_only/package.json", prefix)
                oversized_payload = json.dumps(
                    {
                        "name": "oversized-pkg",
                        "main": "./lib/huge.js",
                        "padding": "x" * 1_000_100,
                    }
                )
                write_file(
                    root,
                    "packages/oversized/package.json",
                    prefix + oversized_payload,
                )

                inventory = repo_inventory.build_inventory(root)
                inventories[label] = inventory["entry_candidates"]
                self.assertEqual(inventory["entry_candidates"], expected_entries)

        self.assertEqual(inventories["utf8"], inventories["utf8_bom"])


    def test_java_test_filename_suffixes_recognized_outside_test_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(root, "src/TestCart.java", "class TestCart {}\n")
            write_file(root, "src/CartTest.java", "class CartTest {}\n")
            write_file(root, "src/CartTests.java", "class CartTests {}\n")
            write_file(root, "src/CartTestCase.java", "class CartTestCase {}\n")
            write_file(root, "src/Cart.java", "class Cart {}\n")
            write_file(root, "src/Latest.java", "class Latest {}\n")

            inventory = repo_inventory.build_inventory(root)
            paths = {item["path"] for item in inventory["tests"]}
            self.assertEqual(
                paths,
                {
                    "src/TestCart.java",
                    "src/CartTest.java",
                    "src/CartTests.java",
                    "src/CartTestCase.java",
                },
            )

    def test_bats_filenames_are_test_evidence(self):
        filename = "test filename pattern"
        expected = [
            ("checks/Smoke.BATS", "file", filename),
            ("install.bats", "file", filename),
            ("scripts/check.bats", "file", filename),
            ("scripts/check_test.sh", "file", filename),
            ("tests", "directory", "test directory name"),
            ("tests/setup.bats", "file", "file under test directory"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path, kind, _ in reversed(expected):
                if kind == "file":
                    write_file(root, path)
            for path in (
                "scripts/check.sh",
                "scripts/check.bats.bak",
                "scripts/check.bats.sh",
                "scripts/mycheckbats",
                "vendor/check.bats",
                "node_modules/pkg/check.bats",
            ):
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            report = repo_inventory.render_json(inventory)
            entries = json.loads(report)["tests"]
            markdown = repo_inventory.render_markdown(inventory)
            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(repo_inventory.render_json(repeated), report)
            self.assertEqual(repo_inventory.render_markdown(repeated), markdown)

        self.assertEqual(
            [(item["path"], item["type"], item["evidence"]) for item in entries],
            expected,
        )
        section = markdown.split("## Tests\n", 1)[1].split("\n## ", 1)[0]
        rows = [line for line in section.splitlines() if line.startswith("| ")][2:]
        self.assertEqual(rows, [f"| {path} | {kind} | {reason} |" for path, kind, reason in expected])

    def test_pytest_config_filenames_are_test_framework_evidence(self):
        config_names = ("pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "tox.ini")
        for prefix in ("", "packages/example/"):
            with self.subTest(prefix=prefix), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                expected = {prefix + name for name in config_names}
                for path in expected:
                    write_file(root, path)
                for name in ("pytest.ini.bak", ".pytest.toml.bak", "my-pytest.toml", "pyproject.toml"):
                    write_file(root, prefix + name)

                inventory = repo_inventory.build_inventory(root)

                self.assertEqual(
                    {item["path"]: item["evidence"] for item in inventory["tests"]},
                    {path: "test framework configuration" for path in expected},
                )

    def test_codeception_global_configs_in_json_and_markdown(self):
        files = [
            ("codeception.yml", 1),
            ("codeception.dist.yml", 2),
            ("app/Codeception.DIST.YML", 3),
            ("tests/codeception.yml", 4),
            ("codeception.local.yml", 5),
            ("mycodeception.yml", 6),
            ("codeception.yml.bak", 7),
            ("tests/codeception.dist.yml.orig", 8),
            ("vendor/pkg/codeception.yml", 9),
            ("phpunit.xml", 10),
            ("tests/Login.php", 11),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        config = "test framework configuration"
        expected = [
            ("app/Codeception.DIST.YML", "file", config),
            ("codeception.dist.yml", "file", config),
            ("codeception.yml", "file", config),
            ("phpunit.xml", "file", config),
            ("tests", "directory", "test directory name"),
            ("tests/codeception.dist.yml.orig", "file", "file under test directory"),
            ("tests/codeception.yml", "file", config),
            ("tests/Login.php", "file", "file under test directory"),
        ]
        self.assertEqual(data["tests"], [
            {"path": path, "type": kind, "evidence": reason}
            for path, kind, reason in expected
        ])
        section = markdown.split("## Tests\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(section.strip().splitlines()[2:], [
            f"| {path} | {kind} | {reason} |" for path, kind, reason in expected
        ])
        yaml = next(row for row in data["language_distribution"] if row["language"] == "YAML")
        self.assertEqual(yaml, {"language": "YAML", "files": 6, "bytes": 21, "share_percent": 75.0})
        self.assertIn("| YAML | 6 | 21 | 75.0% |", markdown.splitlines())

    def test_phpunit_configs_in_json_and_markdown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            configs = {
                f"{prefix}{name}"
                for prefix in ("", "packages/api/")
                for name in ("phpunit.xml", "phpunit.xml.dist")
            }
            configs.add("tests/PHPUnit.XML.DIST")
            ordinary = {"phpunit.xml.bak", "packages/api/phpunit.xml.dist.example"}
            backup = "tests/phpunit.xml.bak"
            for path in configs | ordinary | {backup}:
                write_file(root, path)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            inventory = json.loads(output.getvalue())
            expected = {path: "test framework configuration" for path in configs}
            expected[backup] = "file under test directory"
            self.assertEqual(
                {item["path"]: item["evidence"] for item in inventory["tests"] if item["type"] == "file"},
                expected,
            )
            section = repo_inventory.render_markdown(inventory).split("## Tests\n", 1)[1].split("\n## ", 1)[0]
            for path, reason in expected.items():
                self.assertIn(f"| {path} | file | {reason} |", section)
            for path in ordinary:
                self.assertNotIn(f"| {path} |", section)

    def test_jest_config_filenames_are_test_framework_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_paths = {
                f"{prefix}jest.config.{extension}"
                for prefix in ("", "packages/example/")
                for extension in ("js", "mjs", "cjs", "ts", "mts", "cts", "json")
            }
            ordinary_paths = {"jest.config.ts.example", "packages/example/jest.config.example.json"}
            generic_test_path = "packages/example/tests/jest.config.cjs.example"
            for path in config_paths | ordinary_paths | {generic_test_path}:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            reasons = {item["path"]: item["evidence"] for item in inventory["tests"]}
            markdown_tests = repo_inventory.render_markdown(inventory).split("## Tests\n", 1)[1]
            for path in config_paths:
                self.assertEqual(reasons.get(path), "test framework configuration", path)
                self.assertIn(f"| {path} | file | test framework configuration |", markdown_tests)
            for path in ordinary_paths:
                self.assertNotIn(path, reasons)
                self.assertNotIn(path, markdown_tests)
            self.assertEqual(reasons.get(generic_test_path), "file under test directory")
            self.assertIn(f"| {generic_test_path} | file | file under test directory |", markdown_tests)

    def test_playwright_config_module_extensions_are_test_framework_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            configs = [
                f"{prefix}playwright.config.{ext}"
                for prefix in ("", "apps/web/")
                for ext in ("js", "ts", "cjs", "cts", "mjs", "mts")
            ]
            configs.append("tests/Playwright.Config.MTS")
            generic = "tests/playwright.config.ts.bak"
            excluded = ["node_modules/playwright.config.cts", "playwright.config.mjs.bak", "playwright.config.json"]
            for path in configs + [generic] + excluded:
                write_file(root, path)

            inventory = repo_inventory.build_inventory(root)
            evidence = {item["path"]: item["evidence"] for item in inventory["tests"]}
            markdown = repo_inventory.render_markdown(inventory).split("## Tests\n", 1)[1]
            for path in configs:
                self.assertEqual(evidence.get(path), "test framework configuration", path)
                self.assertIn(f"| {path} | file | test framework configuration |", markdown)
            self.assertEqual(evidence.get(generic), "file under test directory")
            self.assertIn(f"| {generic} | file | file under test directory |", markdown)
            for path in excluded:
                self.assertNotIn(path, evidence)
                self.assertNotIn(path, markdown)
            self.assertEqual(inventory["tests"], repo_inventory.build_inventory(root)["tests"])

    def test_top_level_bin_index_files_keep_bin_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for rel in (
                "bin/cli.js",
                "src/index.js",
                "bin/index.js",
                "bin/index.ts",
                "bin/index.html",
                "bin/tools/index.js",
                "lib/index.js",
            ):
                write_file(root, rel)

            inventory = repo_inventory.build_inventory(root)
            paths = {item["path"] for item in inventory["entry_candidates"]}
            self.assertEqual(
                paths,
                {
                    "bin/cli.js",
                    "src/index.js",
                    "bin/index.js",
                    "bin/index.ts",
                    "bin/index.html",
                    "bin/tools/index.js",
                },
            )
            self.assertNotIn("lib/index.js", paths)

    def deny_listing(self, *denied):
        """Make listing the *denied* directories fail, as missing permissions would."""
        blocked = {str(path) for path in denied}
        real_scandir = os.scandir

        def scandir(path="."):
            if str(path) in blocked:
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return real_scandir(path)

        return mock.patch("os.scandir", scandir)

    def test_unlistable_root_fails_instead_of_looking_empty(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            stdout, stderr = io.StringIO(), io.StringIO()

            with self.deny_listing(root):
                with self.assertRaisesRegex(ValueError, "cannot list repository root"):
                    repo_inventory.scan_repository(root)
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    exit_code = repo_inventory.main([str(root)])

            self.assertEqual(exit_code, 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn("cannot list repository root", stderr.getvalue())

    def test_unlistable_nested_directory_marks_the_scan_incomplete(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            write_file(root, "src/main.py", "print('kept')\n")
            write_file(root, "private/secret.py", "print('unseen')\n")
            write_file(root, "node_modules/pkg/index.js", "ignored\n")

            with self.deny_listing(root / "private", root / "node_modules"):
                inventory = repo_inventory.build_inventory(root)
            markdown = repo_inventory.render_markdown(inventory)

            self.assertEqual(inventory["summary"]["files_scanned"], 1)
            self.assertFalse(inventory["summary"]["complete"])
            self.assertEqual(inventory["summary"]["directories_scanned"], 1)
            self.assertEqual(inventory["unreadable_directories"], ["private"])
            self.assertEqual(inventory["ignored_directories"], ["node_modules"])
            self.assertIn("Scan coverage: incomplete", markdown)
            self.assertIn("## Unreadable directories", markdown)
            self.assertIn("- `private`", markdown)

    def test_empty_repository_is_a_complete_scan(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            inventory = repo_inventory.build_inventory(temporary_directory)
            markdown = repo_inventory.render_markdown(inventory)

            self.assertEqual(inventory["summary"]["files_scanned"], 0)
            self.assertTrue(inventory["summary"]["complete"])
            self.assertEqual(inventory["unreadable_directories"], [])
            self.assertIn("Scan coverage: complete", markdown)
            self.assertNotIn("## Unreadable directories", markdown)

    def test_paths_differing_only_by_case_keep_a_stable_order(self):
        # Ignored and unreadable paths are collected in sets, so equal case-folded
        # names must not fall back to hash order. Each run uses its own hash seed.
        script = """
import importlib.util, json, sys
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("repo_inventory", sys.argv[1])
repo_inventory = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = repo_inventory
spec.loader.exec_module(repo_inventory)
root = Path(sys.argv[2])


def walk(top, topdown=True, onerror=None, followlinks=False):
    for name in ("private", "PRIVATE"):
        onerror(PermissionError(13, "Permission denied", str(root / name)))
    yield str(root), ["node_modules", "NODE_MODULES"], []


with mock.patch("os.walk", walk):
    inventory = repo_inventory.build_inventory(root)
print(json.dumps({
    "ignored": inventory["ignored_directories"],
    "unreadable": inventory["unreadable_directories"],
    "json": repo_inventory.render_json(inventory),
    "markdown": repo_inventory.render_markdown(inventory),
}))
"""
        outputs = []
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            for seed in ("1", "2"):
                completed = subprocess.run(
                    [sys.executable, "-c", script, str(SCRIPT_PATH), str(root)],
                    capture_output=True,
                    text=True,
                    env=dict(os.environ, PYTHONHASHSEED=seed),
                    check=True,
                )
                outputs.append(json.loads(completed.stdout))

        for output in outputs:
            self.assertEqual(output["ignored"], ["NODE_MODULES", "node_modules"])
            self.assertEqual(output["unreadable"], ["PRIVATE", "private"])
            self.assertLess(
                output["markdown"].index("- `NODE_MODULES`"),
                output["markdown"].index("- `node_modules`"),
            )
            self.assertLess(
                output["markdown"].index("- `PRIVATE`"),
                output["markdown"].index("- `private`"),
            )
        self.assertEqual(outputs[0]["json"], outputs[1]["json"])
        self.assertEqual(outputs[0]["markdown"], outputs[1]["markdown"])

    def test_typescript_docusaurus_config_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for rel in (
                "docusaurus.config.ts",
                "website/docusaurus.config.ts",
                "docs-site/Docusaurus.Config.TS",
                "docusaurus.config.js",
                "mkdocs.yml",
                "docusaurus.config.ts.example",
            ):
                write_file(root, rel)

            inventory = repo_inventory.build_inventory(root)
            doc_paths = evidence_paths(inventory, "documentation")
            self.assertEqual(
                doc_paths,
                {
                    "docusaurus.config.ts",
                    "website/docusaurus.config.ts",
                    "docs-site/Docusaurus.Config.TS",
                    "docusaurus.config.js",
                    "mkdocs.yml",
                },
            )
            markdown = repo_inventory.render_markdown(inventory)
            doc_section = markdown.split("## Documentation", 1)[1].split("## ", 1)[0]
            self.assertIn("docusaurus.config.ts", doc_section)
            self.assertIn("website/docusaurus.config.ts", doc_section)
            self.assertIn("docs-site/Docusaurus.Config.TS", doc_section)
            self.assertNotIn("docusaurus.config.ts.example", doc_section)

    def test_antora_playbook_config_evidence(self):
        files = [
            ("antora-playbook.yml", "site:\n  title: Root\n"),
            ("site/antora-playbook.yaml", "site:\n  title: Nested\n"),
            ("portal/Antora-Playbook.YAML", "site:\n  title: Upper\n"),
            ("docs/antora-playbook.yml", "site:\n  title: UnderDocs\n"),
            ("playbook.yml", "- hosts: all\n"),
            ("antora.yml", "name: component\n"),
            ("antora-playbook.yml.bak", "site:\n  title: Backup\n"),
            ("antora-playbook.yaml.example", "site:\n  title: Example\n"),
            ("node_modules/pkg/antora-playbook.yml", "site:\n  title: Ignored\n"),
        ]
        expected_docs = [
            {
                "path": "antora-playbook.yml",
                "type": "file",
                "evidence": "documentation site configuration",
            },
            {
                "path": "docs",
                "type": "directory",
                "evidence": "documentation or architecture directory name",
            },
            {
                "path": "docs/antora-playbook.yml",
                "type": "file",
                "evidence": "file under documentation or architecture directory",
            },
            {
                "path": "portal/Antora-Playbook.YAML",
                "type": "file",
                "evidence": "documentation site configuration",
            },
            {
                "path": "site/antora-playbook.yaml",
                "type": "file",
                "evidence": "documentation site configuration",
            },
        ]

        outputs = []
        for ordered_files in (files, list(reversed(files))):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for rel, content in ordered_files:
                    write_file(root, rel, content)

                inventory = repo_inventory.build_inventory(root)
                self.assertEqual(inventory["documentation"], expected_docs)
                languages = {
                    row["language"]: row["files"]
                    for row in inventory["language_distribution"]
                }
                self.assertEqual(languages, {"YAML": 6})
                markdown = repo_inventory.render_markdown(inventory)
                doc_section = markdown.split("## Documentation", 1)[1].split("## ", 1)[0]
                for entry in expected_docs:
                    self.assertIn(f"| {entry['path']} | {entry['type']} | {entry['evidence']} |", doc_section)
                for ignored in (
                    "playbook.yml",
                    "antora.yml",
                    "antora-playbook.yml.bak",
                    "antora-playbook.yaml.example",
                    "node_modules/pkg/antora-playbook.yml",
                ):
                    self.assertNotIn(f"| {ignored} |", doc_section)
                outputs.append((inventory["documentation"], doc_section))

        self.assertEqual(outputs[0], outputs[1])



    def test_readable_paths_differing_only_by_case_keep_a_stable_order(self):
        # Simulate reversed filesystem enumeration order without requiring a
        # case-sensitive filesystem so case-only ties produce identical JSON and
        # Markdown regardless of directory iteration order.
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            dir_names = ["docs", "Docs", "migrations", "Migrations", "tests", "Tests"]
            file_names = [
                "main.py",
                "Main.py",
                "dockerfile",
                "Dockerfile",
                "readme.md",
                "README.md",
            ]
            nested_files = {
                "docs": ["guide.md"],
                "Docs": ["Guide.md"],
                "migrations": ["001.sql"],
                "Migrations": ["001.SQL"],
                "tests": ["test_a.py"],
                "Tests": ["test_b.py"],
            }

            # Keep case-distinct synthetic paths separate on case-insensitive filesystems.
            all_dirs = set(dir_names)
            all_files = set(file_names)
            for d, flist in nested_files.items():
                for f in flist:
                    all_files.add(f"{d}/{f}")

            def relative_name(path):
                try:
                    relative = path.relative_to(root)
                except ValueError:
                    return None
                return relative.as_posix()

            def run_with_order(reverse: bool):
                d_order = list(reversed(dir_names)) if reverse else list(dir_names)
                f_order = list(reversed(file_names)) if reverse else list(file_names)
                top_children = [root / name for name in (d_order + f_order)]

                def fake_walk(top, topdown=True, onerror=None, followlinks=False):
                    root_dirs = list(d_order)
                    yield str(root), root_dirs, list(f_order)
                    for d in root_dirs:
                        yield str(root / d), [], list(nested_files[d])

                real_iterdir = Path.iterdir
                real_is_dir = Path.is_dir
                real_is_file = Path.is_file
                real_is_symlink = Path.is_symlink

                def fake_iterdir(self_path):
                    if self_path == root:
                        return iter(top_children)
                    return real_iterdir(self_path)

                def fake_is_dir(self_path):
                    if self_path == root or relative_name(self_path) in all_dirs:
                        return True
                    if relative_name(self_path) in all_files:
                        return False
                    return real_is_dir(self_path)

                def fake_is_file(self_path):
                    if relative_name(self_path) in all_files:
                        return True
                    if relative_name(self_path) in all_dirs:
                        return False
                    return real_is_file(self_path)

                def fake_is_symlink(self_path):
                    if relative_name(self_path) in all_files or relative_name(self_path) in all_dirs:
                        return False
                    return real_is_symlink(self_path)

                with (
                    mock.patch("os.walk", fake_walk),
                    mock.patch.object(Path, "iterdir", fake_iterdir),
                    mock.patch.object(Path, "is_dir", fake_is_dir),
                    mock.patch.object(Path, "is_file", fake_is_file),
                    mock.patch.object(Path, "is_symlink", fake_is_symlink),
                ):
                    scan = repo_inventory.scan_repository(root)
                    inventory = repo_inventory.build_inventory(root)
                    return {
                        "scan_files": [p.relative_to(root).as_posix() for p in scan.files],
                        "scan_dirs": [p.relative_to(root).as_posix() for p in scan.directories],
                        "inventory": inventory,
                        "json": repo_inventory.render_json(inventory),
                        "markdown": repo_inventory.render_markdown(inventory),
                    }

            forward = run_with_order(reverse=False)
            backward = run_with_order(reverse=True)

            self.assertEqual(forward["scan_files"], backward["scan_files"])
            self.assertEqual(forward["scan_dirs"], backward["scan_dirs"])
            self.assertEqual(forward["json"], backward["json"])
            self.assertEqual(forward["markdown"], backward["markdown"])

            # Distinct paths and counts stay intact (no deduplication).
            self.assertEqual(forward["inventory"]["summary"]["files_scanned"], len(all_files))
            self.assertEqual(
                [item["path"] for item in forward["inventory"]["entry_candidates"]],
                ["Main.py", "main.py"],
            )
            top_paths = [item["path"] for item in forward["inventory"]["top_level_structure"]]
            self.assertLess(top_paths.index("Main.py"), top_paths.index("main.py"))
            self.assertLess(top_paths.index("Docs"), top_paths.index("docs"))
            data_paths = [item["path"] for item in forward["inventory"]["data_and_migrations"]]
            self.assertLess(data_paths.index("Migrations"), data_paths.index("migrations"))
            deploy_paths = [item["path"] for item in forward["inventory"]["deployment_and_ci"]]
            self.assertEqual(deploy_paths, ["Dockerfile", "dockerfile"])
            test_paths = [item["path"] for item in forward["inventory"]["tests"]]
            self.assertLess(test_paths.index("Tests"), test_paths.index("tests"))
            doc_paths = [item["path"] for item in forward["inventory"]["documentation"]]
            self.assertLess(doc_paths.index("Docs"), doc_paths.index("docs"))
            self.assertLess(doc_paths.index("README.md"), doc_paths.index("readme.md"))

    def test_cpp_header_extensions_hh_and_hxx_in_json_and_markdown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            headers = {
                "include/legacy.h": "int a();\n",
                "include/modern.hpp": "int b();\n",
                "include/extra.hh": "int c();\n",
                "include/upper_hh.HH": "int d();\n",
                "include/detail.hxx": "int e();\n",
                "include/upper_hxx.HXX": "int f();\n",
            }
            other_recognized = {
                "src/main.cpp": "int main() { return 0; }\n",
                "src/helper.py": "def run():\n    return 1\n",
            }
            ignored = {
                "build/generated.hh": "int ignored_a();\n",
                "node_modules/vendor.hxx": "int ignored_b();\n",
            }
            unrecognized = {
                "include/sample.hh.example": "int example();\n",
            }
            for group in (headers, other_recognized, ignored, unrecognized):
                for path, content in group.items():
                    write_file(root, path, content)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            inventory = json.loads(output.getvalue())

            header_bytes = sum(
                (root / path).stat().st_size for path in headers
            )
            cpp_bytes = (root / "src/main.cpp").stat().st_size
            py_bytes = (root / "src/helper.py").stat().st_size

            # 6 headers + 1 cpp + 1 python = 8 recognized files (.hh.example is excluded).
            self.assertEqual(inventory["summary"]["files_scanned"], 9)
            expected = [
                {
                    "language": "C/C++ Header",
                    "files": 6,
                    "bytes": header_bytes,
                    "share_percent": 75.0,
                },
                {
                    "language": "C++",
                    "files": 1,
                    "bytes": cpp_bytes,
                    "share_percent": 12.5,
                },
                {
                    "language": "Python",
                    "files": 1,
                    "bytes": py_bytes,
                    "share_percent": 12.5,
                },
            ]
            self.assertEqual(inventory["language_distribution"], expected)

            markdown = repo_inventory.render_markdown(inventory)
            section = markdown.split("## Language distribution\n", 1)[1].split(
                "\n## Manifests and lockfiles", 1
            )[0]
            self.assertIn(
                f"| C/C++ Header | 6 | {header_bytes} | 75.0% |", section
            )
            self.assertIn(f"| C++ | 1 | {cpp_bytes} | 12.5% |", section)
            self.assertIn(f"| Python | 1 | {py_bytes} | 12.5% |", section)

    def test_markdown_and_asciidoc_aliases_in_json_and_markdown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            markdown_files = {
                "docs/guide.md": "# Guide\n",
                "docs/overview.markdown": "# Overview\n",
                "docs/NOTES.MARKDOWN": "# Notes\n",
            }
            asciidoc_files = {
                "docs/manual.adoc": "= Manual\n",
                "docs/reference.asciidoc": "= Reference\n",
                "docs/SPEC.ASCIIDOC": "= Spec\n",
            }
            other_recognized = {
                "src/app.py": "print('ok')\n",
            }
            unrecognized = {
                "docs/template.markdown.example": "# Not Markdown\n",
            }
            for group in (markdown_files, asciidoc_files, other_recognized, unrecognized):
                for path, content in group.items():
                    write_file(root, path, content)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            inventory = json.loads(output.getvalue())

            markdown_bytes = sum((root / path).stat().st_size for path in markdown_files)
            asciidoc_bytes = sum((root / path).stat().st_size for path in asciidoc_files)
            python_bytes = (root / "src/app.py").stat().st_size

            # 3 Markdown + 3 AsciiDoc + 1 Python = 7 recognized files (.markdown.example excluded).
            self.assertEqual(inventory["summary"]["files_scanned"], 8)
            expected = [
                {
                    "language": "AsciiDoc",
                    "files": 3,
                    "bytes": asciidoc_bytes,
                    "share_percent": round(3 * 100 / 7, 1),
                },
                {
                    "language": "Markdown",
                    "files": 3,
                    "bytes": markdown_bytes,
                    "share_percent": round(3 * 100 / 7, 1),
                },
                {
                    "language": "Python",
                    "files": 1,
                    "bytes": python_bytes,
                    "share_percent": round(1 * 100 / 7, 1),
                },
            ]
            self.assertEqual(inventory["language_distribution"], expected)

            rendered = repo_inventory.render_markdown(inventory)
            section = rendered.split("## Language distribution\n", 1)[1].split(
                "\n## Manifests and lockfiles", 1
            )[0]
            self.assertIn(f"| AsciiDoc | 3 | {asciidoc_bytes} | 42.9% |", section)
            self.assertIn(f"| Markdown | 3 | {markdown_bytes} | 42.9% |", section)
            self.assertIn(f"| Python | 1 | {python_bytes} | 14.3% |", section)

    def test_package_overlapping_main_and_root_exports_preserves_both_evidence(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            # 1. Root package: main + string exports pointing to the same file
            write_file(root, "src/public.js", "export const root = true;\n")
            write_file(
                root,
                "package.json",
                json.dumps(
                    {
                        "name": "root-pkg",
                        "main": "./src/public.js",
                        "exports": "./src/public.js",
                    }
                ),
            )
            # 2. Nested package: main + root export map pointing to the same file
            write_file(root, "packages/map/src/public.js", "export const mapped = true;\n")
            write_file(
                root,
                "packages/map/package.json",
                json.dumps(
                    {
                        "name": "map-pkg",
                        "main": "./src/public.js",
                        "exports": {".": "./src/public.js"},
                    }
                ),
            )
            # 3. Nested package: distinct main and exports targets remain separate candidates
            write_file(root, "packages/split/src/cjs.js", "module.exports = {};\n")
            write_file(root, "packages/split/src/esm.js", "export const esm = true;\n")
            write_file(
                root,
                "packages/split/package.json",
                json.dumps(
                    {
                        "name": "split-pkg",
                        "main": "./src/cjs.js",
                        "exports": {".": "./src/esm.js"},
                    }
                ),
            )
            # 4. Main-only control stays single-field wording
            write_file(root, "packages/main-only/index.js", "module.exports = {};\n")
            write_file(
                root,
                "packages/main-only/package.json",
                json.dumps({"name": "main-only", "main": "./index.js"}),
            )

            expected = [
                {
                    "path": "packages/main-only/index.js",
                    "evidence": "referenced by main field in packages/main-only/package.json",
                },
                {
                    "path": "packages/map/src/public.js",
                    "evidence": "referenced by main and exports fields in packages/map/package.json",
                },
                {
                    "path": "packages/split/src/cjs.js",
                    "evidence": "referenced by main field in packages/split/package.json",
                },
                {
                    "path": "packages/split/src/esm.js",
                    "evidence": "referenced by exports field in packages/split/package.json",
                },
                {
                    "path": "src/public.js",
                    "evidence": "referenced by main and exports fields in package.json",
                },
            ]

            json_out = io.StringIO()
            with redirect_stdout(json_out):
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            payload = json.loads(json_out.getvalue())
            self.assertEqual(payload["entry_candidates"], expected)

            md_out = io.StringIO()
            with redirect_stdout(md_out):
                self.assertEqual(repo_inventory.main([str(root), "--format", "markdown"]), 0)
            markdown = md_out.getvalue()
            self.assertIn("referenced by main and exports fields in package.json", markdown)
            self.assertIn(
                "referenced by main and exports fields in packages/map/package.json",
                markdown,
            )
            self.assertIn(
                "referenced by main field in packages/main-only/package.json",
                markdown,
            )

    def test_dbml_schema_evidence_in_json_and_markdown(self):
        ext_reason = "database, schema, or migration file extension"
        expected = [
            ("app.sqlite", "file", ext_reason),
            ("app.sqlite3", "file", ext_reason),
            ("database.dbml", "file", ext_reason),
            ("diagrams/model.DBML", "file", ext_reason),
            ("nested/init.sql", "file", ext_reason),
            ("nested/model.dbml", "file", ext_reason),
            ("nested/model.prisma", "file", ext_reason),
            ("schema.prisma", "file", "Prisma data schema"),
            ("schema.sql", "file", "SQL data schema"),
            ("services/api/DATA.DBML", "file", ext_reason),
            ("store.db", "file", ext_reason),
        ]
        excluded = (
            "database.dbml.bak",
            "nested/model.dbml.orig",
            "database.dbml~",
            "database.dbmlx",
            "nested/dbml",
            "nested/model.mydbml",
            "node_modules/database.dbml",
            "build/schema.DBML",
            "nested/vendor/model.dbml",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path, _, _ in reversed(expected):
                write_file(root, path)
            for path in excluded:
                write_file(root, path)

            json_out = io.StringIO()
            with redirect_stdout(json_out):
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            inventory = json.loads(json_out.getvalue())
            self.assertEqual(
                inventory["data_and_migrations"],
                [
                    {"path": path, "type": item_type, "evidence": reason}
                    for path, item_type, reason in expected
                ],
            )
            self.assertEqual(
                inventory["ignored_directories"],
                ["build", "nested/vendor", "node_modules"],
            )

            md_out = io.StringIO()
            with redirect_stdout(md_out):
                self.assertEqual(repo_inventory.main([str(root), "--format", "markdown"]), 0)
            markdown = md_out.getvalue()
            section = markdown.split("## Data and migrations", 1)[1].split("\n## ", 1)[0]
            rows = [
                line for line in section.splitlines()
                if line.startswith("| ") and not line.startswith(("| Path |", "| --- |"))
            ]
            self.assertEqual(
                rows,
                [
                    f"| {path} | {item_type} | {reason} |"
                    for path, item_type, reason in expected
                ],
            )

            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(inventory, json.loads(repo_inventory.render_json(repeated)))
            self.assertEqual(markdown.strip(), repo_inventory.render_markdown(repeated).strip())

    def test_recognizes_meson_build_as_meson_manifest_evidence(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "meson.build", "project('app', 'c')\n")
            write_file(root, "subprojects/libfoo/meson.build", "project('libfoo', 'c')\n")
            write_file(root, "CMakeLists.txt", "project(app C)\n")
            write_file(root, "meson.options", "option('tests', type : 'boolean')\n")
            write_file(root, "custom.build", "unrelated\n")
            write_file(root, "meson.build~", "backup\n")
            write_file(root, ".git/meson.build", "ignored\n")

            inventory = repo_inventory.build_inventory(root)
            manifests = [(item["path"], item["ecosystem"]) for item in inventory["manifests"]]
            self.assertEqual(
                manifests,
                [
                    ("CMakeLists.txt", "C/C++"),
                    ("meson.build", "Meson"),
                    ("subprojects/libfoo/meson.build", "Meson"),
                ],
            )
            self.assertEqual(evidence_paths(inventory, "lockfiles"), set())

            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| meson.build | manifest | Meson |", markdown)
            self.assertIn("| subprojects/libfoo/meson.build | manifest | Meson |", markdown)
            self.assertIn("| CMakeLists.txt | manifest | C/C++ |", markdown)
            self.assertEqual(inventory, json.loads(repo_inventory.render_json(inventory)))


    def test_recognizes_vcpkg_json_as_vcpkg_manifest_evidence(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            write_file(root, "vcpkg.json", "{}")
            write_file(root, "deps/vcpkg.json", "{}")
            write_file(root, "CMakeLists.txt", "project(app C)")
            write_file(root, "vcpkg-configuration.json", "{}")
            write_file(root, "vcpkg.json.bak", "{}")
            write_file(root, "myvcpkg.json", "{}")
            write_file(root, ".git/vcpkg.json", "{}")
            write_file(root, "node_modules/vcpkg.json", "{}")
            inventory = repo_inventory.build_inventory(root)
            manifests = [(item["path"], item["ecosystem"]) for item in inventory["manifests"]]
            self.assertEqual(
                manifests,
                [
                    ("CMakeLists.txt", "C/C++"),
                    ("deps/vcpkg.json", "vcpkg"),
                    ("vcpkg.json", "vcpkg"),
                ],
            )
            self.assertEqual(evidence_paths(inventory, "lockfiles"), set())
            markdown = repo_inventory.render_markdown(inventory)
            self.assertIn("| vcpkg.json | manifest | vcpkg |", markdown)
            self.assertIn("| deps/vcpkg.json | manifest | vcpkg |", markdown)
            self.assertNotIn("| vcpkg-configuration.json | manifest |", markdown)
            self.assertEqual(inventory, json.loads(repo_inventory.render_json(inventory)))

    def test_counts_rakefile_and_rake_files_as_ruby(self):
        files = [
            ("Rakefile", 10),
            ("tasks/RAKEFILE", 12),
            ("lib/tasks/db.rake", 18),
            ("lib/tasks/Deploy.RAKE", 20),
            ("lib/app.rb", 15),
            ("script.py", 25),
            ("Rakefile.bak", 5),
            ("db.rake.bak", 5),
            ("MyRakefile", 5),
            ("Rakefile.txt", 5),
            (".rake", 5),
            ("node_modules/Rakefile", 5),
            (".git/deploy.rake", 5),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        inventory = json.loads(rendered_json)
        self.assertEqual(
            inventory["language_distribution"],
            [
                {"language": "Ruby", "files": 5, "bytes": 75, "share_percent": 83.3},
                {"language": "Python", "files": 1, "bytes": 25, "share_percent": 16.7},
            ],
        )
        self.assertIn("| Ruby | 5 | 75 | 83.3% |", markdown)
        self.assertIn("| Python | 1 | 25 | 16.7% |", markdown)

    def test_recognizes_named_duckdb_database_files(self):
        files = [
            ("warehouse.duckdb", 120),
            ("analytics/SALES.DUCKDB", 140),
            ("app.sqlite", 60),
            ("schema.sql", 30),
            (".duckdb", 10),
            ("warehouse.duckdb.bak", 10),
            ("warehouse.duckdb.wal", 10),
            ("myduckdb", 10),
            ("node_modules/warehouse.duckdb", 10),
            (".git/sales.duckdb", 10),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        inventory = json.loads(rendered_json)
        self.assertEqual(
            [(item["path"], item["evidence"]) for item in inventory["data_and_migrations"]],
            [
                ("analytics/SALES.DUCKDB", "database, schema, or migration file extension"),
                ("app.sqlite", "database, schema, or migration file extension"),
                ("schema.sql", "SQL data schema"),
                ("warehouse.duckdb", "database, schema, or migration file extension"),
            ],
        )
        self.assertIn(
            "| warehouse.duckdb | file | database, schema, or migration file extension |",
            markdown,
        )
        self.assertIn(
            "| analytics/SALES.DUCKDB | file | database, schema, or migration file extension |",
            markdown,
        )
        self.assertNotIn(
            "| warehouse.duckdb.wal | file | database, schema, or migration file extension |",
            markdown,
        )
        self.assertNotIn(
            "| warehouse.duckdb.bak | file | database, schema, or migration file extension |",
            markdown,
        )

    def test_counts_named_gleam_source_files(self):
        files = [
            ("src/app.gleam", 10),
            ("lib/ROUTER.GLEAM", 20),
            ("src/server.erl", 90),
            (".gleam", 5),
            ("src/app.gleam.bak", 5),
            ("node_modules/dep.gleam", 5),
            (".git/cache.gleam", 5),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        inventory = json.loads(rendered_json)
        self.assertEqual(
            inventory["language_distribution"],
            [
                {"language": "Gleam", "files": 2, "bytes": 30, "share_percent": 66.7},
                {"language": "Erlang", "files": 1, "bytes": 90, "share_percent": 33.3},
            ],
        )
        self.assertIn("| Gleam | 2 | 30 | 66.7% |", markdown)
        self.assertIn("| Erlang | 1 | 90 | 33.3% |", markdown)

    def test_recognizes_xmake_lua_manifest_evidence(self):
        files = [
            ("xmake.lua", 20),
            ("lib/XMAKE.LUA", 24),
            ("CMakeLists.txt", 30),
            ("xmake.lua.bak", 10),
            ("myxmake.lua", 10),
            ("node_modules/xmake.lua", 10),
            (".git/xmake.lua", 10),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        inventory = json.loads(rendered_json)
        self.assertEqual(
            [(item["path"], item["ecosystem"]) for item in inventory["manifests"]],
            [
                ("CMakeLists.txt", "C/C++"),
                ("lib/XMAKE.LUA", "Xmake"),
                ("xmake.lua", "Xmake"),
            ],
        )
        self.assertIn("| xmake.lua | manifest | Xmake |", markdown)
        self.assertIn("| lib/XMAKE.LUA | manifest | Xmake |", markdown)
        self.assertNotIn("| xmake.lua.bak | manifest |", markdown)

    def test_counts_named_thrift_files(self):
        files = [
            ("api/user.thrift", 10),
            ("idl/Order.THRIFT", 20),
            ("proto/service.proto", 90),
            (".thrift", 5),
            ("api/user.thrift.bak", 5),
            ("api/user.thriftx", 5),
            ("node_modules/dep.thrift", 5),
            (".git/cache.thrift", 5),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        inventory = json.loads(rendered_json)
        self.assertEqual(
            inventory["language_distribution"],
            [
                {"language": "Thrift", "files": 2, "bytes": 30, "share_percent": 66.7},
                {"language": "Protocol Buffers", "files": 1, "bytes": 90, "share_percent": 33.3},
            ],
        )
        self.assertIn("| Thrift | 2 | 30 | 66.7% |", markdown)
        self.assertIn("| Protocol Buffers | 1 | 90 | 33.3% |", markdown)

    def test_recognizes_named_luarocks_rockspec_manifest_evidence(self):
        files = [
            ("app-1.0-1.rockspec", 16),
            ("deps/sub-2.0-1.ROCKSPEC", 16),
            ("src/main.lua", 10),
            ("package.json", 2),
            (".rockspec", 20),
            ("app.rockspec.bak", 10),
            ("app.rockspec.example", 10),
            ("docs/app.rockspec.md", 10),
            ("node_modules/pkg/vendor.rockspec", 10),
            (".git/hook.rockspec", 10),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        inventory = json.loads(rendered_json)
        self.assertEqual(
            [(item["path"], item["ecosystem"]) for item in inventory["manifests"]],
            [
                ("app-1.0-1.rockspec", "LuaRocks"),
                ("deps/sub-2.0-1.ROCKSPEC", "LuaRocks"),
                ("package.json", "Node.js"),
            ],
        )
        self.assertEqual(evidence_paths(inventory, "lockfiles"), set())
        self.assertEqual(
            inventory["language_distribution"],
            [
                {"language": "Lua", "files": 1, "bytes": 10, "share_percent": 33.3},
                {"language": "Markdown", "files": 1, "bytes": 10, "share_percent": 33.3},
                {"language": "JSON", "files": 1, "bytes": 2, "share_percent": 33.3},
            ],
        )
        self.assertIn("| app-1.0-1.rockspec | manifest | LuaRocks |", markdown)
        self.assertIn("| deps/sub-2.0-1.ROCKSPEC | manifest | LuaRocks |", markdown)
        self.assertIn("| Lua | 1 | 10 | 33.3% |", markdown)
        self.assertNotIn("| app.rockspec.bak | manifest |", markdown)
        self.assertNotIn("| app.rockspec.example | manifest |", markdown)
        self.assertNotIn("| docs/app.rockspec.md | manifest |", markdown)
        self.assertNotIn("| .rockspec | manifest |", markdown)

    def test_buf_dependency_filenames_and_language_counts(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            for name in (
                "buf.yaml", "buf.lock", "nested/BUF.YAML", "nested/Buf.Lock",
                "buf.gen.yaml", "buf.yaml.bak", "mybuf.lock", "buf.lock.old",
                "node_modules/buf.yaml", ".git/buf.lock", "nested/service.proto",
            ):
                write_file(root, name, "fixture")

            inventory = repo_inventory.build_inventory(root)
            markdown = repo_inventory.render_markdown(inventory)
            for kind, paths in (
                ("manifest", ["buf.yaml", "nested/BUF.YAML"]),
                ("lockfile", ["buf.lock", "nested/Buf.Lock"]),
            ):
                rows = [(row["path"], row["ecosystem"]) for row in inventory[kind + "s"]]
                self.assertCountEqual(rows, [(path, "Buf") for path in paths])
                for path in paths:
                    self.assertEqual(markdown.count(f"| {path} | {kind} | Buf |"), 1)

            counts = {row["language"]: row["files"] for row in inventory["language_distribution"]}
            self.assertEqual(counts["Protocol Buffers"], 1)
            self.assertEqual(counts["YAML"], 3)
            again = repo_inventory.build_inventory(root)
            self.assertEqual(repo_inventory.render_json(inventory), repo_inventory.render_json(again))
            self.assertEqual(markdown, repo_inventory.render_markdown(again))

    def test_recognizes_conan_manifests_and_lockfiles_in_json_and_markdown(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            # Valid Conan manifests and lockfiles (root, nested, case variants)
            # plus existing CMake and vcpkg mappings.
            write_file(root, "conanfile.py", "raise RuntimeError('must not execute')\n")
            write_file(root, "conanfile.txt", "[requires]\nzlib/1.3.1\n")
            write_file(root, "conan.lock", "{}\n")
            write_file(root, "libs/core/Conanfile.py", "# nested case variant\n")
            write_file(root, "libs/core/CONANFILE.TXT", "[requires]\n")
            write_file(root, "libs/core/CONAN.LOCK", "{}\n")
            write_file(root, "CMakeLists.txt", "project(app CXX)\n")
            write_file(root, "vcpkg.json", "{}\n")
            # Lookalikes, backups, and ignored directories must be excluded.
            write_file(root, "conanfile.py.bak", "")
            write_file(root, "conanfile.txt.bak", "")
            write_file(root, "conan.lock.bak", "")
            write_file(root, "myconanfile.py", "")
            write_file(root, "conanfile.toml", "")
            write_file(root, "conan.lock.json", "")
            write_file(root, "custom.conan.lock", "")
            write_file(root, ".git/conanfile.py", "")
            write_file(root, "node_modules/conanfile.txt", "")
            write_file(root, "node_modules/conan.lock", "")

            inventory = repo_inventory.build_inventory(root)
            manifests = [(item["path"], item["ecosystem"]) for item in inventory["manifests"]]
            lockfiles = [(item["path"], item["ecosystem"]) for item in inventory["lockfiles"]]

            expected_manifests = [
                ("CMakeLists.txt", "C/C++"),
                ("conanfile.py", "Conan"),
                ("conanfile.txt", "Conan"),
                ("libs/core/Conanfile.py", "Conan"),
                ("libs/core/CONANFILE.TXT", "Conan"),
                ("vcpkg.json", "vcpkg"),
            ]
            expected_lockfiles = [
                ("conan.lock", "Conan"),
                ("libs/core/CONAN.LOCK", "Conan"),
            ]

            self.assertEqual(manifests, expected_manifests)
            self.assertEqual(lockfiles, expected_lockfiles)
            self.assertEqual(len(manifests), len(set(manifests)))
            self.assertEqual(len(lockfiles), len(set(lockfiles)))

            rendered_json = repo_inventory.render_json(inventory)
            markdown = repo_inventory.render_markdown(inventory)
            self.assertEqual(inventory, json.loads(rendered_json))
            for path, ecosystem in expected_manifests:
                self.assertIn(f"| {path} | manifest | {ecosystem} |", markdown)
            for path, ecosystem in expected_lockfiles:
                self.assertIn(f"| {path} | lockfile | {ecosystem} |", markdown)
            for excluded in (
                "conanfile.py.bak",
                "conanfile.txt.bak",
                "conan.lock.bak",
                "myconanfile.py",
                "conanfile.toml",
                "conan.lock.json",
                "custom.conan.lock",
                ".git/conanfile.py",
                "node_modules/conanfile.txt",
                "node_modules/conan.lock",
            ):
                self.assertNotIn(f"| {excluded} | manifest |", markdown)
                self.assertNotIn(f"| {excluded} | lockfile |", markdown)

            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(rendered_json, repo_inventory.render_json(repeated))
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))


    def test_alire_manifests_in_json_and_markdown(self):
        files = [
            ("alire.toml", 10),
            ("pkg/ALIRE.TOML", 10),
            ("Cargo.toml", 10),
            ("myalire.toml", 10),
            ("alire.toml.bak", 10),
            ("pkg/alire.toml.example", 10),
            ("node_modules/alire.toml", 10),
            ("vendor/ALIRE.TOML", 10),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        expected = [
            {"path": "alire.toml", "ecosystem": "Alire"},
            {"path": "Cargo.toml", "ecosystem": "Rust"},
            {"path": "pkg/ALIRE.TOML", "ecosystem": "Alire"},
        ]
        data = json.loads(rendered_json)
        self.assertEqual(data["manifests"], expected)
        self.assertEqual(data["lockfiles"], [])
        section = markdown.split("## Manifests and lockfiles", 1)[1].split("## Entry candidates", 1)[0]
        self.assertEqual(
            [line for line in section.splitlines() if line.startswith("|")],
            ["| Path | Kind | Ecosystem |", "| --- | --- | --- |"]
            + [f"| {item['path']} | manifest | {item['ecosystem']} |" for item in expected],
        )

    def test_dune_project_manifests_in_json_and_markdown(self):
        files = [
            ('dune-project', 10),
            ('packages/example/dune-project', 10),
            ('lib/Dune-Project', 10),
            ('pyproject.toml', 10),
            ('dune', 10),
            ('dune-project.bak', 10),
            ('my-dune-project', 10),
            ('vendor/demo/dune-project', 10),
            ('node_modules/dune-project', 10),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        expected = [
            {'path': 'dune-project', 'ecosystem': 'Dune'},
            {'path': 'lib/Dune-Project', 'ecosystem': 'Dune'},
            {'path': 'packages/example/dune-project', 'ecosystem': 'Dune'},
            {'path': 'pyproject.toml', 'ecosystem': 'Python'},
        ]
        self.assertEqual(data['manifests'], expected)
        self.assertEqual(data['lockfiles'], [])
        self.assertEqual(data['language_distribution'], [{'language': 'TOML', 'files': 1, 'bytes': 10, 'share_percent': 100.0}])
        section = markdown.split('## Manifests and lockfiles', 1)[1].split('## Entry candidates', 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith('|')], ['| Path | Kind | Ecosystem |', '| --- | --- | --- |'] + [f"| {item['path']} | manifest | {item['ecosystem']} |" for item in expected])
    def test_nimble_manifests_and_lockfiles(self):
        files = [
            ("demo.nimble", 10),
            ("packages/library/library.NIMBLE", 10),
            ("nimble.lock", 10),
            ("packages/library/nimble.lock", 10),
            ("pyproject.toml", 10),
            (".nimble", 10),
            ("demo.nimble.bak", 10),
            ("nimble.lock.bak", 10),
            ("vendor/x.nimble", 10),
            ("node_modules/nimble.lock", 10),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(data["manifests"], [{"path": "demo.nimble", "ecosystem": "Nimble"}, {"path": "packages/library/library.NIMBLE", "ecosystem": "Nimble"}, {"path": "pyproject.toml", "ecosystem": "Python"}])
        self.assertEqual(data["lockfiles"], [{"path": "nimble.lock", "ecosystem": "Nimble"}, {"path": "packages/library/nimble.lock", "ecosystem": "Nimble"}])
        section = markdown.split("## Manifests and lockfiles", 1)[1].split("## Entry candidates", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("|")], ["| Path | Kind | Ecosystem |", "| --- | --- | --- |", "| demo.nimble | manifest | Nimble |", "| packages/library/library.NIMBLE | manifest | Nimble |", "| pyproject.toml | manifest | Python |", "| nimble.lock | lockfile | Nimble |", "| packages/library/nimble.lock | lockfile | Nimble |"])
    def test_elm_json_manifests_are_dependency_evidence(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            # Two valid Elm project manifests (root and a nested case variant)
            # plus a Node.js control manifest.
            write_file(root, "elm.json", json.dumps({"type": "application", "dependencies": {"direct": {}}}))
            write_file(root, "frontend/Elm.JSON", json.dumps({"type": "package", "name": "fixture/ui"}))
            write_file(root, "package.json", json.dumps({"name": "fixture"}))
            # Backups, near-matches, and ignored directories are not Elm manifest evidence.
            write_file(root, "elm.json.bak", "{}")
            write_file(root, "frontend/elm.json.example", "{}")
            write_file(root, "myelm.json", "{}")
            write_file(root, "elm.json5", "{}")
            write_file(root, "elm.json.orig", "{}")
            write_file(root, "docs/elm.json.md", "# Elm project\n")
            write_file(root, ".git/elm.json", "{}")
            write_file(root, "node_modules/elm.json", "{}")

            inventory = repo_inventory.build_inventory(root)
            manifests = [(item["path"], item["ecosystem"]) for item in inventory["manifests"]]
            self.assertEqual(
                manifests,
                [
                    ("elm.json", "Elm"),
                    ("frontend/Elm.JSON", "Elm"),
                    ("package.json", "Node.js"),
                ],
            )
            self.assertEqual(evidence_paths(inventory, "lockfiles"), set())

            # The Elm manifests keep counting toward the JSON language statistics.
            languages = {item["language"]: item for item in inventory["language_distribution"]}
            self.assertEqual(languages["JSON"]["files"], 4)
            self.assertEqual(inventory, json.loads(repo_inventory.render_json(inventory)))

            markdown = repo_inventory.render_markdown(inventory)
            rows = [line for line in markdown.splitlines() if " | manifest | " in line]
            self.assertEqual(
                rows,
                [
                    "| elm.json | manifest | Elm |",
                    "| frontend/Elm.JSON | manifest | Elm |",
                    "| package.json | manifest | Node.js |",
                ],
            )

            repeated = repo_inventory.build_inventory(root)
            self.assertEqual(
                repo_inventory.render_json(inventory),
                repo_inventory.render_json(repeated),
            )
            self.assertEqual(markdown, repo_inventory.render_markdown(repeated))


class InventoryBoundaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_worktree_pointer_and_files_named_like_ignored_directories(self):
        for name in (".git", "nested/.git", "nested/sub/.Git", "BUILD", "dist", "vendor", "nested/main.py"):
            write_file(self.root, name)
        result = repo_inventory.build_inventory(self.root)
        rows = result["top_level_structure"]
        self.assertEqual([r["path"] for r in rows], ["BUILD", "dist", "nested", "vendor"])
        self.assertEqual(sum(r["files"] for r in rows), result["summary"]["files_scanned"])
        self.assertEqual(result["summary"]["files_scanned"], 4)

    def test_symlinks_are_neither_followed_nor_classified_as_ignored(self):
        target = write_file(self.root, "src/main.py")
        try:
            (self.root / "node_modules").symlink_to(target.parent, target_is_directory=True)
            (self.root / "app.py").symlink_to(target)
            (self.root / "src/loop").symlink_to(self.root, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unavailable")
        result = repo_inventory.build_inventory(self.root)
        self.assertEqual(result["ignored_directories"], [])
        self.assertEqual(result["summary"]["files_scanned"], 1)
        self.assertEqual(evidence_paths(result, "entry_candidates"), {"src/main.py"})
        self.assertEqual([r["type"] for r in result["top_level_structure"]],
                         ["symlink", "symlink", "directory"])

    def test_windows_junctions_are_pruned_before_looking_for_markers(self):
        write_file(self.root, "linked/main.py")
        write_file(self.root, "node_modules/package.json")
        write_file(self.root, "src/app.py")
        junctions = {self.root / "linked", self.root / "node_modules"}
        with mock.patch.object(
            os.path, "isjunction", create=True, side_effect=junctions.__contains__
        ), mock.patch.object(repo_inventory, "_is_python_virtualenv", return_value=False) as marker:
            report = repo_inventory.build_inventory(self.root)
        marker.assert_called_once_with(self.root / "src")
        self.assertEqual(report["ignored_directories"], [])
        self.assertEqual(report["summary"]["files_scanned"], 1)
        self.assertEqual(evidence_paths(report, "entry_candidates"), {"src/app.py"})
        self.assertEqual([row["type"] for row in report["top_level_structure"]],
                         ["symlink", "symlink", "directory"])

    def test_junction_detection_before_python_312(self):
        path = mock.Mock()
        path.is_symlink.return_value = False
        with mock.patch.object(repo_inventory, "os") as windows, mock.patch.object(
            repo_inventory.stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003, create=True
        ):
            windows.name = "nt"
            windows.path = object()  # No isjunction support.
            path.lstat.return_value.st_reparse_tag = 0xA0000003
            self.assertTrue(repo_inventory._is_link(path))
            path.lstat.return_value.st_reparse_tag = 0
            self.assertFalse(repo_inventory._is_link(path))
            path.lstat.side_effect = FileNotFoundError
            self.assertFalse(repo_inventory._is_link(path))

    def test_metadata_failures_do_not_abort_walk(self):
        write_file(self.root, "src/app.py")
        write_file(self.root, "main.py")
        with mock.patch.object(Path, "is_symlink", side_effect=PermissionError):
            result = repo_inventory.build_inventory(self.root)
        self.assertEqual(result["unreadable_directories"], ["src"])
        self.assertFalse(result["summary"]["complete"])
        self.assertEqual(result["summary"]["files_scanned"], 0)
        with mock.patch.object(Path, "lstat", side_effect=PermissionError):
            self.assertEqual(repo_inventory._safe_size(self.root / "main.py"), 0)
        with mock.patch.object(Path, "is_file", side_effect=PermissionError):
            self.assertFalse(repo_inventory._is_python_virtualenv(self.root))
            self.assertFalse(repo_inventory.scan_repository(self.root).files)

    def test_out_of_tree_walk_error_is_reported_without_relative_path_crash(self):
        def walk(*args, onerror, **kwargs):
            onerror(PermissionError(13, "denied", str(self.root.parent)))
        with mock.patch("os.walk", walk), self.assertRaisesRegex(ValueError, "cannot list"):
            repo_inventory.scan_repository(self.root)

    def test_manifest_rejects_invalid_data_and_excessive_nesting(self):
        path = self.root / "package.json"
        for raw in (b"\xff", b"[]", b"[" * 10000 + b"]" * 10000, b"1" * 10000):
            with self.subTest(raw=raw[:10]):
                path.write_bytes(raw)
                inventory = repo_inventory.build_inventory(self.root)
                self.assertEqual(inventory["entry_candidates"], [])
                self.assertEqual(evidence_paths(inventory, "manifests"), {"package.json"})

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires named pipes")
    def test_manifest_replaced_by_fifo_is_never_opened(self):
        path = write_file(self.root, "package.json", "{}")
        scan = repo_inventory.scan_repository(self.root)
        path.unlink()
        os.mkfifo(path)
        with mock.patch.object(os, "open") as open_file:
            self.assertEqual(repo_inventory._package_entry_targets(path, scan), [])
            open_file.assert_not_called()
        self.assertFalse(repo_inventory.scan_repository(self.root).files)

    def test_manifest_size_checked_even_on_metadata_failure_or_growth(self):
        write_file(self.root, "boot.js")
        path = write_file(self.root, "package.json", '{"main":"boot.js"}' + " " * 1_000_000)
        scan = repo_inventory.scan_repository(self.root)
        with mock.patch.object(Path, "lstat", side_effect=PermissionError):
            self.assertFalse(repo_inventory._package_entry_targets(path, scan))
        # Simulate growth after both metadata checks. A truncated read would
        # still be valid JSON, so the extra byte must invalidate the result.
        info = path.stat()
        small = os.stat_result((*info[:6], 20, *info[7:]))
        with mock.patch.object(Path, "lstat", return_value=small), mock.patch("os.fstat", return_value=small):
            self.assertFalse(repo_inventory._package_entry_targets(path, scan))

    def test_manifest_identity_check_and_portable_fallback(self):
        path = write_file(self.root, "package.json", '{"main":"boot.js"}')
        write_file(self.root, "boot.js")
        scan = repo_inventory.scan_repository(self.root)
        with mock.patch.object(os, "supports_dir_fd", set()):
            self.assertEqual(repo_inventory._package_entry_targets(path, scan)[0][0], "boot.js")
            with mock.patch.object(Path, "resolve", return_value=self.root / "outside"):
                self.assertFalse(repo_inventory._package_entry_targets(path, scan))
            with mock.patch.object(Path, "resolve", side_effect=RuntimeError("link loop")):
                self.assertFalse(repo_inventory._package_entry_targets(path, scan))
        with mock.patch("os.fstat", return_value=(self.root / "boot.js").stat()), mock.patch("os.fdopen") as read:
            self.assertFalse(repo_inventory._package_entry_targets(path, scan))
            read.assert_not_called()

    def test_manifest_cannot_follow_a_replaced_parent(self):
        path = write_file(self.root, "pkg/package.json", "{}")
        write_file(self.root, "pkg/boot.js")
        scan = repo_inventory.scan_repository(self.root)
        (self.root / "pkg").rename(self.root / "moved")
        write_file(self.root, "moved/package.json", '{"main":"boot.js"}')
        try:
            (self.root / "pkg").symlink_to(self.root / "moved", target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertEqual(repo_inventory._package_entry_targets(path, scan), [])

    def test_manifest_replaced_by_link_after_scan(self):
        path = write_file(self.root, "package.json", "{}")
        target = write_file(self.root, "data", '{"main":"boot.js"}')
        write_file(self.root, "boot.js")
        scan = repo_inventory.scan_repository(self.root)
        before = path.lstat()
        path.unlink()
        try:
            path.symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertEqual(repo_inventory._package_entry_targets(path, scan), [])
        # Also simulate replacement between the initial lstat and open.
        with mock.patch.object(Path, "lstat", return_value=before):
            self.assertEqual(repo_inventory._package_entry_targets(path, scan), [])

    def test_root_manifest_index_and_out_of_bounds_targets(self):
        write_file(self.root, "..js")
        write_file(self.root, "index.ts")
        path = self.root / "package.json"
        for field, value in (("main", "."), ("module", "./")):
            path.write_text(json.dumps({field: value, "exports": ".", "bin": "./"}), encoding="utf-8")
            scan = repo_inventory.scan_repository(self.root)
            self.assertEqual(repo_inventory._package_entry_targets(path, scan),
                             [("index.ts", f"referenced by {field} field in package.json")])
        write_file(self.root, "index.js")
        path = write_file(self.root, "sub/pkg/package.json", '{"main":"../.."}')
        scan = repo_inventory.scan_repository(self.root)
        self.assertEqual(repo_inventory._package_entry_targets(path, scan)[0][0], "index.js")
        for target in ("", "/index.js", "../index.js", "..", r"..\index.js", "C:/index.js"):
            with self.subTest(target=target):
                self.assertIsNone(repo_inventory._normalise_manifest_target("package.json", target))

    def test_manifest_ignores_invalid_bin_values_and_external_targets(self):
        path = write_file(self.root, "package.json", '{"main":"../boot.js","bin":{"bad":1}}')
        write_file(self.root, "boot.js")
        scan = repo_inventory.scan_repository(self.root)
        self.assertFalse(repo_inventory._package_entry_targets(path, scan))

    def test_manifest_directory_targets_do_not_match_sibling_files(self):
        write_file(self.root, "packages/api.js")
        write_file(self.root, "packages/api/index.js")
        for manifest, field, value in (
            ("packages/api/package.json", "main", "."),
            ("packages/api/package.json", "module", "./"),
            ("package.json", "main", "packages/api/"),
        ):
            with self.subTest(manifest=manifest, field=field):
                payload = {field: value, "bin": "packages/api.js/", "exports": "packages/api.js/."}
                path = write_file(self.root, manifest, json.dumps(payload))
                scan = repo_inventory.scan_repository(self.root)
                self.assertEqual(
                    repo_inventory._package_entry_targets(path, scan),
                    [("packages/api/index.js", f"referenced by {field} field in {manifest}")],
                )

    def test_directory_entry_and_exact_targets_preserve_all_package_fields(self):
        write_file(self.root, "api.js")
        write_file(self.root, "api/index.js")
        payload = {
            "main": "./api/",
            "module": "./api/index",
            "exports": {".": "./api/index.js"},
            "bin": {"one": "./api/index.js", "two": "./api/index.js"},
        }
        write_file(self.root, "package.json", json.dumps(payload))
        self.assertEqual(
            repo_inventory.build_inventory(self.root)["entry_candidates"],
            [{
                "path": "api/index.js",
                "evidence": "referenced by main, module, exports, and bin fields in package.json",
            }],
        )

    def test_disappearing_top_level_file_preserves_count(self):
        path = write_file(self.root, "main.py")
        scan = repo_inventory.scan_repository(self.root)
        path.unlink()
        with mock.patch.object(Path, "iterdir", side_effect=PermissionError):
            self.assertEqual(repo_inventory._top_level_structure(scan),
                             [{"path": "main.py", "type": "other", "files": 1, "bytes": 0}])

    def test_replaced_file_named_like_ignored_directory_preserves_count(self):
        path = write_file(self.root, "BUILD")
        scan = repo_inventory.scan_repository(self.root)
        path.unlink()
        path.mkdir()
        rows = repo_inventory._top_level_structure(scan)
        self.assertEqual(sum(row["files"] for row in rows), len(scan.files))
        self.assertEqual(repo_inventory.build_inventory(self.root)["top_level_structure"], [])

    def test_native_entry_points_makefile_and_deployment_metadata(self):
        for name in ("Makefile", "cmd/api/main.go", "src/main.rs", "fly.toml"):
            write_file(self.root, name)
        result = repo_inventory.build_inventory(self.root)
        self.assertIn("Makefile", {row["language"] for row in result["language_distribution"]})
        self.assertEqual(evidence_paths(result, "deployment_and_ci"), {"fly.toml"})
        self.assertEqual({row["evidence"] for row in result["entry_candidates"]},
                         {"Go command entry under cmd directory", "Rust binary entry at src/main.rs"})

    def test_case_ties_do_not_depend_on_listing_order(self):
        names = ["readme.md", "main.py", "test_x.py", "schema.sql", "dockerfile", "go.mod"]
        names += [name.upper() for name in names]
        for name in names:
            write_file(self.root, name)
        if len(list(self.root.iterdir())) < len(names):
            self.skipTest("case-insensitive filesystem")
        with mock.patch("os.walk", return_value=[(str(self.root), [], names)]), mock.patch.object(
            Path, "iterdir", return_value=[self.root / name for name in names]
        ):
            result = repo_inventory.build_inventory(self.root)
        for key in ("documentation", "entry_candidates", "tests", "data_and_migrations",
                    "deployment_and_ci", "manifests", "top_level_structure"):
            with self.subTest(key=key):
                paths = [item["path"] for item in result[key]]
                self.assertGreaterEqual(len(paths), 2)
                self.assertEqual(paths, sorted(paths, key=lambda value: (value.casefold(), value)))

    def test_utf8_safe_renderers_and_strict_json(self):
        result = repo_inventory.build_inventory(self.root)
        result["root"] = "中文/caf\udce9.py"
        text = repo_inventory.render_json(result)
        decoded = json.loads(text.encode("utf-8"))
        self.assertIn("中文", decoded["root"])
        decoded["root"].encode("utf-8")
        repo_inventory.render_markdown(result).encode("utf-8")
        for number in (float("nan"), float("inf"), -float("inf")):
            with self.subTest(number=number), self.assertRaises(ValueError):
                repo_inventory.render_json({"value": number})

    def test_cli_writes_utf8_to_legacy_encoded_pipes(self):
        name = "架构.md"
        write_file(self.root, name)
        for fmt in ("json", "markdown"):
            with self.subTest(fmt=fmt):
                result = subprocess.run(
                    [sys.executable, str(SCRIPT_PATH), str(self.root), "--format", fmt],
                    capture_output=True,
                    env=dict(os.environ, PYTHONIOENCODING="cp1252"),
                    check=True,
                )
                output = result.stdout.decode("utf-8")
                self.assertIn(name, output)
                if fmt == "json":
                    self.assertEqual(evidence_paths(json.loads(output), "documentation"), {name})

    @unittest.skipUnless(os.name == "posix", "requires byte filenames")
    def test_non_utf8_filename_in_real_inventory(self):
        name = os.fsdecode(b"caf\xe9.md")
        try:
            write_file(self.root, name)
        except (OSError, UnicodeEncodeError) as exc:
            self.skipTest(f"cannot create non-UTF-8 filename: {exc}")
        result = repo_inventory.build_inventory(self.root)
        self.assertEqual(result["summary"]["files_scanned"], 1)
        text = repo_inventory.render_json(result)
        parsed = json.loads(text.encode("utf-8"))
        self.assertEqual(parsed["documentation"][0]["path"], name.encode("utf-8", "backslashreplace").decode())
        repo_inventory.render_markdown(result).encode("utf-8")

    def test_markdown_backslashes_pipes_and_code_spans(self):
        self.assertEqual(repo_inventory._markdown_escape("a\\|b\r\nc\rd`"), r"a\\\|b c d\`")
        result = repo_inventory.build_inventory(self.root)
        result["root"] = "one``\n# two"
        result["ignored_directories"] = ["a`\r\nb"]
        result["unreadable_directories"] = ["`x`"]
        text = repo_inventory.render_markdown(result)
        self.assertIn("```one`` # two```", text)
        self.assertIn("``a` b``", text)
        self.assertIn("`` `x` ``", text)

    def test_markdown_paths_remain_literal_and_single_line(self):
        result = repo_inventory.build_inventory(self.root)
        name = "![doc](image)<tag>&\x1b\u0085\u2028\u2029\u202e.md"
        result["documentation"] = [{"path": name, "type": "file", "evidence": "test"}]
        result["ignored_directories"] = [name]
        text = repo_inventory.render_markdown(result)
        self.assertIn(r"!\[doc\](image)&lt;tag&gt;&amp;", text)
        for control in "\x1b\u0085\u2028\u2029\u202e":
            self.assertNotIn(control, text)
        self.assertEqual(json.loads(repo_inventory.render_json(result))["documentation"][0]["path"], name)

    def test_cli_arguments_exit_codes_and_output(self):
        file = write_file(self.root, "main.py")
        for arg in ("", "  ", "x\0y", str(file), str(self.root / "absent")):
            stderr = io.StringIO()
            with self.subTest(arg=arg), redirect_stderr(stderr), self.assertRaises(SystemExit) as exc:
                repo_inventory.main([arg])
            self.assertEqual(exc.exception.code, 2)
            self.assertIn("error:", stderr.getvalue())
        for path in (file, self.root / "absent"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                repo_inventory.scan_repository(path)
        for error in (PermissionError("denied"), RuntimeError("loop")):
            with mock.patch.object(repo_inventory, "build_inventory", side_effect=error), redirect_stderr(io.StringIO()):
                self.assertEqual(repo_inventory.main([str(self.root)]), 1)
        for fmt in ("json", "markdown"):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(repo_inventory.main([str(self.root), "--format", fmt]), 0)
            self.assertIn("main.py", output.getvalue())

    def test_stylus_source_files_in_language_distribution(self):
        main_styl = write_file(self.root, "styles/main.styl", "body\n  color #111\n")
        nested_styl = write_file(self.root, "themes/NESTED/ACCENT.STYL", "a\n  color #222\n")
        base_css = write_file(self.root, "styles/base.css", "body { margin: 0; }\n")
        components_scss = write_file(self.root, "styles/components.scss", "$fg: #333;\n")
        # Excluded backups, lookalikes, and ignored directories
        write_file(self.root, "styles/main.styl.bak", "ignored\n")
        write_file(self.root, "styles/main.stylus", "ignored\n")
        write_file(self.root, "node_modules/pkg/theme.styl", "ignored\n")
        write_file(self.root, ".git/hooks/theme.styl", "ignored\n")

        inventory = repo_inventory.build_inventory(self.root)
        by_lang = {item["language"]: item for item in inventory["language_distribution"]}

        self.assertEqual(set(by_lang), {"Stylus", "CSS", "SCSS"})
        self.assertEqual(by_lang["Stylus"]["files"], 2)
        self.assertEqual(by_lang["Stylus"]["share_percent"], 50.0)
        self.assertEqual(
            by_lang["Stylus"]["bytes"],
            main_styl.stat().st_size + nested_styl.stat().st_size,
        )
        self.assertEqual(by_lang["CSS"]["files"], 1)
        self.assertEqual(by_lang["CSS"]["bytes"], base_css.stat().st_size)
        self.assertEqual(by_lang["SCSS"]["files"], 1)
        self.assertEqual(by_lang["SCSS"]["bytes"], components_scss.stat().st_size)

        json_out = repo_inventory.render_json(inventory)
        self.assertEqual(json.loads(json_out)["language_distribution"], inventory["language_distribution"])
        md_out = repo_inventory.render_markdown(inventory)
        self.assertIn("Stylus", md_out)
        self.assertEqual(md_out, repo_inventory.render_markdown(repo_inventory.build_inventory(self.root)))

    def test_named_rmd_project_documents_are_documentation_evidence(self):
        named = {
            "README.Rmd", "Readme.en.RMD", "guide/Design.Rmd",
            "pkg/CHANGELOG.rmd", "src/SECURITY.RMD",
        }
        ordinary = {
            "analysis.Rmd", "notebook/plot.Rmd", "README.Rmd.bak",
            "README.rmd.orig", "README.Rmd.example", "myREADME.Rmd",
            "README.Rmdx", "node_modules/pkg/README.Rmd", ".git/README.Rmd",
        }
        reason = "well-known project documentation filename"
        expected = {path: reason for path in named}
        for order in (sorted(named | ordinary), sorted(named | ordinary, reverse=True)):
            with self.subTest(reversed=order[0] > order[-1]), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for path in order:
                    write_file(root, path)

                inventory = repo_inventory.build_inventory(root)
                evidence = {item["path"]: item["evidence"] for item in inventory["documentation"]}
                self.assertEqual(evidence, expected)

                data = json.loads(repo_inventory.render_json(inventory))
                markdown = repo_inventory.render_markdown(inventory)
                self.assertEqual(data["documentation"], inventory["documentation"])
                for path in named:
                    self.assertIn(f"| {path} | file | {reason} |", markdown)
                self.assertEqual(markdown, repo_inventory.render_markdown(repo_inventory.build_inventory(root)))

    def test_standalone_htm_documentation_filenames(self):
        named = "well-known project documentation filename"
        under_docs = "file under documentation or architecture directory"
        named_files = {
            "README.htm": named,
            "CHANGELOG.htm": named,
            "CONTRIBUTING.htm": named,
            "guide/CHANGELOG.HTM": named,
            "pkg/README.htm": named,
            "docs/CHANGELOG.htm": under_docs,
            "README": named,
            "CHANGELOG.html": named,
            "CONTRIBUTING.HTML": named,
        }
        ordinary = {
            "index.htm", "src/page.htm", "README.htm.bak", "README.htm.orig",
            "README.htm.example", "myREADME.htm", "README.htmz",
            "node_modules/pkg/README.htm", ".git/README.htm",
        }
        files = [(path, 16) for path in sorted(set(named_files) | ordinary)]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        evidence = {item["path"]: (item["type"], item["evidence"]) for item in data["documentation"]}
        expected = {
            **{path: ("file", reason) for path, reason in named_files.items()},
            "docs": ("directory", "documentation or architecture directory name"),
        }
        self.assertEqual(expected, {path: evidence[path] for path in expected})
        for path in ordinary:
            self.assertNotIn(path, evidence)
        for path, reason in named_files.items():
            self.assertIn(f"| {path} | file | {reason} |", markdown)

        html_files = [
            path for path, _ in files
            if Path(path).suffix.casefold() in {".htm", ".html"}
            and not any(part in repo_inventory.IGNORED_DIRECTORY_NAMES for part in Path(path).parts[:-1])
        ]
        by_language = {row["language"]: row for row in data["language_distribution"]}
        self.assertEqual(by_language["HTML"]["files"], len(html_files))
        self.assertEqual(by_language["HTML"]["bytes"], 16 * len(html_files))

    def test_backup_and_orig_suffixes_are_not_test_filename_evidence(self):
        pattern = "test filename pattern"
        under_tests = "file under test directory"
        config = "test framework configuration"
        positives = {
            "src/test_auth.py": pattern,
            "lib/cart.test.ts": pattern,
            "api/user.spec.js": pattern,
            "tests/CartTest.php": under_tests,
            "pytest.ini": config,
            "tests/conftest.py": config,
            "tests/test_sample.py": under_tests,
            # Test-directory evidence takes precedence, so a backup there stays classified by directory.
            "tests/test_sample.py.orig": under_tests,
        }
        backups = {
            "src/test_auth.py.bak", "lib/cart.test.ts.orig", "api/user.spec.js.BAK",
            "src/test_auth.py.ORIG", "pytest.ini.bak",
        }
        files = [(path, 16) for path in sorted(set(positives) | backups)]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        evidence = {item["path"]: item["evidence"] for item in data["tests"]}
        self.assertEqual(positives, {path: evidence[path] for path in positives})
        for path in backups:
            self.assertNotIn(path, evidence)
        for path, reason in positives.items():
            self.assertIn(f"| {path} | file | {reason} |", markdown)
        tests_section = markdown.split("## Tests\n", 1)[1].split("\n## Documentation", 1)[0]
        for path in backups:
            self.assertNotIn(f"| {path} | file |", tests_section)

    def test_editor_swap_and_tilde_backups_are_not_test_filename_evidence(self):
        files = [
            ("src/.cart.test.ts.swp", 11),
            ("api/.user.spec.js.swo", 13),
            ("src/test_auth.py~", 17),
            ("src/.extra.test.TS.SWP", 19),
            ("src/test_misc.py.SWO", 23),
            ("src/cart.test.ts", 29),
            ("api/user.spec.js", 31),
            ("src/test_auth.py", 37),
            ("pytest.ini", 41),
            ("tests/readme.py", 43),
            ("tests/test_current.py~", 47),
            ("src/test_swo_valid.swo.ts", 53),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        pattern = "test filename pattern"
        expected_tests = [
            ("api/user.spec.js", "file", pattern),
            ("pytest.ini", "file", "test framework configuration"),
            ("src/cart.test.ts", "file", pattern),
            ("src/test_auth.py", "file", pattern),
            ("src/test_swo_valid.swo.ts", "file", pattern),
            ("tests", "directory", "test directory name"),
            ("tests/readme.py", "file", "file under test directory"),
            # Existing test-directory evidence is intentionally unchanged.
            ("tests/test_current.py~", "file", "file under test directory"),
        ]
        self.assertEqual(
            data["tests"],
            [
                {"path": path, "type": kind, "evidence": reason}
                for path, kind, reason in expected_tests
            ],
        )
        tests_section = markdown.split("## Tests\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(
            tests_section.strip().splitlines(),
            ["| Path | Type | Evidence |", "| --- | --- | --- |"]
            + [f"| {path} | {kind} | {reason} |" for path, kind, reason in expected_tests],
        )

        # Backups remain part of the file scan, but are not recognized languages.
        self.assertEqual(
            data["summary"],
            {
                "files_scanned": 12,
                "directories_scanned": 3,
                "ignored_directories": 0,
                "unreadable_directories": 0,
                "complete": True,
            },
        )
        self.assertEqual(
            data["top_level_structure"],
            [
                {"path": "api", "type": "directory", "files": 2, "bytes": 44},
                {"path": "pytest.ini", "type": "file", "files": 1, "bytes": 41},
                {"path": "src", "type": "directory", "files": 7, "bytes": 189},
                {"path": "tests", "type": "directory", "files": 2, "bytes": 90},
            ],
        )
        self.assertEqual(
            data["language_distribution"],
            [
                {"language": "TypeScript", "files": 2, "bytes": 82, "share_percent": 40.0},
                {"language": "Python", "files": 2, "bytes": 80, "share_percent": 40.0},
                {"language": "JavaScript", "files": 1, "bytes": 31, "share_percent": 20.0},
            ],
        )
        self.assertIn("- Files scanned: 12", markdown)
        self.assertIn("- Directories scanned: 3", markdown)
        languages_section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(
            [line for line in languages_section.splitlines() if line.startswith("|")],
            [
                "| Language | Files | Bytes | Share of recognized files |",
                "| --- | --- | --- | --- |",
                "| TypeScript | 2 | 82 | 40.0% |",
                "| Python | 2 | 80 | 40.0% |",
                "| JavaScript | 1 | 31 | 20.0% |",
            ],
        )

    def test_karma_config_files_are_explicit_test_framework_configuration(self):
        config = "test framework configuration"
        under_tests = "file under test directory"
        positives = {
            "karma.conf.js": config,
            "karma.conf.coffee": config,
            "karma.conf.ts": config,
            "packages/web/karma.conf.js": config,
            "services/api/karma.conf.coffee": config,
            ".config/karma.conf.ts": config,
            ".config/KARMA.CONF.JS": config,
            "tests/karma.conf.js": config,
            "tests/.config/karma.conf.ts": config,
        }
        near_matches = {
            "karma.conf.js.bak",
            "karma.conf.ts.orig",
            "karma.conf.coffee.example",
            "karma.conf.json",
            "karma.conf.mjs",
            "karma.conf.cts",
            "mykarma.conf.js",
            "karma.config.js",
            "node_modules/pkg/karma.conf.js",
            ".git/karma.conf.js",
            ".config/karma.conf.json",
        }
        files = [(path, 16) for path in sorted(set(positives) | near_matches)]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        evidence = {item["path"]: item["evidence"] for item in data["tests"]}
        self.assertEqual(positives, {path: evidence[path] for path in positives})
        for path in near_matches:
            self.assertNotIn(path, evidence)
        for path, reason in positives.items():
            self.assertIn(f"| {path} | file | {reason} |", markdown)
        tests_section = markdown.split("## Tests\n", 1)[1].split("\n## Documentation", 1)[0]
        for path in near_matches:
            self.assertNotIn(f"| {path} | file |", tests_section)

        counted_by_language = {
            "JavaScript": {".js", ".mjs"},
            "TypeScript": {".ts", ".cts"},
        }
        by_language = {row["language"]: row for row in data["language_distribution"]}
        for language, suffixes in counted_by_language.items():
            counted = [
                path for path, _ in files
                if Path(path).suffix.casefold() in suffixes
                and not any(part in repo_inventory.IGNORED_DIRECTORY_NAMES for part in Path(path).parts[:-1])
            ]
            self.assertEqual(by_language[language]["files"], len(counted))
            self.assertEqual(by_language[language]["bytes"], 16 * len(counted))

    def test_conventional_tests_pest_php_is_framework_configuration(self):
        config = "test framework configuration"
        under_tests = "file under test directory"
        positives = {
            "tests/Pest.php": config,
            "svc/TESTS/PEST.PHP": config,
            "tests/phpunit.xml": config,
        }
        directories = {
            "tests": ("directory", "test directory name"),
            "svc/TESTS": ("directory", "test directory name"),
        }
        controls = {
            "tests/Feature/Pest.php": ("file", under_tests),
            "tests/PestTest.php": ("file", under_tests),
            "tests/Pest.php.bak": ("file", under_tests),
            "tests/PEST.PHP.orig": ("file", under_tests),
        }
        excluded = {
            "Pest.php", "src/Pest.php", "src/PestConfig.php", "Pest.php.bak",
            "node_modules/pkg/tests/Pest.php", ".git/tests/Pest.php",
        }
        files = [(path, 16) for path in sorted(set(positives) | set(controls) | excluded)]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        evidence = {
            item["path"]: (item["type"], item["evidence"])
            for item in data["tests"]
        }
        expected = {
            **directories,
            **{path: ("file", reason) for path, reason in positives.items()},
            **controls,
        }
        self.assertEqual(expected, {path: evidence[path] for path in expected})
        self.assertEqual(set(evidence), set(expected))
        for path, (kind, reason) in expected.items():
            self.assertIn(f"| {path} | {kind} | {reason} |", markdown)
        for path in excluded:
            self.assertNotIn(path, evidence)

        by_language = {row["language"]: row for row in data["language_distribution"]}
        counted_php = [
            path for path, _ in files
            if repo_inventory._language_for_path(Path(path)) == "PHP"
            and not any(part in repo_inventory.IGNORED_DIRECTORY_NAMES for part in Path(path).parts[:-1])
        ]
        self.assertEqual(by_language["PHP"]["files"], len(counted_php))
        self.assertEqual(by_language["PHP"]["bytes"], 16 * len(counted_php))

    def test_named_ada_files_in_language_distribution(self):
        files = [
            ("src/main.adb", 10),
            ("src/Package.ADS", 20),
            ("main.c", 90),
            (".adb", 5),
            (".ads", 6),
            ("src/main.adb.bak", 7),
            ("src/Package.ads~", 8),
            ("node_modules/pkg/dep.adb", 9),
            (".git/cache.ads", 11),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        self.assertEqual(
            json.loads(rendered_json)["language_distribution"],
            [
                {"language": "Ada", "files": 2, "bytes": 30, "share_percent": 66.7},
                {"language": "C", "files": 1, "bytes": 90, "share_percent": 33.3},
            ],
        )
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(
            [line for line in section.splitlines() if line.startswith("|")],
            [
                "| Language | Files | Bytes | Share of recognized files |",
                "| --- | --- | --- | --- |",
                "| Ada | 2 | 30 | 66.7% |",
                "| C | 1 | 90 | 33.3% |",
            ],
        )

    def test_named_mlir_files_in_language_distribution(self):
        files = [
            ("module.mlir", 10),
            ("src/passes/lower.MLIR", 20),
            ("driver.py", 90),
            (".mlir", 5),
            ("src/module.mlirbc", 6),
            ("module.mlir.bak", 7),
            ("node_modules/pkg/dep.mlir", 8),
            (".git/cache.mlir", 9),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        self.assertEqual(
            json.loads(rendered_json)["language_distribution"],
            [
                {"language": "MLIR", "files": 2, "bytes": 30, "share_percent": 66.7},
                {"language": "Python", "files": 1, "bytes": 90, "share_percent": 33.3},
            ],
        )
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(
            [line for line in section.splitlines() if line.startswith("|")],
            [
                "| Language | Files | Bytes | Share of recognized files |",
                "| --- | --- | --- | --- |",
                "| MLIR | 2 | 30 | 66.7% |",
                "| Python | 1 | 90 | 33.3% |",
            ],
        )

    def test_named_coffeescript_files_in_language_distribution(self):
        files = [
            ("src/main.coffee", 10),
            ("docs/demo.LITCOFFEE", 20),
            ("main.js", 90),
            # A bare extension, a backup and an ignored directory are not sources.
            (".coffee", 5),
            (".litcoffee", 6),
            ("src/main.coffee.bak", 7),
            ("docs/demo.litcoffee~", 9),
            ("node_modules/pkg/dep.coffee", 8),
            (".git/cache.litcoffee", 10),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        self.assertEqual(
            json.loads(rendered_json)["language_distribution"],
            [
                {"language": "CoffeeScript", "files": 2, "bytes": 30, "share_percent": 66.7},
                {"language": "JavaScript", "files": 1, "bytes": 90, "share_percent": 33.3},
            ],
        )
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(
            [line for line in section.splitlines() if line.startswith("|")],
            [
                "| Language | Files | Bytes | Share of recognized files |",
                "| --- | --- | --- | --- |",
                "| CoffeeScript | 2 | 30 | 66.7% |",
                "| JavaScript | 1 | 90 | 33.3% |",
            ],
        )

    def test_named_purescript_files_in_language_distribution(self):
        files = [
            ("src/Main.purs", 10),
            ("lib/Tools.PURS", 20),
            ("main.js", 90),
            # A bare extension, a backup and an ignored directory are not sources.
            (".purs", 5),
            ("src/Main.purs.bak", 7),
            ("node_modules/pkg/dep.purs", 8),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        self.assertEqual(
            json.loads(rendered_json)["language_distribution"],
            [
                {"language": "PureScript", "files": 2, "bytes": 30, "share_percent": 66.7},
                {"language": "JavaScript", "files": 1, "bytes": 90, "share_percent": 33.3},
            ],
        )
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(
            [line for line in section.splitlines() if line.startswith("|")],
            [
                "| Language | Files | Bytes | Share of recognized files |",
                "| --- | --- | --- | --- |",
                "| PureScript | 2 | 30 | 66.7% |",
                "| JavaScript | 1 | 90 | 33.3% |",
            ],
        )

    def test_named_vhdl_files_in_language_distribution(self):
        files = [
            ("rtl/top.vhdl", 10),
            ("sim/TB.VHDL", 20),
            ("main.py", 90),
            # A bare extension, a backup and an ignored directory are not sources.
            (".vhdl", 5),
            ("rtl/top.vhdl.bak", 7),
            ("node_modules/pkg/dep.vhdl", 8),
            # `.vhd` can be a virtual hard disk, so it stays unrecognized.
            ("rtl/legacy.vhd", 9),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        self.assertEqual(
            json.loads(rendered_json)["language_distribution"],
            [
                {"language": "VHDL", "files": 2, "bytes": 30, "share_percent": 66.7},
                {"language": "Python", "files": 1, "bytes": 90, "share_percent": 33.3},
            ],
        )
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(
            [line for line in section.splitlines() if line.startswith("|")],
            [
                "| Language | Files | Bytes | Share of recognized files |",
                "| --- | --- | --- | --- |",
                "| VHDL | 2 | 30 | 66.7% |",
                "| Python | 1 | 90 | 33.3% |",
            ],
        )

    def test_named_cython_files_in_language_distribution(self):
        files = [
            ("src/impl.pyx", 40),
            ("src/impl.pxd", 30),
            ("include/types.PXI", 50),
            ("app.py", 200),
            # A bare suffix, a backup, a near-match and an ignored directory are not sources.
            (".pyx", 5),
            ("src/impl.pyx.bak", 7),
            ("src/impl.pyxx", 8),
            ("node_modules/pkg/dep.pyx", 9),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        self.assertEqual(
            json.loads(rendered_json)["language_distribution"],
            [
                {"language": "Cython", "files": 3, "bytes": 120, "share_percent": 75.0},
                {"language": "Python", "files": 1, "bytes": 200, "share_percent": 25.0},
            ],
        )
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(
            [line for line in section.splitlines() if line.startswith("|")],
            [
                "| Language | Files | Bytes | Share of recognized files |",
                "| --- | --- | --- | --- |",
                "| Cython | 3 | 120 | 75.0% |",
                "| Python | 1 | 200 | 25.0% |",
            ],
        )

    def test_named_emacs_lisp_source_files_in_language_distribution(self):
        files = [
            ("init.el", 10),
            ("lisp/mode.el", 20),
            ("LISP/UPPER.EL", 30),
            ("app.py", 40),
            (".el", 5),
            ("lisp/mode.elc", 12),
            ("lisp/mode.eln", 14),
            ("lisp/mode.el~", 8),
            ("lisp/mode.el.bak", 9),
            ("node_modules/pkg/dep.el", 11),
            (".git/hooks/check.el", 13),
        ]
        rendered_json, markdown = assert_inventory_order_independent(self, files)
        data = json.loads(rendered_json)
        self.assertEqual(
            data["language_distribution"],
            [
                {"language": "Emacs Lisp", "files": 3, "bytes": 60, "share_percent": 75.0},
                {"language": "Python", "files": 1, "bytes": 40, "share_percent": 25.0},
            ],
        )
        section = markdown.split("## Language distribution\n", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(
            [line for line in section.splitlines() if line.startswith("|")],
            [
                "| Language | Files | Bytes | Share of recognized files |",
                "| --- | --- | --- | --- |",
                "| Emacs Lisp | 3 | 60 | 75.0% |",
                "| Python | 1 | 40 | 25.0% |",
            ],
        )

    def test_docusaurus_generated_directories_are_excluded(self):
        baseline_files = [
            ("docusaurus.config.js", 20),
            ("website/docusaurus.config.ts", 30),
            ("docs/intro.md", 40),
            (".docusaurus-notes/note.md", 10),
            ("src/main.js", 50),
        ]
        with_generated = baseline_files + [
            (".docusaurus/routes.js", 200),
            (".docusaurus/globalData.json", 300),
            ("website/.docusaurus/routes.js", 400),
            ("website/.docusaurus/globalData.json", 500),
        ]
        base_json, _ = assert_inventory_order_independent(self, baseline_files)
        generated_json, _ = assert_inventory_order_independent(self, with_generated)
        base_data = json.loads(base_json)
        generated_data = json.loads(generated_json)

        self.assertEqual(
            generated_data["ignored_directories"],
            [".docusaurus", "website/.docusaurus"],
        )
        self.assertEqual(
            base_data["summary"],
            {
                "files_scanned": 5,
                "directories_scanned": 4,
                "ignored_directories": 0,
                "unreadable_directories": 0,
                "complete": True,
            },
        )
        self.assertEqual(
            generated_data["summary"],
            {**base_data["summary"], "ignored_directories": 2},
        )
        self.assertEqual(
            generated_data["language_distribution"],
            [
                {"language": "JavaScript", "files": 2, "bytes": 70, "share_percent": 40.0},
                {"language": "Markdown", "files": 2, "bytes": 50, "share_percent": 40.0},
                {"language": "TypeScript", "files": 1, "bytes": 30, "share_percent": 20.0},
            ],
        )
        for key in ("language_distribution", "documentation", "entry_candidates"):
            self.assertEqual(generated_data[key], base_data[key], key)
        self.assertTrue(
            {
                "docusaurus.config.js",
                "website/docusaurus.config.ts",
                "docs/intro.md",
                ".docusaurus-notes/note.md",
            }.issubset(evidence_paths(generated_data, "documentation"))
        )
        self.assertEqual(
            evidence_paths(generated_data, "entry_candidates"), {"src/main.js"}
        )

    def test_svelte_kit_generated_directories_are_excluded(self):
        baseline_files = [
            ("src/routes/+page.svelte", 30),
            ("docs/svelte-kit/example.ts", 25),
            (".svelte-kit-notes/note.md", 20),
            ("apps/web/src/index.js", 35),
        ]
        with_generated = baseline_files + [
            (".svelte-kit/output/client/app.js", 200),
            ("apps/web/.svelte-kit/generated/root.ts", 150),
        ]
        base_json, _ = assert_inventory_order_independent(self, baseline_files)
        gen_json, _ = assert_inventory_order_independent(self, with_generated)
        base_data = json.loads(base_json)
        gen_data = json.loads(gen_json)

        self.assertEqual(gen_data["summary"]["files_scanned"], base_data["summary"]["files_scanned"])
        self.assertEqual(gen_data["summary"]["directories_scanned"], base_data["summary"]["directories_scanned"])
        self.assertEqual(gen_data["summary"]["ignored_directories"], 2)
        self.assertEqual(gen_data["language_distribution"], base_data["language_distribution"])
        self.assertEqual(gen_data["entry_candidates"], base_data["entry_candidates"])
        self.assertIn(".svelte-kit", gen_data["ignored_directories"])
        self.assertIn("apps/web/.svelte-kit", gen_data["ignored_directories"])
        self.assertNotIn(".svelte-kit-notes", gen_data["ignored_directories"])
        self.assertNotIn("docs/svelte-kit", gen_data["ignored_directories"])

    def test_nuxt_generated_directories_are_excluded(self):
        baseline_files = [
            ("pages/index.vue", 30),
            ("nuxt.config.ts", 25),
            ("docs/nuxt/guide.vue", 28),
            (".nuxt-notes/demo.vue", 20),
            ("apps/web/pages/app.vue", 35),
        ]
        with_generated = baseline_files + [
            (".nuxt/nuxt.d.ts", 200),
            (".nuxt/types/tsconfig.json", 180),
            (".nuxt/dist/server/entry.js", 220),
            ("apps/web/.nuxt/app.config.mjs", 150),
            ("apps/web/.nuxt/types/routes.d.ts", 140),
        ]
        base_json, _ = assert_inventory_order_independent(self, baseline_files)
        gen_json, _ = assert_inventory_order_independent(self, with_generated)
        base_data = json.loads(base_json)
        gen_data = json.loads(gen_json)

        self.assertEqual(gen_data["summary"]["files_scanned"], base_data["summary"]["files_scanned"])
        self.assertEqual(gen_data["summary"]["directories_scanned"], base_data["summary"]["directories_scanned"])
        self.assertEqual(gen_data["summary"]["ignored_directories"], 2)
        self.assertEqual(gen_data["language_distribution"], base_data["language_distribution"])
        self.assertEqual(gen_data["entry_candidates"], base_data["entry_candidates"])
        self.assertIn(".nuxt", gen_data["ignored_directories"])
        self.assertIn("apps/web/.nuxt", gen_data["ignored_directories"])
        self.assertNotIn(".nuxt-notes", gen_data["ignored_directories"])
        self.assertNotIn("docs/nuxt", gen_data["ignored_directories"])

    def test_parcel_cache_generated_directories_are_excluded(self):
        baseline_files = [
            ("src/app.js", 50),
            ("apps/web/src/index.js", 35),
            (".parcelrc", 40),
            ("parcel-cache/notes.md", 20),
            (".parcel-cache-notes/note.md", 20),
            ("package.json", 30),
            ("package-lock.json", 25),
        ]
        with_generated = baseline_files + [
            (".parcel-cache/cache.json", 200),
            (".parcel-cache/types/entry.js", 150),
            ("apps/web/.parcel-cache/data.json", 180),
        ]
        base_json, base_markdown = assert_inventory_order_independent(self, baseline_files)
        gen_json, gen_markdown = assert_inventory_order_independent(self, with_generated)
        base_data = json.loads(base_json)
        gen_data = json.loads(gen_json)

        self.assertEqual(
            gen_data["ignored_directories"],
            [".parcel-cache", "apps/web/.parcel-cache"],
        )
        self.assertEqual(
            gen_data["summary"],
            {**base_data["summary"], "ignored_directories": 2},
        )
        for key in (
            "language_distribution",
            "manifests",
            "lockfiles",
            "entry_candidates",
            "documentation",
            "tests",
            "data_and_migrations",
            "deployment_and_ci",
        ):
            self.assertEqual(gen_data[key], base_data[key], key)
        self.assertEqual(
            evidence_paths(gen_data, "documentation"),
            {".parcel-cache-notes/note.md", "parcel-cache/notes.md"},
        )
        self.assertEqual(evidence_paths(gen_data, "entry_candidates"), {"src/app.js", "apps/web/src/index.js"})
        self.assertEqual(
            [item["path"] for item in gen_data["manifests"]], ["package.json"]
        )
        self.assertEqual(
            [item["path"] for item in gen_data["lockfiles"]], ["package-lock.json"]
        )

        # The Markdown report carries the same evidence and only reports the
        # generated directories, never their files, as ignored.
        for path in (".parcelrc", "parcel-cache/notes.md", ".parcel-cache-notes/note.md"):
            self.assertIn(path, gen_markdown)
        for path in (".parcel-cache/cache.json", ".parcel-cache/types/entry.js", "apps/web/.parcel-cache/data.json"):
            self.assertNotIn(path, gen_markdown)
        self.assertIn("- `.parcel-cache`", gen_markdown)
        self.assertIn("- `apps/web/.parcel-cache`", gen_markdown)
        self.assertNotIn("- `parcel-cache`", gen_markdown)
        self.assertNotIn("- `.parcel-cache-notes`", gen_markdown)
        self.assertEqual(
            _markdown_evidence_sections(base_markdown),
            _markdown_evidence_sections(gen_markdown),
        )

    def test_a_scan_root_named_vitepress_keeps_an_ordinary_cache(self):
        files = [
            ("cache/helper.js", 20),
            ("src/index.js", 30),
            (".vitepress/config.mts", 15),
            ("docs/.vitepress/theme/index.ts", 25),
        ]
        base_json, base_markdown = assert_named_root_order_independent(self, ".vitepress", files)
        with_cache = files + [
            (".vitepress/cache/deps/chunk.js", 200),
            ("docs/.vitepress/cache/deps/chunk.js", 150),
        ]
        gen_json, gen_markdown = assert_named_root_order_independent(
            self, ".vitepress", with_cache
        )
        base_data = json.loads(base_json)
        gen_data = json.loads(gen_json)

        # The root's own name does not make `cache/` generated output.
        self.assertEqual(
            gen_data["language_distribution"],
            [
                {"language": "JavaScript", "files": 2, "bytes": 50, "share_percent": 50.0},
                {"language": "TypeScript", "files": 2, "bytes": 40, "share_percent": 50.0},
            ],
        )
        self.assertEqual(gen_data["language_distribution"], base_data["language_distribution"])
        self.assertEqual(
            gen_data["summary"],
            {**base_data["summary"], "ignored_directories": 2},
        )
        for key in (
            "manifests",
            "lockfiles",
            "entry_candidates",
            "data_and_migrations",
            "deployment_and_ci",
            "tests",
            "documentation",
        ):
            self.assertEqual(gen_data[key], base_data[key], key)
        self.assertEqual(
            sorted(gen_data["ignored_directories"]),
            [".vitepress/cache", "docs/.vitepress/cache"],
        )
        self.assertIn("- `.vitepress/cache`", gen_markdown)
        self.assertIn("- `docs/.vitepress/cache`", gen_markdown)
        self.assertNotIn("chunk.js", gen_markdown)
        self.assertEqual(
            _markdown_evidence_sections(base_markdown),
            _markdown_evidence_sections(gen_markdown),
        )

    def test_vitepress_cache_directories_are_excluded(self):
        baseline_files = [
            (".vitepress/config.mts", 20),
            ("docs/.vitepress/theme/index.ts", 30),
            ("cache/data.js", 25),
            (".vitepress/cache-notes/note.js", 15),
            ("docs/guide.md", 10),
        ]
        with_generated = baseline_files + [
            (".vitepress/cache/deps/_metadata.json", 200),
            (".vitepress/cache/deps/chunk.js", 180),
            ("docs/.vitepress/cache/deps/_metadata.json", 150),
            ("docs/.vitepress/cache/deps/chunk.js", 140),
        ]
        base_json, _ = assert_inventory_order_independent(self, baseline_files)
        gen_json, _ = assert_inventory_order_independent(self, with_generated)
        base_data = json.loads(base_json)
        gen_data = json.loads(gen_json)

        self.assertEqual(gen_data["summary"]["files_scanned"], base_data["summary"]["files_scanned"])
        self.assertEqual(gen_data["language_distribution"], base_data["language_distribution"])
        self.assertEqual(gen_data["entry_candidates"], base_data["entry_candidates"])
        self.assertEqual(
            sorted(gen_data["ignored_directories"]),
            [".vitepress/cache", "docs/.vitepress/cache"],
        )

    def test_wrangler_tmp_directories_are_excluded(self):
        baseline_files = [
            ("wrangler.toml", 40),
            ("package.json", 50),
            (".wrangler/state/data.json", 20),
            (".wrangler/tmp-notes/note.js", 15),
            ("tmp/helper.js", 25),
            ("apps/worker/wrangler.jsonc", 35),
            ("apps/worker/.wrangler/tmp", 12),
            ("apps/worker/src/index.js", 30),
        ]
        with_generated = baseline_files + [
            (".wrangler/tmp/bundle-abc/index.js", 200),
            (".wrangler/tmp/bundle-abc/index.js.map", 180),
            ("apps/edge/.wrangler/tmp/bundle-xyz/worker.js", 160),
            ("apps/edge/.wrangler/tmp/bundle-xyz/package.json", 90),
        ]
        base_json, base_markdown = assert_inventory_order_independent(self, baseline_files)
        gen_json, gen_markdown = assert_inventory_order_independent(self, with_generated)
        base_data = json.loads(base_json)
        gen_data = json.loads(gen_json)

        self.assertEqual(gen_data["summary"]["files_scanned"], base_data["summary"]["files_scanned"])
        self.assertEqual(gen_data["summary"]["files_scanned"], len(baseline_files))
        self.assertEqual(gen_data["language_distribution"], base_data["language_distribution"])
        self.assertEqual(gen_data["manifests"], base_data["manifests"])
        self.assertEqual(gen_data["entry_candidates"], base_data["entry_candidates"])
        self.assertEqual(gen_data["deployment_and_ci"], base_data["deployment_and_ci"])
        self.assertEqual(
            sorted(gen_data["ignored_directories"]),
            [".wrangler/tmp", "apps/edge/.wrangler/tmp"],
        )
        # Confirm regular files named `tmp`, ordinary `tmp/`, and `.wrangler/tmp-notes/` remain counted.
        top_level = {entry["path"]: entry["files"] for entry in gen_data["top_level_structure"]}
        self.assertEqual(top_level[".wrangler"], 2)
        self.assertEqual(top_level["tmp"], 1)
        self.assertEqual(top_level["apps"], 3)
        for kept in ("wrangler.toml", "apps/worker/wrangler.jsonc"):
            self.assertIn(kept, gen_markdown)
        for excluded in (
            ".wrangler/tmp/bundle-abc/index.js",
            "apps/edge/.wrangler/tmp/bundle-xyz/worker.js",
        ):
            self.assertNotIn(excluded, gen_markdown)
        self.assertIn("- `.wrangler/tmp`", gen_markdown)
        self.assertIn("- `apps/edge/.wrangler/tmp`", gen_markdown)
        self.assertNotIn("- `tmp`", gen_markdown)
        self.assertNotIn("- `.wrangler/tmp-notes`", gen_markdown)
        self.assertEqual(
            _markdown_evidence_sections(base_markdown),
            _markdown_evidence_sections(gen_markdown),
        )

    def test_wrangler_named_scan_root_keeps_ordinary_tmp(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / ".wrangler"
            files = {
                "tmp/helper.js": b"export const ok = true;\n",
                "src/index.js": b"console.log('hi');\n",
                ".wrangler/tmp/bundle.js": b"/* generated */\n",
                "apps/edge/.wrangler/tmp/worker.js": b"/* generated */\n",
            }
            for rel, content in files.items():
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)

            inventory = repo_inventory.build_inventory(root)

        self.assertEqual(inventory["summary"]["files_scanned"], 2)
        self.assertEqual(
            sorted(inventory["ignored_directories"]),
            [".wrangler/tmp", "apps/edge/.wrangler/tmp"],
        )
        top_level = {entry["path"]: entry["files"] for entry in inventory["top_level_structure"]}
        self.assertEqual(top_level["tmp"], 1)
        self.assertEqual(top_level["src"], 1)


    def test_sass_cache_directories_are_excluded(self):
        baseline_files = [
            ("styles/main.scss", 30),
            ("styles/_variables.sass", 20),
            ("docs/.sass-cache", 12),
            (".sass-cache-notes/readme.md", 15),
            ("theme/site.css", 25),
            ("sub/notes.md", 10),
        ]
        with_cache = baseline_files + [
            (".sass-cache/3f2a9c/main.scssc", 200),
            (".sass-cache/6b1d04/_variables.sassc", 180),
            ("theme/.sass-cache/91e7aa/site.scssc", 160),
        ]
        base_json, base_markdown = assert_inventory_order_independent(self, baseline_files)
        gen_json, gen_markdown = assert_inventory_order_independent(self, with_cache)
        base_data = json.loads(base_json)
        gen_data = json.loads(gen_json)

        self.assertEqual(
            gen_data["summary"],
            {**base_data["summary"], "ignored_directories": 2},
        )
        for key in (
            "top_level_structure",
            "language_distribution",
            "manifests",
            "lockfiles",
            "entry_candidates",
            "data_and_migrations",
            "deployment_and_ci",
            "tests",
            "documentation",
        ):
            self.assertEqual(gen_data[key], base_data[key], key)
        self.assertEqual(
            sorted(gen_data["ignored_directories"]),
            [".sass-cache", "theme/.sass-cache"],
        )
        # The cache files are gone, and the Sass sources and lookalikes stay.
        self.assertIn("- `.sass-cache`", gen_markdown)
        self.assertIn("- `theme/.sass-cache`", gen_markdown)
        self.assertNotIn("scssc", gen_markdown)
        self.assertNotIn("sassc", gen_markdown)
        self.assertEqual(
            _markdown_evidence_sections(base_markdown),
            _markdown_evidence_sections(gen_markdown),
        )


    def test_cmake_generated_directories_are_excluded(self):
        baseline_files = [
            ("CMakeLists.txt", 30),
            ("cmake/CompilerWarnings.cmake", 25),
            ("docs/CMakeFiles", 12),
            ("CMakeFiles-notes/readme.md", 20),
            ("src/main.c", 40),
            ("CMakeUserPresets.json", 15),
            ("sub/notes.md", 10),
        ]
        with_probes = baseline_files + [
            ("CMakeFiles/3.28.1/CMakeCCompilerId.c", 200),
            ("CMakeFiles/CMakeCXXCompilerId.cpp", 180),
            ("sub/CMakeFiles/3.28/CMakeCCompilerId.c", 160),
        ]
        base_json, base_markdown = assert_inventory_order_independent(self, baseline_files)
        gen_json, gen_markdown = assert_inventory_order_independent(self, with_probes)
        base_data = json.loads(base_json)
        gen_data = json.loads(gen_json)

        self.assertEqual(
            gen_data["summary"],
            {**base_data["summary"], "ignored_directories": 2},
        )
        for key in (
            "top_level_structure",
            "language_distribution",
            "manifests",
            "lockfiles",
            "entry_candidates",
            "data_and_migrations",
            "deployment_and_ci",
            "tests",
            "documentation",
        ):
            self.assertEqual(gen_data[key], base_data[key], key)
        self.assertEqual(
            sorted(gen_data["ignored_directories"]),
            ["CMakeFiles", "sub/CMakeFiles"],
        )
        # The compiler probes are gone, and the kept CMake files stay in the report.
        self.assertIn("- `CMakeFiles`", gen_markdown)
        self.assertIn("- `sub/CMakeFiles`", gen_markdown)
        self.assertIn("CMakeFiles-notes/readme.md", base_markdown)
        self.assertIn("docs/CMakeFiles", base_markdown)
        self.assertNotIn("CMakeCCompilerId", gen_markdown)
        self.assertNotIn("CMakeCXXCompilerId", gen_markdown)
        self.assertEqual(
            _markdown_evidence_sections(base_markdown),
            _markdown_evidence_sections(gen_markdown),
        )


    def test_serverless_generated_directories_are_excluded(self):
        baseline_files = [
            ("serverless.yml", 30),
            ("apps/foo/serverless.ts", 35),
            (".serverless-notes/a.json", 20),
            ("docs/serverless/b.json", 25),
            ("src/handler.ts", 40),
            ("package.json", 30),
            ("package-lock.json", 25),
        ]
        with_generated = baseline_files + [
            (".serverless/cloudformation-template-update-stack.json", 200),
            (".serverless/state.json", 180),
            ("apps/foo/.serverless/cloudformation-template-create-stack.json", 150),
        ]
        base_json, base_markdown = assert_inventory_order_independent(self, baseline_files)
        gen_json, gen_markdown = assert_inventory_order_independent(self, with_generated)
        base_data = json.loads(base_json)
        gen_data = json.loads(gen_json)

        self.assertEqual(
            gen_data["ignored_directories"],
            [".serverless", "apps/foo/.serverless"],
        )
        self.assertEqual(
            gen_data["summary"],
            {**base_data["summary"], "ignored_directories": 2},
        )
        for key in (
            "language_distribution",
            "manifests",
            "lockfiles",
            "entry_candidates",
            "documentation",
            "tests",
            "data_and_migrations",
            "deployment_and_ci",
        ):
            self.assertEqual(gen_data[key], base_data[key], key)
        self.assertEqual(
            evidence_paths(gen_data, "deployment_and_ci"),
            {"apps/foo/serverless.ts", "serverless.yml"},
        )
        self.assertEqual(
            [item["path"] for item in gen_data["manifests"]], ["package.json"]
        )
        self.assertEqual(
            [item["path"] for item in gen_data["lockfiles"]], ["package-lock.json"]
        )

        # The Markdown report carries the same evidence and only reports the
        # generated directories, never their files, as ignored.
        for path in ("serverless.yml", "apps/foo/serverless.ts", "docs/serverless/b.json", ".serverless-notes"):
            self.assertIn(path, gen_markdown)
        for path in (".serverless/cloudformation-template-update-stack.json", ".serverless/state.json"):
            self.assertNotIn(path, gen_markdown)
        self.assertIn("- `.serverless`", gen_markdown)
        self.assertIn("- `apps/foo/.serverless`", gen_markdown)
        self.assertNotIn("- `.serverless-notes`", gen_markdown)
        self.assertNotIn("- `docs/serverless`", gen_markdown)
        self.assertEqual(
            _markdown_evidence_sections(base_markdown),
            _markdown_evidence_sections(gen_markdown),
        )

    def test_expo_generated_directories_are_excluded(self):
        baseline_files = [
            ("package.json", 40),
            ("expo/app.ts", 50),
            ("docs/.expo-notes/a.md", 30),
            ("src/a.d.ts", 35),
            ("apps/mobile/App.tsx", 45),
            ("services/.expo", 15),
        ]
        with_generated = baseline_files + [
            (".expo/types/router.d.ts", 200),
            (".expo/settings.json", 120),
            ("apps/mobile/.expo/types/router.d.ts", 180),
        ]
        base_json, base_markdown = assert_inventory_order_independent(self, baseline_files)
        gen_json, gen_markdown = assert_inventory_order_independent(self, with_generated)
        base_data = json.loads(base_json)
        gen_data = json.loads(gen_json)

        self.assertEqual(
            gen_data["ignored_directories"],
            [".expo", "apps/mobile/.expo"],
        )
        self.assertEqual(
            gen_data["summary"],
            {**base_data["summary"], "ignored_directories": 2},
        )
        for key in (
            "language_distribution",
            "manifests",
            "lockfiles",
            "entry_candidates",
            "documentation",
            "tests",
            "data_and_migrations",
            "deployment_and_ci",
        ):
            self.assertEqual(gen_data[key], base_data[key], key)

        for path in ("package.json", "expo", "docs", "src", "apps"):
            self.assertIn(path, gen_markdown)
        for path in (".expo/types/router.d.ts", ".expo/settings.json", "apps/mobile/.expo/types/router.d.ts"):
            self.assertNotIn(path, gen_markdown)
        self.assertIn("- `.expo`", gen_markdown)
        self.assertIn("- `apps/mobile/.expo`", gen_markdown)
        self.assertNotIn("- `docs/.expo-notes`", gen_markdown)
        self.assertEqual(
            _markdown_evidence_sections(base_markdown),
            _markdown_evidence_sections(gen_markdown),
        )

    def test_quarto_generated_directories_are_excluded(self):
        project = [
            ("_quarto.yml", 10),
            ("README.qmd", 20),
            ("site/CONTRIBUTING.qmd", 30),
            ("docs/.quarto", 40),
            (".quarto-notes/README.qmd", 50),
        ]
        cache = [
            (".quarto/README.qmd", 100),
            (".quarto/metadata.json", 200),
            ("site/.quarto/CONTRIBUTING.qmd", 300),
        ]
        base_json, base_markdown = assert_inventory_order_independent(self, project)
        generated_json, markdown = assert_inventory_order_independent(self, project + cache)
        baseline = json.loads(base_json)
        inventory = json.loads(generated_json)
        self.assertEqual(inventory["ignored_directories"], [".quarto", "site/.quarto"])
        self.assertEqual(inventory["summary"], {**baseline["summary"], "ignored_directories": 2})
        self.assertEqual(inventory["summary"]["files_scanned"], len(project))
        self.assertEqual(inventory["documentation"], baseline["documentation"])
        self.assertEqual(inventory["language_distribution"], baseline["language_distribution"])
        self.assertEqual(inventory["top_level_structure"], baseline["top_level_structure"])
        self.assertIn("- `.quarto`", markdown)
        self.assertIn("- `site/.quarto`", markdown)
        self.assertEqual(
            _markdown_evidence_sections(base_markdown),
            _markdown_evidence_sections(markdown),
        )
        for path, _ in cache:
            self.assertNotIn(path, generated_json)
            self.assertNotIn(path, markdown)

    def test_excludes_dart_tool_directories_without_affecting_inventory(self):
        baseline_files = [
            ("lib/main.dart", 30),
            ("docs/dart_tool/example.dart", 20),
            (".dart_tool-notes/a.json", 10),
        ]
        with_dart_tool = [
            *baseline_files,
            (".dart_tool/package_config.json", 200),
            (".dart_tool/generated.dart", 150),
            ("packages/mobile/.dart_tool/package_config.json", 180),
            ("packages/mobile/.dart_tool/generated.dart", 120),
        ]

        baseline_json, _ = assert_inventory_order_independent(self, baseline_files)
        with_ignored_json, _ = assert_inventory_order_independent(self, with_dart_tool)

        base_data = json.loads(baseline_json)
        data = json.loads(with_ignored_json)

        self.assertEqual(data["language_distribution"], base_data["language_distribution"])
        self.assertEqual(data["entry_candidates"], base_data["entry_candidates"])
        self.assertEqual(data["summary"]["files_scanned"], base_data["summary"]["files_scanned"])
        self.assertEqual(data["summary"]["ignored_directories"], 2)

        ignored = set(data["ignored_directories"])
        self.assertIn(".dart_tool", ignored)
        self.assertIn("packages/mobile/.dart_tool", ignored)
        self.assertNotIn("docs/dart_tool", ignored)
        self.assertNotIn(".dart_tool-notes", ignored)


def _markdown_evidence_sections(markdown):
    """Return the Markdown report without per-scan counts or ignored paths."""
    lines = []
    skip = False
    for line in markdown.splitlines():
        if line.startswith("## Ignored directories"):
            skip = True
            continue
        if skip:
            if line.startswith("## "):
                skip = False
            else:
                continue
        if line.startswith(
            ("- Root:", "- Files scanned:", "- Directories scanned:", "- Ignored directories encountered:")
        ):
            continue
        lines.append(line)
    return "\n".join(lines)


if __name__ == "__main__":
    unittest.main()
