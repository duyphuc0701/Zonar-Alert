# shared/utils.py
# shared/utils.py
import logging
import os
import requests
from typing import Dict, Any, Optional

from tenacity import (
    retry,
    stop_after_attempt,
    wait_random_exponential,
    retry_if_exception_type,
    before_sleep_log,
)

logger = logging.getLogger(__name__)

# ────────────────────────────────────────────────────────────────
# Environment variables
TEMPLATE_SERVICE_URL = os.environ.get(
    "TEMPLATE_SERVICE_URL",
    "https://template-service.example.com/api/v1"
)

# ────────────────────────────────────────────────────────────────
# Custom wait strategy respecting Retry-After header
def wait_respect_retry_after(
    exponential_min: float = 0.5,
    exponential_max: float = 45.0,
):
    def wait_fn(retry_state):
        exc = retry_state.outcome.exception()

        if isinstance(exc, requests.exceptions.HTTPError) and exc.response is not None:
            resp = exc.response
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                if retry_after:
                    try:
                        seconds = float(retry_after)
                        logger.info(f"Template 429 → respecting Retry-After: {seconds}s")
                        return seconds
                    except (ValueError, TypeError):
                        pass

                logger.warning(
                    f"429 from Template Service - no Retry-After. "
                    f"X-RateLimit-Remaining: {resp.headers.get('X-RateLimit-Remaining')}, "
                    f"X-RateLimit-Reset: {resp.headers.get('X-RateLimit-Reset')}"
                )

        # fallback: exponential + jitter
        wait = wait_random_exponential(multiplier=1.3, min=exponential_min, max=exponential_max)
        seconds = wait(retry_state)
        logger.debug(f"Template retry wait (fallback): {seconds:.2f}s")
        return seconds

    return wait_fn


# ────────────────────────────────────────────────────────────────
@retry(
    stop=stop_after_attempt(7),
    wait=wait_respect_retry_after(),
    retry=retry_if_exception_type((requests.exceptions.HTTPError, requests.exceptions.RequestException)),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)
def fetch_template(channel: str, alert_type: str) -> str:
    """
    Fetch template from Template Service with rate-limit-aware retry.
    Now includes alert_type (e.g., 'overspeed', 'low_fuel') to get measurement-specific template.
    """
    url = f"{TEMPLATE_SERVICE_URL}/templates?channel={channel.lower()}&alert_type={alert_type.lower()}"
    resp = requests.get(url, timeout=7)
    resp.raise_for_status()

    data = resp.json()
    template = (
        data.get("template")
        or data.get("body")
        or data.get("content")
        or data.get("text")
    )

    if not template or not isinstance(template, str):
        raise ValueError(f"No valid template string returned for channel: {channel} and alert_type: {alert_type}")

    return template


# ────────────────────────────────────────────────────────────────
def format_message(template: str, msg: Dict[str, Any]) -> str:
    """
    Safely format the template string using message fields, including measurements.
    Computes deviation, sign, operator, and unit for each measurement to handle >/< thresholds.
    Flattens measurements dict into format kwargs.
    Returns a fallback message if formatting fails.
    """
    try:
        format_kwargs = {
            "title": msg.get("alert_title", "Unknown"),
            "description": msg.get("description", "No description"),
            "action": msg.get("action", "Review"),
            "vehicle_id": msg.get("vehicle_id", ""),
            "alert_type": msg.get("type", ""),
            "severity": msg.get("severity", ""),
        }

        # Flatten measurements from context
        context = msg.get("context", {})
        measurements = context.get("measurements", {})

        # Assume flat dict like {"velocity_kmh": 145.2, "threshold_kmh": 120.0}
        # Find pairs: for each non-threshold key, look for corresponding threshold
        for key in list(measurements.keys()):
            if key.startswith("threshold_"):
                continue

            # Assume threshold_key = "threshold_" + suffix (e.g., "threshold_kmh" for "velocity_kmh")
            suffix = "_".join(key.split("_")[1:]) if "_" in key else key
            threshold_key = f"threshold_{suffix}"

            if threshold_key in measurements:
                value = measurements.get(key)
                threshold = measurements.get(threshold_key)

                if isinstance(value, (int, float)) and isinstance(threshold, (int, float)):
                    deviation = value - threshold
                    abs_deviation = abs(deviation)
                    if deviation > 0:
                        sign = "above"
                        operator = ">"
                    elif deviation < 0:
                        sign = "below"
                        operator = "<"
                    else:
                        sign = "at"
                        operator = "="

                    # Extract unit from key (e.g., "kmh" → "km/h")
                    unit_parts = key.split("_")
                    unit = unit_parts[-1].replace("kmh", "km/h").upper() if len(unit_parts) > 1 else ""

                    # Add to kwargs
                    format_kwargs[key] = value
                    format_kwargs[threshold_key] = threshold
                    format_kwargs[f"deviation_{key}"] = deviation
                    format_kwargs[f"abs_deviation_{key}"] = abs_deviation
                    format_kwargs[f"sign_{key}"] = sign
                    format_kwargs[f"operator_{key}"] = operator
                    format_kwargs[f"unit_{key}"] = unit

        # Add other context fields
        for key, value in context.items():
            if key != "measurements":
                format_kwargs[key] = value

        return template.format(**format_kwargs)

    except Exception as e:
        logger.warning(f"Template formatting failed: {str(e)}", exc_info=True)
        # Build fallback with basic deviation info
        fallback = f"Alert: {format_kwargs.get('title')} - {format_kwargs.get('description')}. Action: {format_kwargs.get('action')}."
        if measurements:
            fallback += " Measurements:"
            for key in measurements:
                if not key.startswith("threshold_"):
                    if f"sign_{key}" in format_kwargs:
                        fallback += f" {key}: {format_kwargs.get(key)} is {format_kwargs.get(f'sign_{key}')} threshold {format_kwargs.get(f'threshold_{key}')} by {format_kwargs.get(f'abs_deviation_{key}')} {format_kwargs.get(f'unit_{key}')};"
        return fallback