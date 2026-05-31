# schemas.py
# Put this in a shared module or copy-paste into each function (for simple monorepo)
from __future__ import annotations

from typing import Literal, Optional, Dict, Any
from pydantic import BaseModel, Field, EmailStr, HttpUrl, validator, field_validator


class SmsDelivery(BaseModel):
    phone_number: str = Field(..., pattern=r"^\+[1-9]\d{1,14}$")  # E.164 format
    country_code: Optional[str] = None  # ISO 3166-1 alpha-2, e.g. "VN"


class EmailDelivery(BaseModel):
    email_address: EmailStr
    preferred_name: Optional[str] = None


class PushDelivery(BaseModel):
    fcm_token: str = Field(..., min_length=32)  # rough minimal length check
    device_type: Optional[Literal["android", "ios", "web"]] = None


class DeliveryInfo(BaseModel):
    sms: Optional[SmsDelivery] = None
    email: Optional[EmailDelivery] = None
    push_notification: Optional[PushDelivery] = Field(None, alias="push")


class PreRenderedContent(BaseModel):
    sms: Optional[str] = None
    email_subject: Optional[str] = None
    email_body: Optional[str] = None  # HTML
    push_title: Optional[str] = None
    push_body: Optional[str] = None


class AlertMessage(BaseModel):
    """
    Unified schema for alert messages arriving via Pub/Sub.
    All fields are required unless marked optional.
    """
    alert_id: Optional[str] = None
    alert_title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(..., min_length=1, max_length=2000)
    user_id: str = Field(..., min_length=3)
    channel: Literal["sms", "email", "push", "push_notification"]
    action: str = Field(..., min_length=1, max_length=100)

    # Optional but very useful fields
    priority: Optional[Literal["low", "normal", "high", "critical"]] = "normal"
    created_at: Optional[str] = None  # ISO 8601 recommended

    delivery: DeliveryInfo = Field(...)

    pre_rendered: Optional[PreRenderedContent] = None

    # Extra flexible bag for future fields / custom data
    metadata: Optional[Dict[str, Any]] = None

    @field_validator("channel", mode="before")
    @classmethod
    def normalize_channel(cls, v: Any) -> str:
        if isinstance(v, str):
            v = v.lower().replace(" ", "_").replace("notification", "")
            if v == "push_notification":
                return "push"
            return v
        raise ValueError("channel must be string")

    class Config:
        populate_by_name = True
        extra = "allow"  # allow unknown fields (forward compatibility)