import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
FORBIDDEN_IN_DOMAIN = (
    "fastapi",
    "starlette",
    "sqlalchemy",
    "asyncpg",
    "alembic",
    "structlog",
    "opentelemetry",
    "httpx",
    "pydantic_settings",
    "uvicorn",
    "typer",
    "app.api",
    "app.services",
    "app.infra",
    "app.config",
    "app.main",
    "app.jobs",
)
FORBIDDEN_IN_SERVICES = ("fastapi", "starlette", "app.api", "app.main")
FORBIDDEN_IN_API = ("app.infra",)


def resolve(package: str, level: int, module: str | None) -> str:
    parts = package.split(".")
    base = parts[: len(parts) - level + 1]
    return ".".join([*base, module] if module else base)


def imported_names(source: str, package: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module if node.level == 0 else resolve(package, node.level, node.module)
            if module:
                names.add(module)
                names.update(f"{module}.{alias.name}" for alias in node.names)
    return names


def package_of(path: Path) -> str:
    relative = path.relative_to(APP.parent).with_suffix("")
    parts = relative.parts if path.name == "__init__.py" else relative.parts[:-1]
    return ".".join(part for part in parts if part != "__init__")


def imported_modules(package: Path) -> dict[str, set[str]]:
    return {
        str(path.relative_to(APP)): imported_names(path.read_text(), package_of(path))
        for path in package.rglob("*.py")
    }


def is_forbidden(name: str, forbidden: tuple[str, ...]) -> bool:
    return any(name == prefix or name.startswith(f"{prefix}.") for prefix in forbidden)


def violations(package: Path, forbidden: tuple[str, ...]) -> list[str]:
    return [
        f"{module} imports {name}"
        for module, names in imported_modules(package).items()
        for name in sorted(names)
        if is_forbidden(name, forbidden)
    ]


def test_layers_domain_imports_no_framework_or_infrastructure() -> None:
    assert (APP / "domain").is_dir()
    assert violations(APP / "domain", FORBIDDEN_IN_DOMAIN) == []


def test_layers_services_do_not_import_the_http_layer() -> None:
    assert violations(APP / "services", FORBIDDEN_IN_SERVICES) == []


def test_layers_infra_does_not_import_the_http_layer() -> None:
    assert violations(APP / "infra", ("app.api", "app.services")) == []


def test_layers_api_does_not_import_infrastructure() -> None:
    assert violations(APP / "api", FORBIDDEN_IN_API) == []


def test_layers_guard_resolves_every_import_form() -> None:
    source = (
        "import app.infra.db\n"
        "from app import config\n"
        "from .. import services\n"
        "from ..infra.db import base\n"
        "from .rules import limit\n"
        "import structlog\n"
    )

    names = imported_names(source, "app.domain")

    assert {
        "app.infra.db",
        "app.config",
        "app.services",
        "app.infra.db.base",
        "app.domain.rules.limit",
        "structlog",
    } <= names
    forbidden = {name for name in names if is_forbidden(name, FORBIDDEN_IN_DOMAIN)}
    assert "app.domain.rules" not in forbidden
    assert {"app.infra.db", "app.config", "app.services", "structlog"} <= forbidden
    assert not is_forbidden("structlogger", ("structlog",))
    assert package_of(APP / "domain" / "__init__.py") == "app.domain"
    assert package_of(APP / "api" / "v1" / "health.py") == "app.api.v1"
