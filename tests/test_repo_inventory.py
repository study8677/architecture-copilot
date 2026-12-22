import importlib.util
import io
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path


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


if __name__ == "__main__":
    unittest.main()
