from flask import Blueprint, request, jsonify, g, current_app
from flask_jwt_extended import create_access_token, create_refresh_token, jwt_required, get_jwt_identity, get_jwt
from app import db, limiter
from app.services.auth.models import User
from app.services.employees.models import Employee
from app.services.admin.models import AuditLog
from app.utils.decorators import admin_required, role_required, get_current_user, get_current_user_id, is_admin
from app.utils.cache import (
    cache_get, cache_set, cache_delete_pattern, REDIS_SHORT_TTL,
    add_jti_to_blocklist, revoke_all_user_tokens,
    get_user_token_epoch, bump_user_token_epoch,
)
from app.utils.validation import validate_email, validate_password, validate_phone, validate_name
from datetime import datetime, timedelta, timezone
import logging
from functools import wraps

logger = logging.getLogger(__name__)

auth_bp = Blueprint('auth', __name__)

# Roles that `POST /auth/admin/create` is allowed to mint. Anything else a
# caller sends is rejected rather than persisted (previously `role` was written
# straight from the request body, which let an ordinary admin mint a
# super_admin - and any other arbitrary role string).
ADMIN_CREATABLE_ROLES = ('admin', 'super_admin')

# Fields a user may change about themselves through `PUT /auth/profile`.
# Credentials are handled separately and require the current password.
PROFILE_WRITABLE_FIELDS = ('name', 'phone', 'address')
PROFILE_CREDENTIAL_FIELDS = ('email', 'password')


def _current_epoch(user_id) -> int:
    """Return the session epoch that must be embedded in a new token."""
    try:
        return get_user_token_epoch(user_id)
    except Exception as exc:  # noqa: BLE001 - never block a login
        logger.warning('Could not read session epoch for user %s: %s', user_id, exc)
        return 0


def issue_tokens(user_id, role='customer'):
    """Mint an access/refresh token pair carrying the user's session epoch.

    Every token issued by this application embeds the user's current session
    epoch.  A credential change bumps that epoch, which invalidates all
    previously issued tokens - including refresh tokens the server never saw -
    without relying on wall-clock comparisons between the token's ``iat`` and
    the moment of the change (the ``iat`` claim has only second granularity,
    so a token minted in the same second as the change would be ambiguous).
    """
    epoch = _current_epoch(user_id)
    claims = {'role': role, 'epoch': epoch}
    access_token = create_access_token(identity=str(user_id), additional_claims=claims)
    refresh_token = create_refresh_token(identity=str(user_id), additional_claims=claims)
    return access_token, refresh_token


def _blocklist_refresh_token(refresh_token):
    """Add a refresh token's jti to the blocklist (best effort).

    Called from /auth/logout so that logging out also destroys the refresh
    token of *that* session - previously it stayed valid for its full 7 days.
    """
    if not refresh_token:
        return False
    try:
        from flask_jwt_extended import decode_token
        decoded = decode_token(refresh_token, allow_expired=True)
        jti = decoded.get('jti')
        if not jti:
            return False
        exp = decoded.get('exp')
        now_ts = datetime.now(timezone.utc).timestamp()
        ttl_seconds = max(int(exp - now_ts), 60) if exp else 604800
        return add_jti_to_blocklist(jti, ttl_seconds)
    except Exception as exc:
        logger.warning('Could not blocklist refresh token on logout: %s', exc)
        return False


def _revoke_sessions(user_id, reason, current_token_user_id=None):
    """Invalidate every token already issued to ``user_id``.

    A per-token blocklist can only kill tokens the server has seen; after a
    password/email change we must also kill refresh tokens stolen earlier,
    which is what the session epoch does (see
    ``app.utils.cache.revoke_all_user_tokens``).

    The caller's own access token is additionally blocklisted so that the
    session that performed the change dies immediately.  That is only correct
    when the caller *is* the user whose sessions are being revoked: an admin
    resetting somebody else's password must keep their own session, so the
    caller is only blocklisted when ``current_token_user_id`` matches
    ``user_id``.
    """
    revoked = revoke_all_user_tokens(user_id)

    # Blocklist the caller's own access token (when the caller is the user
    # being revoked) so that the session dies instantly and deterministically.
    if current_token_user_id is not None and str(current_token_user_id) == str(user_id):
        try:
            jwt_data = get_jwt()
            jti = jwt_data.get('jti')
            if jti:
                expires = current_app.config.get('JWT_ACCESS_TOKEN_EXPIRES')
                ttl = int(expires.total_seconds()) if expires else 1800
                add_jti_to_blocklist(jti, ttl)
        except Exception as exc:  # noqa: BLE001 - best-effort, never block the change
            logger.warning('Could not blocklist current access token jti: %s', exc)

    logger.info('Revoked existing sessions for user %s (%s)', user_id, reason)
    return revoked


