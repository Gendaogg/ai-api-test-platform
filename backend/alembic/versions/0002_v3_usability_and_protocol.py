"""v3 usability and protocol columns (env headers/timeout/ssl, endpoint tags, case enabled/body_type)

Revision ID: 0002_v3_usability
Revises: 0001_initial_v2
Create Date: 2026-12-15 17:00:00
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0002_v3_usability"
down_revision: str | Sequence[str] | None = "0001_initial_v2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    with op.batch_alter_table("environments") as batch_op:
        batch_op.add_column(
            sa.Column(
                "default_headers",
                sa.JSON(),
                nullable=not is_sqlite,
                server_default=sa.text("'{}'") if is_sqlite else None,
            )
        )
        batch_op.add_column(
            sa.Column(
                "timeout_seconds",
                sa.Float(),
                nullable=False,
                server_default="10.0",
            )
        )
        batch_op.add_column(
            sa.Column(
                "verify_ssl",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            )
        )
    if not is_sqlite:
        op.execute(sa.text("UPDATE environments SET default_headers = '{}' WHERE default_headers IS NULL"))

    with op.batch_alter_table("api_endpoints") as batch_op:
        batch_op.add_column(
            sa.Column(
                "tags",
                sa.JSON(),
                nullable=not is_sqlite,
                server_default=sa.text("'[]'") if is_sqlite else None,
            )
        )
    if not is_sqlite:
        op.execute(sa.text("UPDATE api_endpoints SET tags = '[]' WHERE tags IS NULL"))

    with op.batch_alter_table("test_cases") as batch_op:
        batch_op.add_column(
            sa.Column(
                "enabled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            )
        )
        batch_op.add_column(
            sa.Column(
                "body_type",
                sa.String(20),
                nullable=False,
                server_default="json",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("test_cases") as batch_op:
        batch_op.drop_column("body_type")
        batch_op.drop_column("enabled")

    with op.batch_alter_table("api_endpoints") as batch_op:
        batch_op.drop_column("tags")

    with op.batch_alter_table("environments") as batch_op:
        batch_op.drop_column("verify_ssl")
        batch_op.drop_column("timeout_seconds")
        batch_op.drop_column("default_headers")
