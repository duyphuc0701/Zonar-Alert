# sms/main.py
import base64
import json
import logging
import os
from typing import Dict, Any

from twilio.rest import Client
from twilio.base.exceptions import TwilioRestException

from shared.utils import fetch_template, format_message

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TWILIO_ACCOUNT_SID = os.environ["TWILIO_ACCOUNT_SID"]
TWILIO_AUTH_TOKEN  = os.environ["TWILIO_AUTH_TOKEN"]
TWILIO_FROM_NUMBER = os.environ["TWILIO_FROM_NUMBER"]


def sms_handler(event: Dict[str, Any], context: Any) -> None:
    try:
        payload = base64.b64decode(event["data"]).decode("utf-8")
        msg = json.loads(payload)

        if msg.get("channel", "").lower() != "sms":
            logger.warning(f"Wrong channel: {msg.get('channel')}")
            return

        # Extract delivery target
        delivery = msg.get("delivery", {}) or {}
        sms_info = delivery.get("sms", {}) or {}
        phone = sms_info.get("phone_number")

        if not phone:
            raise ValueError("Missing phone_number in delivery.sms")

        # Get alert_type for measurement-specific template
        alert_type = msg.get("type", "general")  # fallback to 'general' if missing

        # Get template or use pre-rendered
        body = msg.get("pre_rendered", {}).get("sms")
        if not body:
            template_str = fetch_template("sms", alert_type)
            body = format_message(template_str, msg)

        # Truncate if needed (Twilio limit ~1600 chars)
        if len(body) > 1600:
            body = body[:1590] + "..."

        # Send
        client = Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)
        message = client.messages.create(
            body=body,
            from_=TWILIO_FROM_NUMBER,
            to=phone
        )
        logger.info(f"SMS sent – SID: {message.sid}")

    except Exception as e:
        logger.error(f"SMS processing failed: {str(e)}", exc_info=True)
        raise  # → nack → retry → DLQ