def log_audit(action, entity_type, entity_id, old_values=None, new_values=None, status='success', error_message=None, user_id=None, admin_id=None):
    try:
        audit = AuditLog()
        audit.user_id = user_id
        audit.admin_id = admin_id
        audit.action = action
        audit.entity_type = entity_type
        audit.entity_id = entity_id
        audit.old_values = old_values
        audit.new_values = new_values
        audit.ip_address = request.remote_addr
        audit.user_agent = request.headers.get('User-Agent', '')[:255]
        audit.status = status
        audit.error_message = error_message
        db.session.add(audit)
        db.session.commit()
    except Exception as e:
        logger.error(f"Audit log error: {str(e)}")


@auth_bp.route('/register', methods=['POST'])
@limiter.limit("5 per minute")
def register():
    request_id = g.get('request_id', 'unknown')
    try:
        # Support both JSON and multipart/form-data (for onboarding doc uploads)
        if request.content_type and 'multipart/form-data' in request.content_type:
            data: dict = {
                'name': request.form.get('name', ''),
                'email': request.form.get('email', ''),
                'password': request.form.get('password', ''),
                'role': request.form.get('role', 'customer'),
            }
            phone = (request.form.get('phone') or '').strip()
            if phone:
                data['phone'] = phone
            address = (request.form.get('address') or '').strip()
            if address:
                data['address'] = address
            location = (request.form.get('location') or '').strip()
            if location:
                data['location'] = location
            specialties_raw = request.form.get('specialties', '')
            if specialties_raw:
                data['specialties'] = [s.strip() for s in specialties_raw.split(',') if s.strip()]
        else:
            data = request.get_json()
            if not isinstance(data, dict):
                data = {}

        required_fields = ['name', 'email', 'password', 'role']
        missing_fields = [f for f in required_fields if f not in data or not data[f]]
        if missing_fields:
            return jsonify({
                'success': False,
                'message': f'Missing required fields: {", ".join(missing_fields)}'
            }), 400
        
        allowed_roles = ['customer', 'employee']
        role = data['role'].lower().strip()
        if role not in allowed_roles:
            return jsonify({
                'success': False,
                'message': 'Invalid role. Only customer and employee roles can be registered.'
            }), 400
        
        email_valid, email_msg = validate_email(data['email'])
        if not email_valid:
            return jsonify({
                'success': False,
                'message': email_msg
            }), 400
        
        pwd_valid, pwd_msg = validate_password(data['password'])
        if not pwd_valid:
            return jsonify({
                'success': False,
                'message': pwd_msg
            }), 400
        
        if 'phone' in data and data['phone']:
            phone_valid, phone_msg = validate_phone(data['phone'])
            if not phone_valid:
                return jsonify({
                    'success': False,
                    'message': phone_msg
                }), 400
        
        if User.query.filter_by(email=data['email'].lower()).first():
            return jsonify({
                'success': False,
                'message': 'Email already registered'
            }), 409
        
        user = User()
        user.name = data['name'].strip()
        user.email = data['email'].lower().strip()
        user.set_password(data['password'])
        user.role = role
        
        if 'phone' in data:
            user.phone = data['phone'].strip()
        
        if 'address' in data:
            user.address = data['address'].strip()
        
        if role == 'employee':
            user.is_active = False
        else:
            user.is_active = True
        
        db.session.add(user)
        db.session.flush()
        
        if role == 'employee':
            employee = Employee()
            employee.user_id = user.id
            employee.status = 'pending'
            employee.location = data.get('location', '')
            employee.specialties = data.get('specialties', [])
            db.session.add(employee)
        
        db.session.commit()
        
        log_audit('REGISTER', 'User', user.id, new_values={'email': user.email, 'name': user.name, 'role': user.role}, user_id=user.id)

        if role == 'customer':
            document_ids = []
            # Process any onboarding documents uploaded alongside the
            # registration request (multipart/form-data).
            if request.content_type and 'multipart/form-data' in request.content_type:
                from app.services.documents.service import save_onboarding_document
                uploaded_files = request.files.getlist('onboarding_documents')
                for f in uploaded_files:
                    if f and f.filename:
                        doc_title = f"Onboarding Document: {f.filename}"
                        try:
                            doc, _full_path = save_onboarding_document(
                                f, user.id, doc_title, 'onboarding'
                            )
                            document_ids.append(doc.id)
                        except ValueError as exc:
                            logger.warning(
                                'Skipping invalid onboarding document '
                                'for user %s: %s', user.id, exc
                            )
                db.session.commit()

            try:
                from app.tasks.email_tasks import send_customer_onboarding_email
                send_customer_onboarding_email.delay(
                    user.id, document_ids=document_ids if document_ids else None
                )
                logger.info('Onboarding email queued for customer %s', user.id)
            except Exception as exc:
                logger.warning('Failed to queue onboarding email for customer %s: %s', user.id, exc)

        if role == 'customer':
            access_token, refresh_token = issue_tokens(user.id, role)
            
            return jsonify({
                'success': True,
                'message': 'Registration successful',
                'data': {
                    'user': user.to_dict(mask_sensitive=False),
                    'access_token': access_token,
                    'refresh_token': refresh_token
                }
            }), 201
        else:
            return jsonify({
                'success': True,
                'message': 'Registration submitted successfully. Your account is pending admin approval. You will be notified once approved.',
                'data': {
                    'user': user.to_dict(mask_sensitive=False),
                    'requires_approval': True
                }
            }), 201
        
    except ValueError as e:
        db.session.rollback()
        logger.warning(f"[{request_id}] Registration validation error: {str(e)}")
        return jsonify({
            'success': False,
            'message': 'Invalid registration data'
        }), 400
    except Exception as e:
        db.session.rollback()
        log_audit('REGISTER', 'User', None, status='failed', error_message='Internal error')
        logger.error(f"[{request_id}] Registration error: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Registration failed'
        }), 500


