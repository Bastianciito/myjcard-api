import ast
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"
LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical", "log", "bind"}
SPAN_METHODS = {"add_event", "set_attribute", "set_attributes", "set_status", "update_name"}
STATUS = "Status"
DRIVER_ATTRIBUTES = {"orig", "params", "args"}
ERROR_NAMES = {"error", "err", "exc", "exception", "failure", "e"}


def caught_names(tree: ast.AST) -> set[str]:
    return ERROR_NAMES | {
        node.name for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler) and node.name
    }


def is_class_name(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "type"


def writes_an_error(node: ast.AST, errors: set[str]) -> bool:
    if is_class_name(node):
        return False
    if isinstance(node, ast.Attribute) and node.attr in DRIVER_ATTRIBUTES:
        return True
    if isinstance(node, ast.Name) and node.id in errors:
        return True
    return any(writes_an_error(child, errors) for child in ast.iter_child_nodes(node))


def reads_the_driver(node: ast.AST) -> bool:
    return any(
        isinstance(part, ast.Attribute) and part.attr in DRIVER_ATTRIBUTES
        for part in ast.walk(node)
    )


def is_output_call(node: ast.Call) -> bool:
    if isinstance(node.func, ast.Attribute):
        return node.func.attr in LOG_METHODS | SPAN_METHODS
    return isinstance(node.func, ast.Name) and node.func.id == STATUS


def error_text_calls(source: str) -> list[int]:
    tree = ast.parse(source)
    errors = caught_names(tree)
    raised = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Raise) and node.exc and reads_the_driver(node.exc)
    ]
    return raised + [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and is_output_call(node)
        for argument in (*node.args, *(keyword.value for keyword in node.keywords))
        if not isinstance(argument, ast.Name) and writes_an_error(argument, errors)
    ]


def test_ac_wp008_the_app_never_writes_or_raises_the_text_of_a_driver_error() -> None:
    found = {
        str(path.relative_to(APP)): lines
        for path in APP.rglob("*.py")
        if (lines := error_text_calls(path.read_text()))
    }

    assert found == {}


@pytest.mark.parametrize(
    "call",
    [
        "logger.info('x', reason=str(error))",
        "logger.info('x', reason=repr(problem))",
        "logger.exception(f'failed {error}')",
        "logger.info('x', reason=f'{problem!r}')",
        "logger.info('x', reason=last.orig)",
        "logger.info('x', reason=str(last.orig))",
        "logger.info('x', values=last.params)",
        "logger.info('x', values=last.args)",
        "logger.info('failed %s' % error)",
        "logger.info('x', reason='{}'.format(error))",
        "logger.info('x', reason={'why': [str(error)]})",
        "logger.bind(reason=str(error))",
        "span.add_event('x', {'why': str(error)})",
        "span.set_attribute('why', str(error.orig))",
        "span.set_attributes({'why': repr(error)})",
        "span.set_status(code, str(error))",
        "span.set_status(Status(code, f'{error}'))",
        "span.update_name(str(error))",
        "raise RuntimeError(f'gave up: {last.orig}')",
        "raise RuntimeError(last.params) from None",
        "raise RuntimeError(*last.args)",
        "raise last.orig",
    ],
)
def test_ac_wp008_the_check_sees_a_planted_error_text(call: str) -> None:
    source = f"try:\n    work()\nexcept OSError as problem:\n    {call}\n"

    assert 4 in error_text_calls(source)


def test_ac_wp008_the_check_allows_an_error_and_the_name_of_its_class() -> None:
    source = (
        "logger.info('x', error=error)\n"
        "logger.info('x', error=type(error).__name__)\n"
        "logger.exception('x')\n"
    )

    assert error_text_calls(source) == []
