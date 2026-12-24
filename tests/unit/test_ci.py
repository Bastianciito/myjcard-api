import json
import re
import tomllib
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
SHARED_WORKFLOW = re.compile(
    r"uses: Bastianciito/myjcard-ci/\.github/workflows/(\S+)@([0-9a-f]{40}) # (v\d+\.\d+\.\d+)\n"
)
PERMISSION = re.compile(r"^ {6}([a-z-]+): (read|write)$", re.MULTILINE)
IMAGE_CHECK = "scripts/image-smoke.sh"


def text(name: str) -> str:
    return (REPO_ROOT / name).read_text()


def workflow(name: str) -> str:
    return (WORKFLOWS / name).read_text()


def hooks() -> dict[str, tuple[str, list[str]]]:
    repositories = re.findall(
        r"repo: (\S+)\n    rev: (.+)\n    hooks:\n((?: {6}.+\n)+)", text(".pre-commit-config.yaml")
    )
    return {
        url.rsplit("/", 1)[-1]: (revision, re.findall(r"- id: (\S+)", body))
        for url, revision, body in repositories
    }


def releasing_types() -> set[str]:
    package = json.loads(text("release-please-config.json"))["packages"]["."]
    return {section["type"] for section in package["changelog-sections"]}


def test_ac_wp007_pull_requests_run_the_gate_and_the_image_build() -> None:
    source = workflow("ci.yml")

    assert [name for name, _, _ in SHARED_WORKFLOW.findall(source)] == [
        "api-gate.yml",
        "image-build.yml",
    ]
    assert "\non:\n  pull_request:\n\npermissions:\n  contents: read\n\n" in source
    assert PERMISSION.findall(source) == [("contents", "read"), ("security-events", "write")]
    assert re.findall(r"^  (\w+):$", source.split("\njobs:\n")[1], re.MULTILINE) == [
        "gate",
        "build",
    ]
    assert re.search(r"^      database-revision: [0-9a-f]{40}$", source, re.MULTILINE)
    assert f"      image-check: {IMAGE_CHECK}\n" in source


def test_ac_wp007_main_releases_on_push_weekly_and_by_hand() -> None:
    source = workflow("release.yml")

    assert [name for name, _, _ in SHARED_WORKFLOW.findall(source)] == ["service-release.yml"]
    assert "  push:\n    branches: [main]\n  schedule:\n    - cron: " in source
    assert "\n  workflow_dispatch:\n\npermissions:\n  contents: read\n\n" in source
    assert PERMISSION.findall(source) == [
        ("contents", "write"),
        ("id-token", "write"),
        ("issues", "write"),
        ("packages", "write"),
        ("pull-requests", "write"),
    ]
    assert f"      image-check: {IMAGE_CHECK}\n" in source


@pytest.mark.parametrize("name", ["ci.yml", "release.yml"])
def test_ac_wp007_callers_hold_no_secret_and_pass_no_revision(name: str) -> None:
    source = workflow(name)

    assert "secrets" not in source
    assert not re.search(r"^\s*revision:", source, re.MULTILINE)
    assert source.count("uses:") == len(SHARED_WORKFLOW.findall(source))


def test_ac_wp007_the_workflows_use_one_version_of_the_shared_checks() -> None:
    pins = {
        (revision, version)
        for name in ("ci.yml", "release.yml")
        for _, revision, version in SHARED_WORKFLOW.findall(workflow(name))
    }

    assert len(pins) == 1


def test_ac_wp007_the_shared_hooks_replace_the_local_checks() -> None:
    assert hooks()["myjcard-ci"][1] == ["no-comments", "no-private-files"]


def test_ac_wp007_dependabot_updates_the_shared_workflows_together() -> None:
    entry = text(".github/dependabot.yml").split("package-ecosystem: github-actions\n")[1]
    group = re.search(
        r"^ {4}groups:\n {6}myjcard-ci:\n {8}patterns: \[(.+)\]$", entry, re.MULTILINE
    )
    assert group
    pattern = group[1].strip('"')
    names = re.findall(r"uses: (\S+)@", workflow("ci.yml") + workflow("release.yml"))

    assert len(names) == 3
    assert all(fnmatchcase(name, pattern) for name in names)


def test_wp103_dependabot_proposes_hypothesis_apart_from_the_python_group() -> None:
    entry = text(".github/dependabot.yml").split("package-ecosystem: uv\n")[1]
    group = entry.split("  - package-ecosystem: ")[0].split("    groups:\n")[1]

    assert group.rstrip("\n") == (
        '      python:\n        patterns: ["*"]\n        exclude-patterns: ["hypothesis"]'
    )


def test_ac_wp007_every_hook_is_pinned_with_its_version() -> None:
    for revision, _ in hooks().values():
        assert re.fullmatch(r"[0-9a-f]{40} # frozen: v\d+\.\d+\.\d+", revision)
    assert len(hooks()) == text(".pre-commit-config.yaml").count("repo: ")


def test_ac12_ruff_era001_is_enabled() -> None:
    assert "ERA" in tomllib.loads(text("pyproject.toml"))["tool"]["ruff"]["lint"]["select"]


def test_ac_wp007_a_release_keeps_project_lockfile_and_contract_on_one_version() -> None:
    package = json.loads(text("release-please-config.json"))["packages"]["."]
    project = tomllib.loads(text("pyproject.toml"))["project"]
    locked = {item["name"]: item["version"] for item in tomllib.loads(text("uv.lock"))["package"]}

    assert package["release-type"] == "python"
    assert package["initial-version"] == "0.1.0"
    assert package["include-component-in-tag"] is False
    assert package["extra-files"] == [
        {
            "type": "toml",
            "path": "uv.lock",
            "jsonpath": f"$.package[?(@.name.value=='{project['name']}')].version",
        },
        {"type": "json", "path": "openapi.json", "jsonpath": "$.info.version"},
    ]
    assert locked[project["name"]] == project["version"]
    assert json.loads(text("openapi.json"))["info"]["version"] == project["version"]


def test_ac_wp007_commit_types_that_change_the_image_release() -> None:
    assert releasing_types() == {"feat", "fix", "perf", "deps", "revert", "refactor", "build"}


def test_ac_wp007_dependabot_updates_every_ecosystem_after_seven_days() -> None:
    entries = text(".github/dependabot.yml").split("  - package-ecosystem: ")[1:]
    prefixes = {}
    for entry in entries:
        found = re.search(r"prefix: (\w+)", entry)
        assert found
        prefixes[entry.split("\n", 1)[0]] = found[1]
        assert "    cooldown:\n      default-days: 7\n" in entry
        assert "\n    directory: /\n" in entry

    assert prefixes == {"docker": "fix", "uv": "fix", "pre-commit": "ci", "github-actions": "ci"}
    assert {prefixes["docker"], prefixes["uv"]} <= releasing_types()


def test_ac_wp007_every_base_image_comes_from_docker_hub() -> None:
    images = re.findall(r"^FROM (\S+)", text("Dockerfile"), re.MULTILINE)

    assert [image.split(":", 1)[0] for image in images] == ["astral/uv", "python", "python"]


def test_ac_wp007_image_check_reads_as_root_without_reaching_the_host() -> None:
    script = text(IMAGE_CHECK)

    assert re.findall(r"--cap-add (\w+)", script) == ["DAC_OVERRIDE", "SETFCAP"]
    assert "if planted not in capable_files():" in script