@auth_bp.route('/login', methods=['POST'])
@limiter.limit("10 per minute")
def login():
    request_id = g.get('request_id', 'unknown')
    try:
        data = request.get_json()

        if not all(key in data for key in ['email', 'password']):
            return jsonify({
                'success': False,
                'message': 'Email and password are required'
            }), 400

        email = data['email'].lower().strip()
        user = User.query.filter_by(email=email).first()

        if not user or not user.check_password(data['password']):
            log_audit('LOGIN', 'User', None, status='failed', error_message='Invalid credentials')
            return jsonify({
                'success': False,
                'message': 'Invalid email or password'
            }), 401

        if user.role != 'customer':
            log_audit('LOGIN', 'User', user.id, status='failed', error_message='Wrong portal for role')
            return jsonify({
                'success': False,
                'message': 'This account cannot sign in from the customer portal. Please use the correct sign-in tab.'
            }), 403

        if not user.is_active:
            return jsonify({
                'success': False,
                'message': 'Account is deactivated. Please contact support.'
            }), 403

        access_token, refresh_token = issue_tokens(user.id, user.role)

        log_audit('LOGIN', 'User', user.id, new_values={'login_method': 'email'}, user_id=user.id)

        return jsonify({
            'success': True,
            'message': 'Login successful',
            'data': {
                'access_token': access_token,
                'refresh_token': refresh_token,
                'user': user.to_dict(include_employee=True, mask_sensitive=False)
            }
        }), 200

    except Exception as e:
        log_audit('LOGIN', 'User', None, status='failed', error_message='Internal error')
        logger.error(f"[{request_id}] Login error: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Login failed'
        }), 500


@auth_bp.route('/employee/login', methods=['POST'])
@limiter.limit("10 per minute")
def employee_login():
    request_id = g.get('request_id', 'unknown')
    try:
        data = request.get_json()

        if not all(key in data for key in ['email', 'password']):
            return jsonify({
                'success': False,
                'message': 'Email and password are required'
            }), 400

        email = data['email'].lower().strip()
        user = User.query.filter_by(email=email).first()

        if not user or user.role not in ['employee', 'concierge']:
            log_audit('LOGIN', 'Employee', None, status='failed', error_message='Invalid employee credentials')
            return jsonify({
                'success': False,
                'message': 'Invalid employee credentials'
            }), 401

        if not user.check_password(data['password']):
            log_audit('LOGIN', 'Employee', None, status='failed', error_message='Invalid password')
            return jsonify({
                'success': False,
                'message': 'Invalid employee credentials'
            }), 401

        if not user.is_active:
            return jsonify({
                'success': False,
                'message': 'Account is deactivated. Please contact admin.'
            }), 403

        if user.employee_profile and user.employee_profile.status in ('suspended', 'terminated', 'rejected'):
            return jsonify({
                'success': False,
                'message': f'Employee account is {user.employee_profile.status}. Please contact admin.'
            }), 403

        access_token, refresh_token = issue_tokens(user.id, user.role)

        log_audit('LOGIN', 'Employee', user.id, new_values={'login_method': 'employee_portal'}, user_id=user.id)

        return jsonify({
            'success': True,
            'message': 'Employee login successful',
            'data': {
                'access_token': access_token,
                'refresh_token': refresh_token,
                'user': user.to_dict(include_employee=True, mask_sensitive=False)
            }
        }), 200

    except Exception as e:
        log_audit('LOGIN', 'Employee', None, status='failed', error_message='Internal error')
        logger.error(f"[{request_id}] Employee login error: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Login failed'
        }), 500


