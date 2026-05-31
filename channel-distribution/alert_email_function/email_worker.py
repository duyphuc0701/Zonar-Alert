# email/main.py
import base64
import json
import logging
import os
from typing import Dict, Any

from sendgrid import SendGridAPIClient
from sendgrid.helpers.mail import Mail, Email, To

from shared.utils import fetch_template, format_message

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

SENDGRID_API_KEY    = os.environ["SENDGRID_API_KEY"]
SENDGRID_FROM_EMAIL = os.environ["SENDGRID_FROM_EMAIL"]
SENDGRID_FROM_NAME  = os.environ.get("SENDGRID_FROM_NAME", "Alert System")


def email_handler(event: Dict[str, Any], context: Any) -> None:
    try:
        payload = base64.b64decode(event["data"]).decode("utf-8")
        msg = json.loads(payload)

        if msg.get("channel", "").lower() != "email":
            logger.warning(f"Wrong channel: {msg.get('channel')}")
            return

        # Extract delivery
        delivery = msg.get("delivery", {}) or {}
        email_info = delivery.get("email", {}) or {}
        to_email = email_info.get("email_address")

        if not to_email:
            raise ValueError("Missing email_address in delivery.email")

        # Get alert_type for measurement-specific template
        alert_type = msg.get("type", "general")

        # Subject & body
        subject = (
            msg.get("pre_rendered", {}).get("email_subject")
            or msg.get("alert_title", "Important Alert")
        )

        html_body = msg.get("pre_rendered", {}).get("email_body")
        if not html_body:
            template_str = fetch_template("email", alert_type)
            html_body = format_message(template_str, msg)

        # Send
        sg = SendGridAPIClient(SENDGRID_API_KEY)
        mail = Mail(
            from_email=Email(SENDGRID_FROM_EMAIL, SENDGRID_FROM_NAME),
            to_emails=To(to_email),
            subject=subject,
            html_content=html_body
        )
        response = sg.send(mail)
        if response.status_code >= 400:
            raise RuntimeError(f"SendGrid error {response.status_code}: {response.body}")

        logger.info(f"Email sent – status {response.status_code}")

    except Exception as e:
        logger.error(f"Email processing failed: {str(e)}", exc_info=True)
        raise