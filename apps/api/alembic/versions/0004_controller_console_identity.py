"""Record each controller's console identity and an optional TLS certificate pin."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing records start without an identity; the first connection records it.
    op.add_column("controllers", sa.Column("console_identity", sa.String(80), nullable=True))
    op.add_column("controllers", sa.Column("tls_fingerprint", sa.String(128), nullable=True))
    op.create_index("ix_controllers_console_identity", "controllers", ["console_identity"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_controllers_console_identity", table_name="controllers")
    with op.batch_alter_table("controllers") as batch:
        batch.drop_column("tls_fingerprint")
        batch.drop_column("console_identity")