@auth_bp.route('/admin/login', methods=['POST'])
@limiter.limit("10 per minute")
def admin_login():
    request_id = g.get('request_id', 'unknown')
    try:
        data = request.get_json()

        if not all(key in data for key in ['email', 'password']):
            return jsonify({
                'success': False,
                'message': 'Email and password are required'
            }), 400

        email = data['email'].lower().strip()
        user = User.query.filter_by(email=email, role='admin').first()

        if not user or not user.check_password(data['password']):
            log_audit('LOGIN', 'User', None, status='failed', error_message='Invalid admin credentials', user_id=None, admin_id=None)
            return jsonify({
                'success': False,
                'message': 'Invalid admin credentials'
            }), 401

        access_token, refresh_token = issue_tokens(user.id, user.role)

        log_audit('LOGIN', 'User', user.id, new_values={'login_method': 'admin_portal'}, user_id=user.id, admin_id=user.id)

        return jsonify({
            'success': True,
            'message': 'Admin login successful',
            'data': {
                'access_token': access_token,
                'refresh_token': refresh_token,
                'user': user.to_dict(mask_sensitive=False)
            }
        }), 200

    except Exception as e:
        log_audit('LOGIN', 'User', None, status='failed', error_message='Internal error', user_id=None, admin_id=None)
        logger.error(f"[{request_id}] Admin login error: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Login failed'
        }), 500


@auth_bp.route('/refresh', methods=['POST'])
@jwt_required(refresh=True)
@limiter.limit("10 per minute")
def refresh():
    try:
        # Refresh tokens are validated by @jwt_required(refresh=True) above, so
        # tell the helper to expect a refresh token instead of an access token.
        current_user = get_current_user(allow_refresh_token=True)
        
        if not current_user:
            return jsonify({
                'success': False,
                'message': 'Invalid token',
                'error': 'INVALID_TOKEN'
            }), 401
        
        jti = get_jwt()['jti']
        exp = get_jwt().get('exp')
        now_ts = datetime.now(timezone.utc).timestamp()
        ttl_seconds = max(int(exp - now_ts), 60) if exp else 604800
        
        add_jti_to_blocklist(jti, ttl_seconds)
        
        access_token, new_refresh_token = issue_tokens(
            current_user['id'], current_user.get('role', 'customer')
        )
        
        return jsonify({
            'success': True,
            'message': 'Token refreshed successfully',
            'data': {
                'access_token': access_token,
                'refresh_token': new_refresh_token
            }
        }), 200
        
    except Exception as e:
        db.session.rollback()
        logger.error(f"Token refresh error: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Token refresh failed'
        }), 500


@auth_bp.route('/logout', methods=['POST'])
@jwt_required()
@limiter.limit("30 per minute")
def logout():
    try:
        jti = get_jwt()['jti']
        current_user = get_current_user()
        
        if not current_user:
            return jsonify({
                'success': False,
                'message': 'Invalid token',
                'error': 'INVALID_TOKEN'
            }), 401
        
        exp = get_jwt().get('exp')
        now_ts = datetime.now(timezone.utc).timestamp()
        ttl_seconds = max(int(exp - now_ts), 60) if exp else 86400
        
        add_jti_to_blocklist(jti, ttl_seconds)
        
        # Also kill this session's refresh token: blocking only the access token
        # left a 7-day refresh token alive after "logout".
        data = request.get_json(silent=True) or {}
        refresh_blocked = _blocklist_refresh_token(data.get('refresh_token'))

        user_id = current_user['id'] if current_user.get('role') != 'admin' else None
        admin_id = current_user['id'] if current_user.get('role') == 'admin' else None
        log_audit('LOGOUT', 'User', current_user['id'],
                  new_values={'refresh_token_revoked': bool(refresh_blocked)},
                  user_id=user_id, admin_id=admin_id)
        
        return jsonify({
            'success': True,
            'message': 'Successfully logged out'
        }), 200
        
    except Exception as e:
        db.session.rollback()
        logger.error(f"Logout error: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Logout failed'
        }), 500


