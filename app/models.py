from decimal import Decimal
from typing import Any, Literal
from pydantic import BaseModel, Field, AliasChoices, model_validator, ConfigDict

class Coordinates(BaseModel):
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False, validation_alias=AliasChoices("lat", "latitude"))
    lng: float = Field(ge=-180, le=180, allow_inf_nan=False, validation_alias=AliasChoices("lng", "lon", "longitude"))

class ActorsRequest(BaseModel):
    riders: int = Field(default=0, ge=0, le=1000)
    restaurants: int = Field(default=0, ge=0, le=1000)
    customers: int = Field(default=0, ge=0, le=1000)
    near: Coordinates
    rider_capacity: int = Field(default=2, ge=1, le=20)

class CreateOrder(BaseModel):
    model_config = ConfigDict(extra="ignore")
    restaurant_id: str = Field(min_length=1, max_length=128, validation_alias=AliasChoices("restaurant_id", "restaurantId"))
    total: Decimal = Field(gt=0, max_digits=12, decimal_places=2, validation_alias=AliasChoices("total", "amount", "total_amount"))
    pickup: Coordinates | None = Field(default=None, validation_alias=AliasChoices("pickup", "pickup_location", "restaurant_location"))
    dropoff: Coordinates | None = Field(default=None, validation_alias=AliasChoices("dropoff", "dropoff_location", "delivery", "delivery_location", "customer_location", "destination"))
    items: list[Any] = Field(default_factory=list, max_length=100)

    @model_validator(mode="before")
    @classmethod
    def flat_coordinates(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        for prefix, dest in (("pickup", "pickup"), ("restaurant", "pickup"), ("dropoff", "dropoff"), ("delivery", "dropoff"), ("customer", "dropoff")):
            lat = data.get(prefix + "_lat")
            lng = data.get(prefix + "_lng", data.get(prefix + "_lon"))
            if dest not in data and lat is not None and lng is not None:
                data[dest] = {"lat": lat, "lng": lng}
        return data

class StatusRequest(BaseModel):
    status: Literal["ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"] = Field(validation_alias=AliasChoices("status", "new_status"))
    @model_validator(mode="before")
    @classmethod
    def uppercase(cls, data):
        if isinstance(data, dict):
            data = dict(data)
            for key in ("status", "new_status"):
                if isinstance(data.get(key), str):
                    data[key] = data[key].upper()
        return data

class PaymentData(BaseModel):
    order_id: str = Field(min_length=1, max_length=128)
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)

class PaymentEvent(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    type: Literal["payment.succeeded"]
    data: PaymentData

class SupportRequest(BaseModel):
    order_id: str | None = Field(default=None, max_length=128, validation_alias=AliasChoices("order_id", "orderId"))
    question: str = Field(min_length=1, max_length=2000, validation_alias=AliasChoices("question", "message", "query"))

class AdminActor(BaseModel):
    role: Literal["customer", "restaurant", "rider", "admin"]
    capacity: int = Field(default=1, ge=1, le=20)
    location: Coordinates | None = None
