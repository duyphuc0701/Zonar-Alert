# --------------------- Schemas ---------------------

class MeasurementContext(BaseModel):
    key: str
    value: float
    threshold: float
    unit: str = ""

class RawAlert(BaseModel):
    alert_id: str = Field(..., min_length=5)
    vehicle_id: str
    timestamp: str
    type: str
    severity: str
    description: Optional[str] = None
    measurements: Dict[str, Any]  # e.g. {"velocity_kmh": {"value":145.2, "threshold":120.0}}
    location: Optional[Dict] = None

    @field_validator("measurements", mode="before")
    @classmethod
    def normalize_measurements(cls, v):
        if not isinstance(v, dict):
            raise ValueError("measurements must be dict")
        return v

class UserSubscription(BaseModel):
    user_id: str
    channels: List[str]  # ["sms", "email", "push_notification"]
    phone_number: Optional[str] = None
    email_address: Optional[EmailStr] = None
    fcm_token: Optional[str] = None
    preferred_language: str = "vi"
    preferred_name: Optional[str] = None

class EnrichedAlert(BaseModel):
    alert_id: str
    vehicle_id: str
    timestamp: str
    type: str
    severity: str
    description: str
    user_id: str
    channel: str = Field(..., pattern="^(sms|email|push_notification)$")
    action: str = "review_vehicle_status"  # can be dynamic later
    priority: str = "high"                 # derive from severity

    delivery: Dict[str, Dict[str, Any]]

    context: Dict[str, Any] = Field(default_factory=dict)

    pre_rendered: Optional[Dict[str, str]] = None  # optional