@auth_bp.route('/change-password', methods=['POST'])
@jwt_required()
@limiter.limit("5 per minute")
def change_password():
    try:
        current_user = get_current_user()
        
        if not current_user:
            return jsonify({
                'success': False,
                'message': 'Invalid token',
                'error': 'INVALID_TOKEN'
            }), 401
        
        data = request.get_json()
        
        if not all(key in data for key in ['current_password', 'new_password']):
            return jsonify({
                'success': False,
                'message': 'Current password and new password are required'
            }), 400
        
        pwd_valid, pwd_msg = validate_password(data['new_password'])
        if not pwd_valid:
            return jsonify({
                'success': False,
                'message': pwd_msg
            }), 400
        
        user = User.query.get(current_user['id'])

        if not user:
            return jsonify({
                'success': False,
                'message': 'User not found'
            }), 404

        if not user.check_password(data['current_password']):
            return jsonify({
                'success': False,
                'message': 'Current password is incorrect'
            }), 401

        user.set_password(data['new_password'])
        db.session.commit()

        # Changing a password must invalidate sessions that were established
        # with the old one - including refresh tokens already in an attacker's
        # hands. The caller is expected to re-authenticate.
        _revoke_sessions(user.id, 'password change', current_token_user_id=user.id)

        log_audit('CHANGE_PASSWORD', 'User', user.id, new_values={'sessions_revoked': True},
                  user_id=user.id, admin_id=user.id if user.is_admin else None)

        return jsonify({
            'success': True,
            'message': 'Password changed successfully. Please sign in again on your other devices.',
            'data': {'reauthenticate': True}
        }), 200
        
    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to change password',
            'error': 'An internal server error occurred.'
        }), 500


@auth_bp.route('/verify-token', methods=['GET'])
@jwt_required()
def verify_token():
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({
                'success': False,
                'message': 'Invalid token',
                'error': 'INVALID_TOKEN'
            }), 401


        
        user = User.query.get(current_user['id'])

        if not user:
            return jsonify({
                'success': False,
                'message': 'User not found'
            }), 404

        return jsonify({
            'success': True,
            'message': 'Token is valid',
            'data': {
                'user': user.to_dict(include_employee=True, mask_sensitive=False) if hasattr(user, 'employee_profile') else user.to_dict(mask_sensitive=False)
            }
        }), 200
        
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Token verification failed',
            'error': 'An internal server error occurred.'
        }), 500

@auth_bp.route('/profile', methods=['GET'])
@jwt_required()
def get_profile():
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({
                'success': False,
                'message': 'Invalid token',
                'error': 'INVALID_TOKEN'
            }), 401


        
        user = User.query.get(current_user['id'])

        if not user:
            return jsonify({
                'success': False,
                'message': 'User not found'
            }), 404

        return jsonify({
            'success': True,
            'data': {
                'user': user.to_dict(mask_sensitive=False)
            }
        }), 200

    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to get profile',
            'error': 'An internal server error occurred.'
        }), 500


@auth_bp.route('/profile', methods=['PUT'])
@jwt_required()
@limiter.limit("20 per minute")
def update_profile():
    """Update the caller's own profile.

    Credential changes (``email``/``password``) are only accepted together with
    the **current password**, use the same password policy as registration, and
    revoke every previously issued token. Before this, any request carrying a
    valid access token could silently rewrite the account password - a stolen
    token was enough for permanent account takeover - and could swap the email
    address without re-verification.
    """
    request_id = g.get('request_id', 'unknown')
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({
                'success': False,
                'message': 'Authentication required',
                'error': 'MISSING_TOKEN'
            }), 401

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'success': False, 'message': 'Request body must be a JSON object'}), 400

        allowed_fields = set(PROFILE_WRITABLE_FIELDS) | set(PROFILE_CREDENTIAL_FIELDS) | {'current_password'}
        rejected = sorted(set(data) - allowed_fields)
        if rejected:
            return jsonify({
                'success': False,
                'message': f"These fields cannot be updated here: {', '.join(rejected)}"
            }), 400

        user = User.query.get(current_user['id'])
        if not user:
            return jsonify({
                'success': False,
                'message': 'User not found'
            }), 404

        wants_email = 'email' in data
        wants_password = 'password' in data
        credentials_changed = wants_email or wants_password

        if credentials_changed:
            current_password = data.get('current_password') or ''
            if not current_password or not user.check_password(current_password):
                log_audit('UPDATE_PROFILE', 'User', user.id, status='failed',
                          error_message='Credential change without valid current password',
                          user_id=user.id)
                return jsonify({
                    'success': False,
                    'message': 'Your current password is required to change your email or password',
                    'error': 'CURRENT_PASSWORD_REQUIRED'
                }), 401

        if 'name' in data:
            valid, message = validate_name(data['name'])
            if not valid:
                return jsonify({'success': False, 'message': message}), 400
            user.name = data['name'].strip()

        if 'phone' in data:
            valid, message = validate_phone(data['phone'])
            if not valid:
                return jsonify({'success': False, 'message': message}), 400
            user.phone = data['phone'] or None

        if 'address' in data:
            user.address = data['address'] or None

        if wants_email:
            new_email = str(data['email'] or '').lower().strip()
            valid, message = validate_email(new_email)
            if not valid:
                return jsonify({'success': False, 'message': message}), 400
            if User.query.filter(User.email == new_email, User.id != user.id).first():
                return jsonify({
                    'success': False,
                    'message': 'That email address is already in use'
                }), 409
            user.email = new_email

        if wants_password:
            valid, message = validate_password(data['password'])
            if not valid:
                return jsonify({'success': False, 'message': message}), 400
            user.set_password(data['password'])

        db.session.commit()

        if credentials_changed:
            # Kill every token (including refresh tokens we have never seen) so
            # a hijacked session dies with the credential change.
            _revoke_sessions(user.id, 'profile credential change', current_token_user_id=user.id)
            log_audit('UPDATE_PROFILE', 'User', user.id,
                      new_values={'credentials_changed': True,
                                  'email_changed': wants_email,
                                  'password_changed': wants_password},
                      user_id=user.id)

        return jsonify({
            'success': True,
            'message': 'Profile updated successfully',
            'data': {
                'user': user.to_dict(mask_sensitive=False),
                'reauthenticate': credentials_changed
            }
        }), 200

    except Exception as e:
        db.session.rollback()
        logger.error(f"[{request_id}] Update profile error: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to update profile',
            'error': 'An internal server error occurred.'
        }), 500


