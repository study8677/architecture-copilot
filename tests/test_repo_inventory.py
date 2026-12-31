import errno
import importlib.util
import io
import json
import os
import re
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

    def test_go_workspace_manifests_in_json_and_markdown(self):
        manifests = {"go.work", "nested/go.work", "app/go.mod", "lib/go.mod"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in manifests | {"lib/go.sum", "go.work.bak", "nested/notgo.work"}:
                write_file(root, path)

            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(repo_inventory.main([str(root), "--format", "json"]), 0)
            inventory = json.loads(output.getvalue())
            self.assertEqual(
                {item["path"]: item["ecosystem"] for item in inventory["manifests"]},
                {path: "Go" for path in manifests},
            )
            self.assertEqual(evidence_paths(inventory, "lockfiles"), {"lib/go.sum"})

            markdown = repo_inventory.render_markdown(inventory)
            for path in manifests:
                self.assertIn(f"| {path} | manifest | Go |", markdown)
            self.assertIn("| lib/go.sum | lockfile | Go |", markdown)
            self.assertNotIn("| go.work.bak | manifest |", markdown)
            self.assertNotIn("| nested/notgo.work | manifest |", markdown)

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
                {"path": "src/boot.js", "evidence": "referenced by main field in package.json"},
                {"path": "src/server.js", "evidence": "common server entry filename"},
            ])
            self.assertLessEqual(relative.call_count, 2 * len(scan.files) + len(manifests))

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
                        "evidence": "referenced by main field in packages/both/package.json",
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


if __name__ == "__main__":
    unittest.main()
