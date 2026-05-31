# app.py
import base64
import json
import logging
import os

from fastapi import FastAPI, Request, HTTPException, status
from schemas import *
from utils import *
from google.cloud import firestore
from datetime import datetime, timezone

from redis.asyncio import Redis

redis = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
CACHE_TTL_SEC = 600

db = firestore.AsyncClient()
COOLDOWN_COLLECTION = "vehicle_alert_cooldowns"
DEFAULT_COOLDOWN_SEC = 3600  # 1 hour

# Optional: per-type config (can come from environment or Firestore config doc)
COOLDOWN_BY_TYPE = {
    "overspeed": 1800,      # 30 min for speed
    "low_battery": 7200,    # 2 hours
    # ...
}

app = FastAPI(title="Alert Enrichment Service")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# --------------------- Main Handler ---------------------

@app.post("/events/alert")
async def handle_pubsub_event(request: Request):
    """
    Pub/Sub push handler with DLQ support.
    Raises exceptions → Pub/Sub retries → DLQ after max attempts.
    """
    try:
        body = await request.json()
    except Exception:
        logger.error("Invalid request body")
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid JSON")

    # Extract message data (supports both raw Pub/Sub push and CloudEvent)
    message_data_b64 = None
    if "message" in body and "data" in body["message"]:
        message_data_b64 = body["message"]["data"]
    elif "data" in body:
        message_data_b64 = body["data"]

    if not message_data_b64:
        logger.error("No message data in payload")
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No message data")

    try:
        payload_bytes = base64.b64decode(message_data_b64)
        raw_str = payload_bytes.decode("utf-8")
        raw_alert_dict = json.loads(raw_str)
        raw_alert = RawAlert.model_validate(raw_alert_dict)
    except Exception as e:
        # Validation or decode failure → DLQ immediately (poison message)
        logger.error(f"Payload invalid: {str(e)}", extra={"body": body})
        # Optional: manually send to DLQ
        publish_to_dlq({"raw": str(body)}, e)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Invalid payload: {str(e)}")

    logger.info(f"Enriching alert {raw_alert.alert_id} for vehicle {raw_alert.vehicle_id}")

    vehicle_id = raw_alert.vehicle_id
    alert_type = raw_alert.type.lower()  # normalize

    cooldown_sec = COOLDOWN_BY_TYPE.get(alert_type, DEFAULT_COOLDOWN_SEC)

    # Transaction to check & reserve cooldown slot
    @firestore.transactional
    async def check_and_update_cooldown(transaction):
        doc_ref = db.collection(COOLDOWN_COLLECTION).document(f"{vehicle_id}_{alert_type}")
        doc = await transaction.get(doc_ref)

        now = datetime.now(timezone.utc)

        if doc.exists:
            data = doc.to_dict()
            last_sent = data.get("last_sent_at")
            if last_sent:
                age = (now - last_sent).total_seconds()
                if age < cooldown_sec:
                    logger.info(f"Cooldown active for {vehicle_id}/{alert_type} – age={age:.0f}s")
                    return False, None  # skip

        # Can send → update or create
        new_data = {
            "vehicle_id": vehicle_id,
            "alert_type": alert_type,
            "last_sent_at": now,
            "last_sent_severity": raw_alert.severity,
            "updated_at": now,
            # optional: "ttl": now + timedelta(days=30),
        }
        transaction.set(doc_ref, new_data, merge=True)
        return True, now

    # Run transaction (retries on conflict)
    can_send, send_time = await db.run_transaction(check_and_update_cooldown)

    if not can_send:
        return {"status": "skipped_cooldown"}

    try:
        users = await fetch_subscribed_users(raw_alert.vehicle_id)
    except Exception as e:
        logger.error(f"Failed to fetch users for {raw_alert.vehicle_id}", exc_info=True)
        # Optionally: manual DLQ if you don't want to rely only on Pub/Sub retries
        # publish_to_dlq(raw_alert_dict, e)
        raise  # ← Let Pub/Sub handle retry/DLQ

    if not users:
        logger.info(f"No subscribers for vehicle {raw_alert.vehicle_id}")
        return {"status": "no_subscribers"}

    published_count = 0
    for user in users:
        for channel in user.channels:
            if channel not in ("sms", "email", "push_notification"):
                continue

            delivery = {}
            if channel == "sms" and user.phone_number:
                delivery["sms"] = {"phone_number": user.phone_number}
            elif channel == "email" and user.email_address:
                delivery["email"] = {"email_address": user.email_address, "preferred_name": user.preferred_name}
            elif channel == "push_notification" and user.fcm_token:
                delivery["push_notification"] = {"fcm_token": user.fcm_token}
            else:
                continue

            enriched = EnrichedAlert(
                alert_id=raw_alert.alert_id,
                vehicle_id=raw_alert.vehicle_id,
                timestamp=raw_alert.timestamp,
                type=raw_alert.type,
                severity=raw_alert.severity,
                description=raw_alert.description or f"{raw_alert.type} alert",
                user_id=user.user_id,
                channel=channel,
                delivery=delivery,
                context={"measurements": raw_alert.measurements}
            )

            try:
                publish_enriched(channel, enriched)
                published_count += 1
            except Exception as pub_err:
                logger.error(f"Publish failed for {user.user_id}/{channel}", exc_info=True)
                # Optional: manual DLQ for downstream publish failures
                # publish_to_dlq(enriched.model_dump(), pub_err)
                # But usually better to raise → Pub/Sub retry whole message

    return {"status": "ok", "published": published_count}

@app.get("/health")
def health():
    return {"status": "healthy"}