@auth_bp.route('/admin/create', methods=['POST'])
@jwt_required()
@role_required('super_admin')
@limiter.limit("5 per hour")
def create_admin():
    """Create another administrator account.

    Restricted to ``super_admin`` and to an explicit allow-list of roles. The
    previous implementation accepted any admin and wrote ``role`` straight from
    the request body, so an ordinary admin could mint a ``super_admin`` (or an
    arbitrary role string) and escalate privileges.
    """
    request_id = g.get('request_id', 'unknown')
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({
                'success': False,
                'message': 'Authentication required',
                'error': 'MISSING_TOKEN'
            }), 401

        data = request.get_json(silent=True) or {}

        required_fields = ['name', 'email', 'password']
        missing_fields = [f for f in required_fields if f not in data or not data[f]]
        if missing_fields:
            return jsonify({
                'success': False,
                'message': f'Missing required fields: {", ".join(missing_fields)}'
            }), 400

        email_valid, email_msg = validate_email(data['email'])
        if not email_valid:
            return jsonify({
                'success': False,
                'message': email_msg
            }), 400

        pwd_valid, pwd_msg = validate_password(data['password'])
        if not pwd_valid:
            return jsonify({
                'success': False,
                'message': pwd_msg
            }), 400

        role = str(data.get('role', 'admin')).lower().strip()
        if role not in ADMIN_CREATABLE_ROLES:
            log_audit('CREATE_ADMIN', 'User', None, status='failed',
                      error_message=f'Rejected role={role!r}',
                      admin_id=current_user['id'])
            return jsonify({
                'success': False,
                'message': f"Invalid role. Allowed roles: {', '.join(ADMIN_CREATABLE_ROLES)}"
            }), 400

        email = data['email'].lower().strip()
        if User.query.filter_by(email=email).first():
            return jsonify({
                'success': False,
                'message': 'A user with this email already exists'
            }), 409

        user = User()
        user.name = data['name'].strip()
        user.email = email
        user.set_password(data['password'])
        user.role = role
        user.is_admin = True

        db.session.add(user)
        db.session.commit()

        cache_delete_pattern("employees:*")
        cache_delete_pattern("admin:users*")

        log_audit('CREATE_ADMIN', 'User', user.id,
                  new_values={'email': user.email, 'name': user.name, 'role': user.role},
                  user_id=user.id, admin_id=current_user['id'])

        return jsonify({
            'success': True,
            'message': 'Admin account created successfully',
            'data': {
                'admin': user.to_dict()
            }
        }), 201

    except Exception as e:
        db.session.rollback()
        logger.error(f"[{request_id}] Create admin error: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to create admin account',
            'error': 'An internal server error occurred.'
        }), 500


