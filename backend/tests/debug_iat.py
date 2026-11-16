"""Standalone debug script for iat vs revoked_at comparison."""
import time
from app import create_app, db
from app.services.auth.models import User
from app.utils.cache import revoke_all_user_tokens, user_tokens_revoked_at, is_token_revoked
from flask_jwt_extended import create_access_token, decode_token

app = create_app()
app.config.update(
    TESTING=True,
    SQLALCHEMY_DATABASE_URI='sqlite+pysqlite:///:memory:',
    RATELIMIT_ENABLED=False,
)
with app.app_context():
    db.create_all()

    user = User()
    user.name = 'Test User'
    user.email = 'test@example.com'
    user.set_password('CorrectHorse1')
    user.role = 'customer'
    user.is_active = True
    db.session.add(user)
    db.session.commit()
    uid = str(user.id)

    # Create token (simulates login)
    token = create_access_token(identity=str(user.id),
                                additional_claims={'role': user.role})
    decoded = decode_token(token, allow_expired=True)
    iat = decoded.get('iat')
    print(f'Login token iat = {iat!r} (type={type(iat).__name__})')

    # Simulate password change -> revoke sessions
    t_before_revoke = time.time()
    revoke_all_user_tokens(user.id)
    revoked_at = user_tokens_revoked_at(uid)
    print(f't_before_revoke={t_before_revoke}')
    print(f'revoked_at={revoked_at!r} (type={type(revoked_at).__name__ if revoked_at else None})')

    # Create a NEW token immediately (no sleep) - simulates immediate re-login
    new_token = create_access_token(identity=str(user.id),
                                    additional_claims={'role': user.role})
    decoded_new = decode_token(new_token, allow_expired=True)
    new_iat = decoded_new.get('iat')
    jti = decoded_new.get('jti')
    print(f'New token iat = {new_iat!r} (type={type(new_iat).__name__})')
    print(f'float(new_iat)    = {float(new_iat)}')
    print(f'float(revoked_at) = {float(revoked_at)}')
    print(f'new_iat <= revoked_at = {float(new_iat) <= float(revoked_at)}')
    print(f'is_token_revoked = {is_token_revoked(jti, user_id=uid, issued_at=new_iat)}')
