"""v3.1 add test_cases.path_params for per-case path parameter override

Revision ID: 0003_case_path_params
Revises: 0002_v3_usability
Create Date: 2026-12-21 17:45:00
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0003_case_path_params"
down_revision: str | Sequence[str] | None = "0002_v3_usability"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    with op.batch_alter_table("test_cases") as batch_op:
        batch_op.add_column(
            sa.Column(
                "path_params",
                sa.JSON(),
                nullable=not is_sqlite,
                server_default=sa.text("'{}'") if is_sqlite else None,
            )
        )
    if not is_sqlite:
        op.execute(sa.text("UPDATE test_cases SET path_params = '{}' WHERE path_params IS NULL"))


def downgrade() -> None:
    with op.batch_alter_table("test_cases") as batch_op:
        batch_op.drop_column("path_params")