@auth_bp.route('/admin/pending-employees', methods=['GET'])
@jwt_required()
def get_pending_employees():
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({
                'success': False,
                'message': 'Invalid token',
                'error': 'INVALID_TOKEN'
            }), 401


        
        if current_user['role'] not in ['admin', 'super_admin']:
            return jsonify({
                'success': False,
                'message': 'Admin access required'
            }), 403
        
        cache_key = "admin:pending_employees"
        cached = cache_get(cache_key)
        if cached is not None:
            return jsonify(cached), 200

        pending_employees = db.session.query(User, Employee).join(
            Employee, User.id == Employee.user_id
        ).filter(
            Employee.status == 'pending'
        ).all()
        
        result = []
        for user, employee in pending_employees:
            result.append({
                'user': user.to_dict(),
                'employee': employee.to_dict()
            })

        response = {
            'success': True,
            'data': {
                'pending_employees': result,
                'count': len(result)
            }
        }

        cache_set(cache_key, response, REDIS_SHORT_TTL)

        return jsonify(response), 200
        
    except Exception as e:
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to fetch pending employees',
            'error': 'An internal server error occurred.'
        }), 500


@auth_bp.route('/admin/approve-employee/<int:user_id>', methods=['POST'])
@jwt_required()
@limiter.limit("10 per minute")
def approve_employee(user_id):
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({
                'success': False,
                'message': 'Invalid token',
                'error': 'INVALID_TOKEN'
            }), 401


        
        if current_user['role'] not in ['admin', 'super_admin']:
            return jsonify({
                'success': False,
                'message': 'Admin access required'
            }), 403
        
        data = request.get_json()
        action = data.get('action', 'approve')
        
        user = User.query.get(user_id)
        if not user or user.role != 'employee':
            return jsonify({
                'success': False,
                'message': 'Employee not found'
            }), 404
        
        employee = Employee.query.filter_by(user_id=user_id).first()
        if not employee:
            return jsonify({
                'success': False,
                'message': 'Employee profile not found'
            }), 404
        
        if action == 'approve':
            user.is_active = True
            employee.status = 'active'
            message = 'Employee approved successfully'
        elif action == 'reject':
            user.is_active = False
            employee.status = 'rejected'
            message = 'Employee registration rejected'
        else:
            return jsonify({
                'success': False,
                'message': 'Invalid action. Use "approve" or "reject"'
            }), 400
        
        db.session.commit()

        cache_delete_pattern("employees:*")
        cache_delete_pattern("admin:users")

        admin_id = current_user['id'] if current_user['role'] in ['admin', 'super_admin'] else None
        log_audit(
            f'EMPLOYEE_{action.upper()}',
            'Employee',
            user_id,
            new_values={'status': employee.status},
            admin_id=admin_id
        )
        
        return jsonify({
            'success': True,
            'message': message,
            'data': {
                'user': user.to_dict(),
                'employee': employee.to_dict()
            }
        }), 200
        
    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to process employee approval',
            'error': 'An internal server error occurred.'
        }), 500


def _reset_user_password(user, new_password, current_token_user_id=None):
    """Validate and apply a new password to a User record.

    Also revokes every token already issued to the account: a password reset is
    the canonical "someone may have had access" signal, so every existing
    session (access *and* refresh) must stop working.

    ``current_token_user_id`` is the id of the caller performing the reset.
    It is forwarded to :func:`_revoke_sessions` so that only the caller's own
    token is blocklisted when the caller is the user being reset - an admin
    resetting somebody else's password keeps their own session.
    """
    pwd_valid, pwd_msg = validate_password(new_password)
    if not pwd_valid:
        return None, pwd_msg
    user.set_password(new_password)
    db.session.commit()
    _revoke_sessions(user.id, 'password reset', current_token_user_id=current_token_user_id)
    return True, None


@auth_bp.route('/profile/reset-password', methods=['POST'])
@jwt_required()
@limiter.limit("5 per minute")
def reset_own_password():
    """Self-service password reset. Requires the current password."""
    request_id = g.get('request_id', 'unknown')
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({
                'success': False,
                'message': 'Authentication required',
                'error': 'MISSING_TOKEN'
            }), 401

        data = request.get_json(silent=True) or {}
        current_password = data.get('current_password', '')
        new_password = data.get('new_password', '')

        if not current_password or not new_password:
            return jsonify({
                'success': False,
                'message': 'Current password and new password are required'
            }), 400

        user = User.query.get(current_user['id'])
        if not user or not user.check_password(current_password):
            log_audit('PASSWORD_RESET', 'User', user.id if user else None,
                      status='failed', error_message='Current password incorrect',
                      user_id=current_user['id'])
            return jsonify({
                'success': False,
                'message': 'Current password is incorrect'
            }), 401

        ok, err = _reset_user_password(user, new_password, current_token_user_id=user.id)
        if not ok:
            return jsonify({'success': False, 'message': err}), 400

        log_audit('PASSWORD_RESET', 'User', user.id,
                  new_values={'method': 'self_service'}, user_id=user.id)
        return jsonify({
            'success': True,
            'message': 'Password updated successfully'
        }), 200

    except Exception as e:
        db.session.rollback()
        logger.error(f"[{request_id}] Password reset error: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to reset password'
        }), 500


