"""Transactional email via Resend. Without a key, emails are printed to the log (dev)."""
import logging

import requests
from flask import current_app

log = logging.getLogger(__name__)


def send(to, subject, text):
    cfg = current_app.config
    if not cfg["RESEND_API_KEY"]:
        log.info("EMAIL (not sent, no RESEND_API_KEY) to=%s subject=%s\n%s", to, subject, text)
        return False
    try:
        r = requests.post("https://api.resend.com/emails", timeout=20,
                          headers={"Authorization": f"Bearer {cfg['RESEND_API_KEY']}"},
                          json={"from": cfg["EMAIL_FROM"], "to": [to], "subject": subject, "text": text})
        r.raise_for_status()
        return True
    except Exception as e:  # email must never break the request
        log.warning("email to %s failed: %s", to, e)
        return False


def verify_email(user, link):
    send(user.email, "Confirm your DefendMe email",
         f"Hi,\n\nConfirm your email for DefendMe by opening this link:\n{link}\n\n"
         "If you didn't create an account, ignore this email.\n\nVantedge")


def reset_email(user, link):
    send(user.email, "Reset your DefendMe password",
         f"Hi,\n\nReset your password with this link. It works once and expires in 1 hour:\n{link}\n\n"
         "If you didn't ask for this, ignore this email.\n\nVantedge")


def feedback_ready_email(user, title, link):
    send(user.email, "Your DefendMe feedback is ready",
         f"Hi {user.first_name},\n\nYour feedback on \"{title}\" is ready. Only you can see it:\n{link}\n\nVantedge")


def account_deleted_email(email):
    send(email, "Your DefendMe account has been deleted",
         "Hi,\n\nYour DefendMe account, files, recordings, transcripts and feedback have been deleted.\n\nVantedge")


def admin_alert(subject, text):
    to = current_app.config["ADMIN_ALERT_EMAIL"]
    if to:
        send(to, f"[DefendMe alert] {subject}", text)
    else:
        log.error("ADMIN ALERT %s: %s", subject, text)
