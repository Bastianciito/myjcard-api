from sqlalchemy import CheckConstraint

CONTROL = r"\u0001-\u001f\u007f-\u009f"
SPACE = r" \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000"
LONGEST_STEP_SECONDS = 365 * 24 * 60 * 60


def check_name() -> CheckConstraint:
    return CheckConstraint(
        "char_length(name::text) BETWEEN 1 AND 100 AND name::text IS NFC NORMALIZED "
        rf"AND name::text !~ '[{CONTROL}]|^[{SPACE}]|[{SPACE}]$'",
        name="name",
    )


def check_integer_option(option: str, lowest: int, highest: int) -> CheckConstraint:
    return CheckConstraint(
        f"(options @? 'strict $.{option} ? ({_whole_number(lowest, highest)})') IS TRUE",
        name=option,
    )


def check_steps_option(option: str) -> CheckConstraint:
    return CheckConstraint(
        f'(options @? \'strict $.{option} ? (@.type() == "array" && @.size() <= 10 '
        f"&& !(exists(@[*] ? (!({_whole_number(1, LONGEST_STEP_SECONDS)})))))') IS TRUE",
        name=option,
    )


def _whole_number(lowest: int, highest: int) -> str:
    return f'@.type() == "number" && @.floor() == @ && @ >= {lowest} && @ <= {highest}'
