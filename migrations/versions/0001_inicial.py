"""Esquema inicial: trabajo, prompt, respuesta, usuarios y rate_limiter

Revision ID: 0001
Revises:
"""
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trabajo",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("nombre", sa.String(100), nullable=False),
        sa.Column("fecha_creacion", sa.DateTime, nullable=False),
        sa.Column("estado", sa.String(30), nullable=False),
        sa.CheckConstraint(
            "estado IN ('PENDIENTE','PROCESANDO','FINALIZADO','FINALIZADO_CON_ERRORES')",
            name="ck_trabajo_estado",
        ),
    )
    op.create_table(
        "prompt",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("texto", sa.String(2000), nullable=False),
        sa.Column("estado", sa.String(30), nullable=False),
        sa.Column("trabajo_id", sa.BigInteger, sa.ForeignKey("trabajo.id"), nullable=False),
        sa.Column("mensaje_error", sa.String(1000), nullable=True),
        sa.Column("procesando_desde", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "estado IN ('PENDIENTE','PROCESANDO','COMPLETADO','ERROR')",
            name="ck_prompt_estado",
        ),
    )
    op.create_index("ix_prompt_trabajo_estado_id", "prompt", ["trabajo_id", "estado", "id"])
    op.create_table(
        "respuesta",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("texto", sa.Text, nullable=False),
        sa.Column("fecha_creacion", sa.DateTime, nullable=False),
        sa.Column(
            "prompt_id", sa.BigInteger, sa.ForeignKey("prompt.id"), nullable=False, unique=True
        ),
    )
    op.create_table(
        "usuarios",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("username", sa.String(100), nullable=False, unique=True),
        sa.Column("password", sa.String(100), nullable=False),
        sa.Column("rol", sa.String(20), nullable=False),
        sa.CheckConstraint("rol IN ('ROLE_USER','ROLE_ADMIN')", name="ck_usuarios_rol"),
    )
    # Estado del limitador de velocidad compartido: una única fila.
    op.create_table(
        "rate_limiter",
        sa.Column("id", sa.SmallInteger, primary_key=True),
        sa.Column("proximo_envio", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_rate_limiter_unica"),
    )
    op.execute("INSERT INTO rate_limiter (id, proximo_envio) VALUES (1, now())")


def downgrade() -> None:
    op.drop_table("rate_limiter")
    op.drop_table("usuarios")
    op.drop_table("respuesta")
    op.drop_index("ix_prompt_trabajo_estado_id", table_name="prompt")
    op.drop_table("prompt")
    op.drop_table("trabajo")
