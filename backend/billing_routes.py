import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated

import razorpay
from razorpay.errors import (
    BadRequestError,
    GatewayError,
    ServerError,
    SignatureVerificationError,
)
from fastapi import APIRouter, Depends, HTTPException, Request
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError
from pydantic import BaseModel

from auth_routes import get_current_user
from db import database

router = APIRouter(prefix="/billing", tags=["Billing"])
accounts = database["billing_accounts"]
orders = database["billing_orders"]
events = database["billing_events"]

PLAN_ORDER = {"free": 0, "pro": 1, "business": 2}
PAYMENT_EVENTS = {"payment.captured"}


@dataclass(frozen=True)
class Plan:
    id: str
    name: str
    amount: int
    currency: str
    credits: int


PLAN_CATALOG = {
    "free": Plan("free", "Free", 0, "INR", 1000),
    "pro": Plan(
        "pro",
        "Pro",
        49900,
        "INR",
        20000,
    ),
    "business": Plan(
        "business",
        "Business",
        199900,
        "INR",
        100000,
    ),
}


class PlanRequest(BaseModel):
    plan_id: str


class PaymentVerification(BaseModel):
    razorpay_payment_id: str
    razorpay_order_id: str
    razorpay_signature: str


class BillingAccount(BaseModel):
    plan_id: str
    credits: int


class OrderCheckout(BaseModel):
    order_id: str
    plan_id: str
    amount: int
    currency: str
    account: BillingAccount


CurrentUser = Annotated[dict, Depends(get_current_user)]


def get_plan(plan_id: str) -> Plan:
    plan = PLAN_CATALOG.get(plan_id)
    if plan is None:
        raise HTTPException(status_code=400, detail="Unknown plan.")
    return plan


def get_razorpay_client() -> razorpay.Client:
    key_id = os.getenv("RAZORPAY_KEY_ID")
    key_secret = os.getenv("RAZORPAY_KEY_SECRET")
    if not key_id or not key_secret or not key_id.startswith("rzp_test_"):
        raise HTTPException(status_code=503, detail="Billing is not configured.")
    return razorpay.Client(auth=(key_id, key_secret))


def ensure_account(user_id: str) -> dict:
    now = datetime.now(timezone.utc)
    try:
        account = accounts.find_one_and_update(
            {"_id": user_id},
            {
                "$setOnInsert": {
                    "_id": user_id,
                    "plan_id": "free",
                    "credits": PLAN_CATALOG["free"].credits,
                    "free_granted": True,
                    "granted_events": [],
                    "created_at": now,
                    "updated_at": now,
                }
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )

        if not account.get("free_granted"):
            accounts.update_one(
                {"_id": user_id, "free_granted": {"$ne": True}},
                {
                    "$inc": {"credits": PLAN_CATALOG["free"].credits},
                    "$set": {"free_granted": True, "updated_at": now},
                },
            )
            account = accounts.find_one({"_id": user_id})
        return account
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="Could not load billing account.") from exc


def account_response(account: dict) -> BillingAccount:
    return BillingAccount(
        plan_id=account["plan_id"],
        credits=account["credits"],
    )


def verify_provider_payment(
    client: razorpay.Client,
    order_id: str,
    payment_id: str,
    plan: Plan,
) -> None:
    try:
        order = client.order.fetch(order_id)
        payment = client.payment.fetch(payment_id)
    except (BadRequestError, GatewayError, ServerError) as exc:
        raise HTTPException(
            status_code=502,
            detail="Could not verify the payment with the provider.",
        ) from exc

    payment_order_id = payment.get("order_id")
    if (
        order.get("amount") != plan.amount
        or order.get("currency") != plan.currency
        or payment_order_id != order_id
        or payment.get("status") != "captured"
        or payment.get("amount") != plan.amount
        or payment.get("currency") != plan.currency
    ):
        raise HTTPException(status_code=400, detail="Payment does not match the selected plan.")


def grant_verified_payment(
    user_id: str,
    plan: Plan,
    order_id: str,
    payment_id: str,
    event_id: str,
) -> BillingAccount:
    grant_key = f"payment:{payment_id}"
    now = datetime.now(timezone.utc)
    plan_rank = PLAN_ORDER[plan.id]

    try:
        result = accounts.update_one(
            {"_id": user_id, "granted_events": {"$ne": grant_key}},
            [
                {
                    "$set": {
                        "plan_id": {
                            "$cond": [
                                {
                                    "$gt": [
                                        plan_rank,
                                        {
                                            "$indexOfArray": [
                                                ["free", "pro", "business"],
                                                "$plan_id",
                                            ]
                                        },
                                    ]
                                },
                                plan.id,
                                "$plan_id",
                            ]
                        },
                        "credits": {"$add": ["$credits", plan.credits]},
                        "granted_events": {"$concatArrays": ["$granted_events", [grant_key]]},
                        "updated_at": now,
                    }
                }
            ],
        )

        events.update_one(
            {"_id": event_id},
            {
                "$setOnInsert": {
                    "_id": event_id,
                    "user_id": user_id,
                    "order_id": order_id,
                    "payment_id": payment_id,
                    "plan_id": plan.id,
                    "credits": plan.credits,
                    "granted": result.modified_count > 0,
                    "created_at": now,
                }
            },
            upsert=True,
        )

        account = accounts.find_one({"_id": user_id})
        return account_response(account)
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="Could not apply billing credits.") from exc