@auth_bp.route('/admin/users/<int:user_id>/reset-password', methods=['POST'])
@jwt_required()
@admin_required
@limiter.limit("10 per minute")
def admin_reset_user_password(user_id):
    """Admin reset a user's password. Does NOT require the current password."""
    request_id = g.get('request_id', 'unknown')
    try:
        current_user = get_current_user()
        data = request.get_json(silent=True) or {}
        new_password = data.get('new_password', '')
        send_email = data.get('send_email', False)

        if not new_password:
            return jsonify({
                'success': False,
                'message': 'New password is required'
            }), 400

        user = User.query.get(user_id)
        if not user:
            return jsonify({
                'success': False,
                'message': 'User not found'
            }), 404

        ok, err = _reset_user_password(
            user, new_password,
            current_token_user_id=current_user['id'] if current_user else None,
        )
        if not ok:
            return jsonify({'success': False, 'message': err}), 400

        admin_id = current_user['id'] if current_user else None
        log_audit('PASSWORD_RESET', 'User', user.id,
                  new_values={'method': 'admin_reset', 'reset_by': admin_id},
                  user_id=user.id, admin_id=admin_id)

        response = {
            'success': True,
            'message': 'Password reset successfully',
            'data': {
                'user': user.to_dict(mask_sensitive=False)
            }
        }

        if send_email:
            try:
                from app.utils.email import send_email
                send_email(
                    user.email,
                    'Your AutoConcierge password has been reset',
                    f"Hello {user.name},\n\n"
                    f"Your password was reset by an administrator on "
                    f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}.\n\n"
                    f"If you did not request this change, please contact support immediately.\n\n"
                    f"Please log in and update your password at your earliest convenience.\n\n"
                    f"AutoConcierge Support"
                )
            except Exception as e:
                logger.warning(f"Failed to send reset email to {user.email}: {str(e)}")

        return jsonify(response), 200

    except Exception as e:
        db.session.rollback()
        logger.error(f"[{request_id}] Admin password reset error: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to reset password'
        }), 500


@auth_bp.route('/admin/employees/<int:user_id>/status', methods=['PUT'])
@jwt_required()
@limiter.limit("20 per minute")
def update_employee_status(user_id):
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({
                'success': False,
                'message': 'Invalid token',
                'error': 'INVALID_TOKEN'
            }), 401


        
        if current_user['role'] not in ['admin', 'super_admin']:
            return jsonify({
                'success': False,
                'message': 'Admin access required'
            }), 403
        
        data = request.get_json()
        new_status = data.get('status')
        
        if new_status not in ['active', 'off-duty', 'suspended']:
            return jsonify({
                'success': False,
                'message': 'Invalid status. Use "active", "off-duty", or "suspended"'
            }), 400
        
        user = User.query.get(user_id)
        if not user or user.role != 'employee':
            return jsonify({
                'success': False,
                'message': 'Employee not found'
            }), 404
        
        employee = Employee.query.filter_by(user_id=user_id).first()
        if not employee:
            return jsonify({
                'success': False,
                'message': 'Employee profile not found'
            }), 404
        
        old_status = employee.status
        employee.status = new_status
        if new_status in ('suspended', 'terminated'):
            user.is_active = False
        elif old_status in ('suspended', 'terminated') and new_status == 'active':
            user.is_active = True

        db.session.commit()

        cache_delete_pattern("employees:*")
        cache_delete_pattern("admin:users")

        admin_id = current_user['id'] if current_user['role'] in ['admin', 'super_admin'] else None
        log_audit(
            'UPDATE_EMPLOYEE_STATUS',
            'Employee',
            user_id,
            old_values={'status': old_status},
            new_values={'status': new_status},
            admin_id=admin_id
        )
        
        return jsonify({
            'success': True,
            'message': f'Employee status updated to {new_status}',
            'data': {
                'user': user.to_dict(),
                'employee': employee.to_dict()
            }
        }), 200
        
    except Exception as e:
        db.session.rollback()
        logger.error(str(e), exc_info=True)
        return jsonify({
            'success': False,
            'message': 'Failed to update employee status',
            'error': 'An internal server error occurred.'
        }), 500