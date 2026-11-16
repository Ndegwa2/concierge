"""Test email send functionality with a captured (fake) SMTP server.

No real credentials or network are used: ``smtplib.SMTP`` is replaced with a
double that records the envelope and message instead of delivering them.
"""
from email import message_from_string
from unittest.mock import patch

import pytest

from app.utils.email import send_email, send_email_with_attachments


class CapturedSMTP:
    """Double for smtplib.SMTP that records the last sendmail call."""

    last_sent = None  # (from_addr, to_addrs, msg_string)
    last_started_tls = False
    last_logged_in = False

    def __init__(self, host, port):
        self.host = host
        self.port = port
        self.started_tls = False
        self.logged_in = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        self.started_tls = True
        CapturedSMTP.last_started_tls = True

    def login(self, user, password):
        self.logged_in = True
        CapturedSMTP.last_logged_in = True

    def sendmail(self, from_addr, to_addrs, msg_string):
        CapturedSMTP.last_sent = (from_addr, to_addrs, msg_string)

    def quit(self):
        pass


@pytest.fixture
def captured_smtp():
    CapturedSMTP.last_sent = None
    CapturedSMTP.last_started_tls = False
    CapturedSMTP.last_logged_in = False
    with patch('app.utils.email.smtplib.SMTP', CapturedSMTP) as smtp_cls:
        yield smtp_cls


def _last_message(app, captured_smtp):
    """Return the parsed email.Message from the most recent captured send."""
    assert CapturedSMTP.last_sent is not None, 'No email was sent'
    from_addr, to_addrs, msg_string = CapturedSMTP.last_sent
    return from_addr, to_addrs, message_from_string(msg_string)


def test_send_email_delivers_to_correct_recipient(app, captured_smtp):
    with app.app_context():
        app.config.update(
            MAIL_USERNAME='test@example.com',
            MAIL_PASSWORD='test-pass',
            MAIL_DEFAULT_SENDER='noreply@example.com',
        )
        send_email(to='client@example.com', subject='Welcome', body='Hello there')

    from_addr, to_addrs, msg = _last_message(app, captured_smtp)
    assert from_addr == 'noreply@example.com'
    assert to_addrs == ['client@example.com']
    assert msg['Subject'] == 'Welcome'
    body_bytes = msg.get_payload()[0].get_payload(decode=True)
    assert body_bytes.decode('utf-8') == 'Hello there'


def test_send_email_uses_tls_and_login(app, captured_smtp):
    with app.app_context():
        app.config.update(
            MAIL_USERNAME='test@example.com',
            MAIL_PASSWORD='test-pass',
            MAIL_USE_TLS=True,
        )
        send_email(to='client@example.com', subject='S', body='B')

    assert CapturedSMTP.last_sent is not None
    assert CapturedSMTP.last_started_tls is True
    assert CapturedSMTP.last_logged_in is True


def test_send_email_with_attachments(app, captured_smtp, tmp_path):
    with app.app_context():
        app.config.update(
            MAIL_USERNAME='test@example.com',
            MAIL_PASSWORD='test-pass',
            MAIL_DEFAULT_SENDER='noreply@example.com',
        )
        # Create a dummy attachment file on disk.
        attach = tmp_path / 'welcome.pdf'
        attach.write_bytes(b'%PDF-1.4 fake')

        send_email_with_attachments(
            to='client@example.com',
            subject='Pack',
            body='Welcome pack',
            attachments=[(str(attach), 'welcome.pdf')],
        )

    from_addr, to_addrs, msg = _last_message(app, captured_smtp)
    assert to_addrs == ['client@example.com']
    assert msg['Subject'] == 'Pack'
    assert 'attachment' in str(msg.get('Content-Type', '')).lower() or msg.is_multipart()


def test_send_email_raises_when_credentials_missing(app, captured_smtp):
    with app.app_context():
        app.config.update(MAIL_USERNAME=None, MAIL_PASSWORD=None)
        with pytest.raises(RuntimeError, match='Email credentials are not configured'):
            send_email(to='client@example.com', subject='S', body='B')