def get_order_mapping(order_id: str, user_id: str) -> dict:
    try:
        mapping = orders.find_one(
            {"_id": order_id, "user_id": user_id},
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="Could not load payment.") from exc

    if mapping is None:
        raise HTTPException(status_code=404, detail="Payment not found.")
    return mapping


@router.get("/plans")
def list_plans() -> list[dict]:
    return [
        {
            "id": plan.id,
            "name": plan.name,
            "amount": plan.amount,
            "currency": plan.currency,
            "credits": plan.credits,
        }
        for plan in PLAN_CATALOG.values()
    ]


@router.get("/status")
def billing_status(user: CurrentUser) -> BillingAccount:
    return account_response(ensure_account(user["uid"]))


@router.post("/order")
def create_order(
    request: PlanRequest,
    user: CurrentUser,
) -> BillingAccount | OrderCheckout:
    plan = get_plan(request.plan_id)
    account = ensure_account(user["uid"])

    if plan.id == "free":
        return account_response(account)
    client = get_razorpay_client()
    try:
        order_record = client.order.create(
            {
                "amount": plan.amount,
                "currency": plan.currency,
                "receipt": f"benchwork-{user['uid'][:12]}",
                "notes": {
                    "benchwork_user_id": user["uid"],
                    "benchwork_plan_id": plan.id,
                },
            }
        )
        order_id = order_record["id"]
        orders.insert_one(
            {
                "_id": order_id,
                "user_id": user["uid"],
                "plan_id": plan.id,
                "amount": plan.amount,
                "currency": plan.currency,
                "status": order_record.get("status", "created"),
                "created_at": datetime.now(timezone.utc),
            }
        )
    except HTTPException:
        raise
    except PyMongoError as exc:
        raise HTTPException(
            status_code=503,
            detail="Could not save the payment.",
        ) from exc
    except (BadRequestError, GatewayError, ServerError) as exc:
        raise HTTPException(
            status_code=502,
            detail="Could not create a payment.",
        ) from exc

    return OrderCheckout(
        order_id=order_id,
        plan_id=plan.id,
        amount=plan.amount,
        currency=plan.currency,
        account=account_response(account),
    )


@router.post("/verify")
def verify_order_payment(
    request: PaymentVerification,
    user: CurrentUser,
) -> BillingAccount:
    mapping = get_order_mapping(request.razorpay_order_id, user["uid"])
    plan = get_plan(mapping["plan_id"])
    if mapping.get("amount") != plan.amount or mapping.get("currency") != plan.currency:
        raise HTTPException(status_code=400, detail="Payment does not match the selected plan.")
    key_secret = os.getenv("RAZORPAY_KEY_SECRET")
    if not key_secret:
        raise HTTPException(status_code=503, detail="Billing is not configured.")

    client = get_razorpay_client()
    try:
        client.utility.verify_signature(
            f"{request.razorpay_order_id}|{request.razorpay_payment_id}",
            request.razorpay_signature,
            key_secret,
        )
    except (BadRequestError, GatewayError, ServerError, SignatureVerificationError) as exc:
        raise HTTPException(
            status_code=400,
            detail="Payment verification failed. Use the matching Razorpay Test key secret and try a new checkout.",
        ) from exc

    verify_provider_payment(
        client,
        request.razorpay_order_id,
        request.razorpay_payment_id,
        plan,
    )
    return grant_verified_payment(
        user["uid"],
        plan,
        request.razorpay_order_id,
        request.razorpay_payment_id,
        f"checkout:{request.razorpay_payment_id}",
    )


@router.post("/webhook")
async def razorpay_webhook(request: Request) -> dict[str, bool]:
    body = await request.body()
    signature = request.headers.get("x-razorpay-signature")
    event_id = request.headers.get("x-razorpay-event-id")
    webhook_secret = os.getenv("RAZORPAY_WEBHOOK_SECRET")

    if not signature or not event_id or not webhook_secret:
        raise HTTPException(status_code=400, detail="Invalid webhook request.")

    expected = hmac.new(
        webhook_secret.encode(),
        body,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=400, detail="Invalid webhook signature.")

    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid webhook payload.") from exc

    event_name = payload.get("event")
    if event_name not in PAYMENT_EVENTS:
        return {"received": True}

    payment = payload.get("payload", {}).get("payment", {}).get("entity", {})
    order_id = payment.get("order_id")
    payment_id = payment.get("id")
    if not order_id or not payment_id:
        return {"received": True}

    try:
        mapping = orders.find_one({"_id": order_id})
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="Could not load subscription.") from exc
    if mapping is None:
        return {"received": True}

    plan = get_plan(mapping["plan_id"])
    if mapping.get("amount") != plan.amount or mapping.get("currency") != plan.currency:
        return {"received": True}
    verify_provider_payment(
        get_razorpay_client(),
        order_id,
        payment_id,
        plan,
    )
    grant_verified_payment(
        mapping["user_id"],
        plan,
        order_id,
        payment_id,
        event_id,
    )
    return {"received": True}
