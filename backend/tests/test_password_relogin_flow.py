"""Test the full password-change -> re-login flow.

After a password change, the old token must be revoked AND the user must be
able to log in with the new password and get a fresh token that works.

Revocation is implemented with a per-user *session epoch* (``app.utils.cache``):
every token embeds the epoch that was current when it was minted, and a
credential change bumps the epoch.  This is exact - unlike a comparison
against the token's ``iat`` claim, which only has second granularity and is
therefore ambiguous for a token minted in the same second as the change.
"""
import time
from app import db
from app.services.auth.models import User
from app.utils.cache import (
    user_tokens_revoked_at, is_token_revoked,
    get_user_token_epoch, bump_user_token_epoch,
)
from flask_jwt_extended import decode_token


class TestReLoginAfterPasswordChange:
    def test_full_flow_change_password(self, client, make_user):
        """PUT /api/auth/profile password change -> revoke -> re-login -> new token works."""
        user = make_user(password='CorrectHorse1')

        resp = client.post('/api/auth/login', json={
            'email': user.email, 'password': 'CorrectHorse1',
        })
        assert resp.status_code == 200, resp.get_json()
        old_token = resp.get_json()['data']['access_token']

        resp = client.get('/api/auth/profile',
                          headers={'Authorization': f'Bearer {old_token}'})
        assert resp.status_code == 200

        resp = client.put('/api/auth/profile', json={
            'password': 'NewPassword9', 'current_password': 'CorrectHorse1',
        }, headers={'Authorization': f'Bearer {old_token}'})
        assert resp.status_code == 200, resp.get_json()

        resp = client.get('/api/auth/profile',
                          headers={'Authorization': f'Bearer {old_token}'})
        assert resp.status_code == 401

        resp = client.post('/api/auth/login', json={
            'email': user.email, 'password': 'NewPassword9',
        })
        assert resp.status_code == 200, resp.get_json()
        new_token = resp.get_json()['data']['access_token']

        resp = client.get('/api/auth/profile',
                          headers={'Authorization': f'Bearer {new_token}'})
        assert resp.status_code == 200, \
            f"New token revoked! status={resp.status_code} body={resp.get_json()}"

    def test_full_flow_change_password_endpoint(self, client, make_user):
        """POST /api/auth/change-password -> revoke -> re-login -> new token works."""
        user = make_user(password='CorrectHorse1')

        resp = client.post('/api/auth/login', json={
            'email': user.email, 'password': 'CorrectHorse1',
        })
        assert resp.status_code == 200
        old_token = resp.get_json()['data']['access_token']

        resp = client.post('/api/auth/change-password', json={
            'current_password': 'CorrectHorse1', 'new_password': 'NewPassword9',
        }, headers={'Authorization': f'Bearer {old_token}'})
        assert resp.status_code == 200, resp.get_json()

        resp = client.post('/api/auth/login', json={
            'email': user.email, 'password': 'NewPassword9',
        })
        assert resp.status_code == 200, resp.get_json()
        new_token = resp.get_json()['data']['access_token']

        resp = client.get('/api/auth/profile',
                          headers={'Authorization': f'Bearer {new_token}'})
        assert resp.status_code == 200, \
            f"New token revoked! status={resp.status_code} body={resp.get_json()}"

    def test_full_flow_reset_own_password(self, client, make_user):
        """POST /api/auth/profile/reset-password -> revoke -> re-login -> new token works."""
        user = make_user(password='CorrectHorse1')

        resp = client.post('/api/auth/login', json={
            'email': user.email, 'password': 'CorrectHorse1',
        })
        assert resp.status_code == 200
        old_token = resp.get_json()['data']['access_token']

        resp = client.post('/api/auth/profile/reset-password', json={
            'current_password': 'CorrectHorse1', 'new_password': 'NewPassword9',
        }, headers={'Authorization': f'Bearer {old_token}'})
        assert resp.status_code == 200, resp.get_json()

        resp = client.post('/api/auth/login', json={
            'email': user.email, 'password': 'NewPassword9',
        })
        assert resp.status_code == 200, resp.get_json()
        new_token = resp.get_json()['data']['access_token']

        resp = client.get('/api/auth/profile',
                          headers={'Authorization': f'Bearer {new_token}'})
        assert resp.status_code == 200, \
            f"New token revoked! status={resp.status_code} body={resp.get_json()}"


class TestDebugIatVsRevocation:
    """Debug: inspect iat claim type and revocation marker timing."""

    def test_debug_iat_type(self, app, make_user):
        from flask_jwt_extended import create_access_token, decode_token
        user = make_user(password='CorrectHorse1')
        token = create_access_token(
            identity=str(user.id), additional_claims={'role': user.role})
        decoded = decode_token(token, allow_expired=True)
        iat = decoded.get('iat')
        print(f"\n  iat = {iat!r}  (type={type(iat).__name__})")
        assert isinstance(iat, (int, float))

    def test_debug_relogin_timing(self, client, app, make_user):
        from flask_jwt_extended import decode_token
        user = make_user(password='CorrectHorse1')

        resp = client.post('/api/auth/login', json={
            'email': user.email, 'password': 'CorrectHorse1',
        })
        old_token = resp.get_json()['data']['access_token']

        resp = client.put('/api/auth/profile', json={
            'password': 'NewPassword9', 'current_password': 'CorrectHorse1',
        }, headers={'Authorization': f'Bearer {old_token}'})
        assert resp.status_code == 200

        resp = client.post('/api/auth/login', json={
            'email': user.email, 'password': 'NewPassword9',
        })
        assert resp.status_code == 200
        new_token = resp.get_json()['data']['access_token']
        new_decoded = decode_token(new_token, allow_expired=True)

        new_iat = new_decoded.get('iat')
        revoked_at = user_tokens_revoked_at(str(user.id))
        jti = new_decoded.get('jti')

        print(f"\n  revoked_at={revoked_at!r}")
        print(f"  new_iat={new_iat!r} (type={type(new_iat).__name__})")
        if revoked_at is not None and new_iat is not None:
            print(f"  float(new_iat)={float(new_iat)}")
            print(f"  float(revoked_at)={float(revoked_at)}")
            print(f"  new_iat <= revoked_at = {float(new_iat) <= float(revoked_at)}")
            print(f"  is_token_revoked = "
                  f"{is_token_revoked(jti, user_id=str(user.id), issued_at=new_iat)}")

        resp = client.get('/api/auth/profile',
                          headers={'Authorization': f'Bearer {new_token}'})
        print(f"  new token profile status = {resp.status_code}")
        print(f"  body = {resp.get_json()}")

    def test_debug_relogin_with_sleep(self, client, app, make_user):
        user = make_user(password='CorrectHorse1')

        resp = client.post('/api/auth/login', json={
            'email': user.email, 'password': 'CorrectHorse1',
        })
        old_token = resp.get_json()['data']['access_token']

        resp = client.put('/api/auth/profile', json={
            'password': 'NewPassword9', 'current_password': 'CorrectHorse1',
        }, headers={'Authorization': f'Bearer {old_token}'})
        assert resp.status_code == 200

        time.sleep(1.5)

        resp = client.post('/api/auth/login', json={
            'email': user.email, 'password': 'NewPassword9',
        })
        assert resp.status_code == 200
        new_token = resp.get_json()['data']['access_token']

        resp = client.get('/api/auth/profile',
                          headers={'Authorization': f'Bearer {new_token}'})
        print(f"\n  (with sleep) status = {resp.status_code}")
        assert resp.status_code == 200, \
            f"New token still revoked even with sleep! body={resp.get_json()}"
