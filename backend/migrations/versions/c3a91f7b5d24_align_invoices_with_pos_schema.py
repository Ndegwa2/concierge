"""align invoices table with the POS / fleet model

Databases bootstrapped with ``db.create_all()`` before walk-in POS invoices
existed still carry the original invoice schema:

* ``appointment_id`` / ``user_id`` are ``NOT NULL``, so a walk-in POS sale
  (no appointment, no registered customer) fails with a ``NotNullViolation``
  and the API answers HTTP 500.
* the ``status`` CHECK constraint only allows the pre-POS states, so
  ``pending_verification`` / ``verified`` invoices are rejected.
* ``invoice_type`` has no CHECK constraint and the composite indexes the
  model declares are missing.

The statements below are idempotent, so they also repair databases that were
migrated correctly and only need the constraint/index refresh.

Revision ID: c3a91f7b5d24
Revises: 5d975e005360
Create Date: 2026-10-22 16:05:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c3a91f7b5d24'
down_revision = '5d975e005360'
branch_labels = None
depends_on = None


STATUS_VALUES = "('draft', 'pending_verification', 'sent', 'paid', 'verified', 'void')"
INVOICE_TYPE_VALUES = "('appointment', 'pos', 'fleet')"

# Names the CHECK constraint may carry: the one PostgreSQL generated for the
# unnamed model constraint, plus the one the original Alembic revision used.
STATUS_CONSTRAINT_NAMES = ('invoices_status_check', 'chk_invoice_status')
INVOICE_TYPE_CONSTRAINT_NAMES = ('invoices_invoice_type_check', 'chk_invoice_type')

INDEXES = (
    ('ix_invoices_appointment_status', 'invoices', ('appointment_id', 'status')),
    ('ix_invoices_company_status', 'invoices', ('company_id', 'status')),
    ('ix_invoices_status_created', 'invoices', ('status', 'created_at')),
    ('ix_invoices_processed_by_user_id', 'invoices', ('processed_by_user_id',)),
    ('ix_invoices_verified_by_user_id', 'invoices', ('verified_by_user_id',)),
    ('ix_appointments_user_status', 'appointments', ('user_id', 'status')),
    ('ix_appointments_user_payment', 'appointments', ('user_id', 'payment_status')),
    ('ix_appointments_status_date', 'appointments', ('status', 'appointment_date')),
    ('ix_payments_invoice_status', 'payments', ('invoice_id', 'status')),
    ('ix_payments_user_status', 'payments', ('user_id', 'status')),
)


def _drop_check_constraints(names, table_name):
    for name in names:
        op.execute(f'ALTER TABLE {table_name} DROP CONSTRAINT IF EXISTS {name}')


def upgrade():
    bind = op.get_bind()
    dialect = bind.dialect.name

    if dialect == 'postgresql':
        op.execute('ALTER TABLE invoices ALTER COLUMN appointment_id DROP NOT NULL')
        op.execute('ALTER TABLE invoices ALTER COLUMN user_id DROP NOT NULL')
        op.execute('ALTER TABLE invoices ALTER COLUMN status TYPE VARCHAR(32)')
        op.execute("ALTER TABLE invoices ALTER COLUMN status SET DEFAULT 'draft'")
        op.execute('ALTER TABLE invoices ALTER COLUMN invoice_type TYPE VARCHAR(20)')
        op.execute("ALTER TABLE invoices ALTER COLUMN invoice_type SET DEFAULT 'appointment'")

        # Narrowing payment_method must not truncate existing values.
        too_long = bind.execute(
            sa.text('SELECT count(*) FROM invoices WHERE length(payment_method) > 20')
        ).scalar()
        if not too_long:
            op.execute('ALTER TABLE invoices ALTER COLUMN payment_method TYPE VARCHAR(20)')

        _drop_check_constraints(STATUS_CONSTRAINT_NAMES, 'invoices')
        op.execute(
            'ALTER TABLE invoices ADD CONSTRAINT invoices_status_check '
            f'CHECK (status IN {STATUS_VALUES})'
        )
        _drop_check_constraints(INVOICE_TYPE_CONSTRAINT_NAMES, 'invoices')
        op.execute(
            'ALTER TABLE invoices ADD CONSTRAINT invoices_invoice_type_check '
            f'CHECK (invoice_type IN {INVOICE_TYPE_VALUES})'
        )
    else:
        # SQLite & friends: batch mode rebuilds the table for the type change.
        with op.batch_alter_table('invoices') as batch_op:
            batch_op.alter_column('appointment_id', existing_type=sa.BigInteger(), nullable=True)
            batch_op.alter_column('user_id', existing_type=sa.BigInteger(), nullable=True)
            batch_op.alter_column('status', existing_type=sa.String(20), type_=sa.String(32),
                                  existing_nullable=False)

    inspector = sa.inspect(bind)
    for name, table_name, columns in INDEXES:
        if not inspector.has_table(table_name):
            continue
        existing = {ix['name'] for ix in inspector.get_indexes(table_name)}
        if name in existing:
            continue
        op.create_index(name, table_name, list(columns), unique=False)


def downgrade():
    # Fails on purpose when POS invoices without an appointment/user exist:
    # those rows have no non-null value to fall back to.
    op.execute('ALTER TABLE invoices ALTER COLUMN appointment_id SET NOT NULL')
    op.execute('ALTER TABLE invoices ALTER COLUMN user_id SET NOT NULL')
    op.execute('ALTER TABLE invoices ALTER COLUMN status TYPE VARCHAR(20)')

    _drop_check_constraints(STATUS_CONSTRAINT_NAMES, 'invoices')
    op.execute(
        'ALTER TABLE invoices ADD CONSTRAINT invoices_status_check '
        "CHECK (status IN ('draft', 'sent', 'paid', 'void'))"
    )
    _drop_check_constraints(INVOICE_TYPE_CONSTRAINT_NAMES, 'invoices')

    for name, table_name, columns in INDEXES:
        bind = op.get_bind()
        if not sa.inspect(bind).has_table(table_name):
            continue
        existing = {ix['name'] for ix in sa.inspect(bind).get_indexes(table_name)}
        if name in existing:
            op.drop_index(name, table_name=table_name)
