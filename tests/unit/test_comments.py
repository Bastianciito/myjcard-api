import pytest

from tests.support.comments import python_comments


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("x = 1  # why\n", ["# why"]),
        ("def f() -> None:\n    '''Doc.'''\n", ["Doc."]),
        ("x = '# text'\n", []),
    ],
)
def test_ac12_comments_of_a_generated_revision_are_found(source: str, expected: list[str]) -> None:
    assert python_comments(source) == expected
