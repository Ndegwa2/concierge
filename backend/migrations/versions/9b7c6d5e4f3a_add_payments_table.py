"""add payments table

Revision ID: 9b7c6d5e4f3a
Revises: c3a91f7b5d24
Create Date: 2026-11-25 06:38:00.000000

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = '9b7c6d5e4f3a'
down_revision = 'c3a91f7b5d24'
branch_labels = None
depends_on = None


def _ensure_payments_indexes():
    op.execute('CREATE INDEX IF NOT EXISTS ix_payments_appointment_id ON payments (appointment_id)')
    op.execute('CREATE INDEX IF NOT EXISTS ix_payments_invoice_id ON payments (invoice_id)')
    op.execute('CREATE INDEX IF NOT EXISTS ix_payments_invoice_status ON payments (invoice_id, status)')
    op.execute('CREATE INDEX IF NOT EXISTS ix_payments_status ON payments (status)')
    op.execute('CREATE INDEX IF NOT EXISTS ix_payments_user_id ON payments (user_id)')
    op.execute('CREATE INDEX IF NOT EXISTS ix_payments_user_status ON payments (user_id, status)')
    op.execute('CREATE UNIQUE INDEX IF NOT EXISTS ix_payments_payment_reference ON payments (payment_reference)')


def upgrade():
    if sa.inspect(op.get_bind()).has_table('payments'):
        _ensure_payments_indexes()
        return
    op.create_table(
        'payments',
        sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column('payment_reference', sa.String(length=50), nullable=False),
        sa.Column('invoice_id', sa.BigInteger(), nullable=False),
        sa.Column('appointment_id', sa.BigInteger(), nullable=False),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('amount', sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=True, server_default='KES'),
        sa.Column('method', sa.String(length=20), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False, server_default='pending'),
        sa.Column('mpesa_receipt_number', sa.String(length=50), nullable=True),
        sa.Column('mpesa_phone_number', sa.String(length=20), nullable=True),
        sa.Column('mpesa_transaction_date', sa.DateTime(timezone=True), nullable=True),
        sa.Column('card_last_four', sa.String(length=4), nullable=True),
        sa.Column('card_brand', sa.String(length=50), nullable=True),
        sa.Column('merchant_request_id', sa.String(length=100), nullable=True),
        sa.Column('checkout_request_id', sa.String(length=100), nullable=True),
        sa.Column('failure_reason', sa.Text(), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('paid_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed', 'cancelled', 'refunded')",
            name='payments_status_check'
        ),
        sa.CheckConstraint(
            "method IN ('mpesa', 'card', 'cash', 'bank_transfer')",
            name='payments_method_check'
        ),
        sa.ForeignKeyConstraint(
            ['invoice_id'], ['invoices.id'],
            name='payments_invoice_id_fkey',
            ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(
            ['appointment_id'], ['appointments.id'],
            name='payments_appointment_id_fkey',
            ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'],
            name='payments_user_id_fkey',
            ondelete='CASCADE'
        ),
        sa.PrimaryKeyConstraint('id', name='payments_pkey'),
        sa.UniqueConstraint('payment_reference', name='ix_payments_payment_reference')
    )
    op.create_index('ix_payments_appointment_id', 'payments', ['appointment_id'], unique=False)
    op.create_index('ix_payments_invoice_id', 'payments', ['invoice_id'], unique=False)
    op.create_index('ix_payments_invoice_status', 'payments', ['invoice_id', 'status'], unique=False)
    op.create_index('ix_payments_status', 'payments', ['status'], unique=False)
    op.create_index('ix_payments_user_id', 'payments', ['user_id'], unique=False)
    op.create_index('ix_payments_user_status', 'payments', ['user_id', 'status'], unique=False)


def downgrade():
    op.drop_index('ix_payments_user_status', table_name='payments')
    op.drop_index('ix_payments_user_id', table_name='payments')
    op.drop_index('ix_payments_status', table_name='payments')
    op.drop_index('ix_payments_invoice_status', table_name='payments')
    op.drop_index('ix_payments_invoice_id', table_name='payments')
    op.drop_index('ix_payments_appointment_id', table_name='payments')
    op.drop_table('payments')
