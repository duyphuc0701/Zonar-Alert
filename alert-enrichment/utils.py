import json
import os
from typing import List, Dict

import logging
import httpx
from httpx import HTTPStatusError, RequestError
from tenacity import retry, stop_after_attempt, wait_random_exponential, retry_if_exception_type
from schemas import *

from redis.asyncio import Redis
from google.cloud import pubsub_v1

redis = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
CACHE_TTL_SEC = 600

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# --------------------- Config ---------------------
PROJECT_ID = os.environ.get("GCP_PROJECT", "your-project-id")
OUTPUT_TOPIC_PREFIX = "alert-enriched-"
DLQ_TOPIC_ID = "alert-raw-dlq"  # ← Your DLQ topic

USER_PREFERENCES_URL = os.environ.get("USER_PREFERENCES_SERVICE_URL", "...")
USER_SERVICE_HEADERS = {"Authorization": f"Bearer {os.environ.get('USER_SERVICE_TOKEN', '')}"}

publisher = pubsub_v1.PublisherClient()

# Custom wait strategy that prefers Retry-After header
def wait_with_retry_after(exponential_min: float = 1, exponential_max: float = 60):
    """
    Returns a wait function that:
    - Uses Retry-After if present (in seconds)
    - Falls back to exponential backoff + jitter
    """
    def wait_fn(retry_state):
        last_attempt = retry_state.outcome.exception()
        if isinstance(last_attempt, HTTPStatusError) and last_attempt.response is not None:
            response = last_attempt.response
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After")
                if retry_after:
                    try:
                        seconds = float(retry_after)
                        logger.info(f"Respecting Retry-After header: waiting {seconds}s")
                        return seconds
                    except (ValueError, TypeError):
                        pass  # fallback to exponential

        # Exponential backoff with jitter if no Retry-After
        wait = wait_random_exponential(multiplier=1, min=exponential_min, max=exponential_max)
        seconds = wait(retry_state)
        logger.info(f"No Retry-After → exponential backoff: waiting {seconds:.2f}s")
        return seconds

    return wait_fn

# Updated retry decorator (higher attempts for rate limiting scenarios)
@retry(
    stop=stop_after_attempt(6),                    # more attempts than before
    wait=wait_with_retry_after(exponential_min=1, exponential_max=60),
    retry=retry_if_exception_type((HTTPStatusError, RequestError)),
    reraise=True,                                   # raise final exception after retries
    before_sleep=lambda retry_state: logger.warning(
        f"Retrying User Preferences call (attempt {retry_state.attempt_number}) "
        f"after {retry_state.outcome.exception().__class__.__name__}"
    )
)
async def fetch_subscribed_users(vehicle_id: str) -> List[UserSubscription]:
    """
    Fetch users subscribed to vehicle alerts with rate-limit-aware retries.
    """
    cache_key = f"subscribers:{vehicle_id}"
    
    cached = await redis.get(cache_key)
    if cached:
        return [UserSubscription.model_validate(u) for u in json.loads(cached)]
    
    url = f"{USER_PREFERENCES_URL}/vehicles/{vehicle_id}/subscribers"
    
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            resp = await client.get(url, headers=USER_SERVICE_HEADERS)
            resp.raise_for_status()
            
            data = resp.json()
            users_raw = data.get("users", [])
            
            if not users_raw:
                logger.info(f"No subscribers found for vehicle {vehicle_id}")

            subscribers = [UserSubscription.model_validate(u) for u in users_raw]

            await redis.setex(cache_key, CACHE_TTL_SEC, json.dumps([u.model_dump() for u in subscribers]))
            
            return subscribers
        
        except HTTPStatusError as e:
            if e.response.status_code == 429:
                # Log useful headers for debugging
                logger.warning(
                    f"Rate limited (429) by User Preferences Service. "
                    f"Remaining: {e.response.headers.get('X-RateLimit-Remaining')}, "
                    f"Reset: {e.response.headers.get('X-RateLimit-Reset')}, "
                    f"Retry-After: {e.response.headers.get('Retry-After')}"
                )
            raise  # let tenacity handle retry

        except RequestError as e:
            logger.error(f"Network error calling User Preferences: {str(e)}")
            raise

def publish_enriched(channel: str, enriched: EnrichedAlert):
    topic_id = f"{OUTPUT_TOPIC_PREFIX}{channel}"
    topic_path = publisher.topic_path(PROJECT_ID, topic_id)
    data = json.dumps(enriched.model_dump(by_alias=True, exclude_none=True)).encode("utf-8")
    future = publisher.publish(topic_path, data)
    future.result(timeout=10)  # raise if publish fails
    logger.info(f"Published to {topic_id} for user {enriched.user_id}")

def publish_to_dlq(original_message: Dict, error: Exception):
    """Manually publish failed message to DLQ with extra context"""
    dlq_topic_path = publisher.topic_path(PROJECT_ID, DLQ_TOPIC_ID)
    
    dlq_payload = {
        "original_message": original_message,
        "error": str(error),
        "error_type": error.__class__.__name__,
        "timestamp": os.environ.get("CURRENT_TIME", ""),  # optional
        "service": "alert-enrichment"
    }
    
    data = json.dumps(dlq_payload).encode("utf-8")
    future = publisher.publish(dlq_topic_path, data)
    future.result(timeout=5)
    logger.error(f"Manually published failed message to DLQ: {str(error)}")
