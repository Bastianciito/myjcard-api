<%!
def without_comments(body):
    kept = [line for line in (body or "").splitlines() if not line.lstrip().startswith("#")]
    return "\n".join(kept).strip() or "pass"
%>\
<%
    upgrade_body = without_comments(upgrades)
    downgrade_body = without_comments(downgrades)
    body = upgrade_body + downgrade_body
%>\
from collections.abc import Sequence

% if "sa." in body:
import sqlalchemy as sa
% endif
% if "op." in body:
from alembic import op
% endif
${imports if imports else ""}

revision: str = ${repr(up_revision)}
down_revision: str | Sequence[str] | None = ${repr(down_revision)}
branch_labels: str | Sequence[str] | None = ${repr(branch_labels)}
depends_on: str | Sequence[str] | None = ${repr(depends_on)}


def upgrade() -> None:
    ${upgrade_body}


def downgrade() -> None:
    ${downgrade_body}
