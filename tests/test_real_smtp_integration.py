"""Sends a real crisis alert over a real SMTP connection (full TCP socket,
EHLO/STARTTLS/MAIL FROM/RCPT TO/DATA) to a local aiosmtpd server, instead of
a mocked smtplib.SMTP. README.md's "What's still not done" list named "a
real SMTP server" as something no tool in this environment could provide --
aiosmtpd is a real SMTP server, just a local one, so this closes that gap
for real rather than leaving it as a mock.

The only thing this can't be "real" about: a certificate signed by an actual
CA, since there is no real domain here to get one for. A self-signed
cert + an unverified client context (for this test only -- notify.py's own
ssl.create_default_context default, used everywhere else including by this
same test's other assertions, is never touched) stands in for that one piece.
Everything else -- the TCP handshake, STARTTLS negotiation, SMTP command
sequence, and what actually lands in an inbox -- is real.
"""
import socket
import ssl
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from aiosmtpd.controller import Controller

from app import db, notify


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _generate_self_signed_cert(tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc) - timedelta(minutes=5))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(minutes=30))
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "test_cert.pem"
    key_path = tmp_path / "test_key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    return str(cert_path), str(key_path)


class _CapturingHandler:
    """Records every message actually delivered over SMTP, instead of
    whatever notify.py merely attempted to send."""

    def __init__(self):
        self.messages = []

    async def handle_DATA(self, server, session, envelope):
        self.messages.append({
            "mail_from": envelope.mail_from,
            "rcpt_tos": list(envelope.rcpt_tos),
            "content": envelope.content.decode("utf-8", errors="replace"),
        })
        return "250 Message accepted for delivery"


@pytest.fixture
def real_smtp_server(tmp_path):
    """A real, local SMTP server requiring STARTTLS, same as a real
    university mail relay would."""
    cert_path, key_path = _generate_self_signed_cert(tmp_path)
    tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls_context.load_cert_chain(cert_path, key_path)

    port = _free_port()
    handler = _CapturingHandler()
    controller = Controller(
        handler, hostname="127.0.0.1", port=port,
        tls_context=tls_context, require_starttls=True,
    )
    controller.start()
    try:
        yield port, handler
    finally:
        controller.stop()


def test_crisis_alert_delivers_over_real_smtp_to_every_recipient(real_smtp_server, seeded, monkeypatch):
    port, handler = real_smtp_server
    monkeypatch.setenv("SIKE_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SIKE_SMTP_PORT", str(port))
    monkeypatch.setenv("SIKE_SMTP_FROM", "sike-alerts@example.test")
    # This test's server uses a self-signed cert (no real domain to get a
    # CA-signed one for). Accepting that is scoped to this one test via
    # monkeypatch; notify.py's real default (verify, always) is untouched
    # everywhere else, including production.
    monkeypatch.setattr(notify.ssl, "create_default_context", ssl._create_unverified_context)

    student_id = seeded["student_ids"]["Jordan"]
    clinician_id = seeded["clinician_ids"]["priya"]
    entry_id = str(uuid.uuid4())
    conn = db.get_conn()
    conn.execute(
        """INSERT INTO journal_entries (id, student_id, persona, intensity, entry_text, crisis_flag, created_at)
           VALUES (?, ?, 'admiral', 'listen', 'I want to end it all.', 1, '2026-01-01T00:00:00+00:00')""",
        (entry_id, student_id),
    )
    conn.commit()
    conn.close()

    # seeded's clinicians get email f"{username}@example.test"; sarah is the
    # supervisor, auto-cc'd by notify.py's own recipient routing.
    notify.send_crisis_alert(entry_id, "Jordan", "priya@example.test", clinician_id, student_id)

    assert len(handler.messages) == 2
    recipients = {addr for m in handler.messages for addr in m["rcpt_tos"]}
    assert recipients == {"priya@example.test", "sarah@example.test"}

    # The one thing every message must never contain, delivered or not:
    # the entry's actual text.
    for m in handler.messages:
        assert "end it all" not in m["content"]
        assert "Jordan" in m["content"]  # the display name is fine; it's not the entry content

    conn = db.get_conn()
    rows = conn.execute("SELECT success FROM escalation_log WHERE student_id = ?", (student_id,)).fetchall()
    conn.close()
    assert len(rows) == 2
    assert all(r["success"] == 1 for r in rows)


def test_crisis_alert_logs_failure_when_tls_cert_is_rejected(real_smtp_server, seeded, monkeypatch):
    """Without the unverified-context override, a real client correctly
    refuses a self-signed cert -- proving the production code path (which
    always verifies) would equally refuse a misconfigured real relay,
    rather than silently sending over an unverified connection."""
    port, handler = real_smtp_server
    monkeypatch.setenv("SIKE_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SIKE_SMTP_PORT", str(port))
    # No ssl override this time: notify.py's real, always-verifying default.

    student_id = seeded["student_ids"]["Jordan"]
    clinician_id = seeded["clinician_ids"]["priya"]
    entry_id = str(uuid.uuid4())
    conn = db.get_conn()
    conn.execute(
        """INSERT INTO journal_entries (id, student_id, persona, intensity, entry_text, crisis_flag, created_at)
           VALUES (?, ?, 'admiral', 'listen', 'I want to end it all.', 1, '2026-01-01T00:00:00+00:00')""",
        (entry_id, student_id),
    )
    conn.commit()
    conn.close()

    notify.send_crisis_alert(entry_id, "Jordan", "priya@example.test", clinician_id, student_id)

    assert len(handler.messages) == 0  # nothing actually delivered
    conn = db.get_conn()
    rows = conn.execute("SELECT success, detail FROM escalation_log WHERE student_id = ?", (student_id,)).fetchall()
    conn.close()
    assert len(rows) == 2  # one attempt logged per recipient, each failed
    assert all(r["success"] == 0 for r in rows)
    assert all("SSL" in r["detail"] or "certificate" in r["detail"].lower() for r in rows)
