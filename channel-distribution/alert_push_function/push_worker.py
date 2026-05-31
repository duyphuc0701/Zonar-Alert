# push/main.py
import base64
import json
import logging
import os
from typing import Dict, Any

import firebase_admin
from firebase_admin import credentials, messaging

from shared.utils import fetch_template, format_message

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Initialize Firebase Admin (uses ADC in GCP)
if not firebase_admin._apps:
    cred = credentials.ApplicationDefault()
    firebase_admin.initialize_app(cred)


def push_handler(event: Dict[str, Any], context: Any) -> None:
    try:
        payload = base64.b64decode(event["data"]).decode("utf-8")
        msg = json.loads(payload)

        channel = msg.get("channel", "").lower()
        if channel not in ("push", "push_notification"):
            logger.warning(f"Wrong channel: {channel}")
            return

        # Extract delivery
        delivery = msg.get("delivery", {}) or {}
        push_info = delivery.get("push_notification", {}) or {}
        token = push_info.get("fcm_token")

        if not token:
            raise ValueError("Missing fcm_token in delivery.push_notification")

        # Get alert_type for measurement-specific template
        alert_type = msg.get("type", "general")

        # Title & body
        title = (
            msg.get("pre_rendered", {}).get("push_title")
            or msg.get("alert_title", "Alert")
        )

        body = msg.get("pre_rendered", {}).get("push_body")
        if not body:
            template_str = fetch_template("push_notification", alert_type)
            body = format_message(template_str, msg)

        # Send
        message = messaging.Message(
            notification=messaging.Notification(
                title=title[:200],
                body=body[:1000]
            ),
            token=token
        )

        response = messaging.send(message)
        logger.info(f"Push sent – message ID: {response}")

    except Exception as e:
        logger.error(f"Push processing failed: {str(e)}", exc_info=True)
        raise