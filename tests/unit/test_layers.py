import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
FORBIDDEN_IN_DOMAIN = ("fastapi", "starlette", "sqlalchemy", "asyncpg", "alembic", "app.infra")
FORBIDDEN_IN_SERVICES = ("fastapi", "starlette", "app.api")


def imported_modules(package: Path) -> dict[str, set[str]]:
    modules: dict[str, set[str]] = {}
    for path in package.rglob("*.py"):
        names: set[str] = set()
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
        modules[str(path.relative_to(APP))] = names
    return modules


def violations(package: Path, forbidden: tuple[str, ...]) -> list[str]:
    return [
        f"{module} imports {name}"
        for module, names in imported_modules(package).items()
        for name in names
        if name.startswith(forbidden)
    ]


def test_layers_domain_imports_no_framework_or_infrastructure() -> None:
    assert (APP / "domain").is_dir()
    assert violations(APP / "domain", FORBIDDEN_IN_DOMAIN) == []


def test_layers_services_do_not_import_the_http_layer() -> None:
    assert violations(APP / "services", FORBIDDEN_IN_SERVICES) == []


def test_layers_infra_does_not_import_the_http_layer() -> None:
    assert violations(APP / "infra", ("app.api", "app.services")) == []
