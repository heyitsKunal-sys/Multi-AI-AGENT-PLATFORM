import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated

import razorpay
from razorpay.errors import BadRequestError, GatewayError, ServerError
from fastapi import APIRouter, Depends, HTTPException, Request
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError
from pydantic import BaseModel

from auth_routes import get_current_user
from db import database

router = APIRouter(prefix="/billing", tags=["Billing"])
accounts = database["billing_accounts"]
subscriptions = database["billing_subscriptions"]
events = database["billing_events"]

PLAN_ORDER = {"free": 0, "pro": 1, "business": 2}
SUBSCRIPTION_EVENTS = {
    "subscription.authenticated",
    "subscription.charged",
}


@dataclass(frozen=True)
class Plan:
    id: str
    name: str
    amount: int
    currency: str
    credits: int
    razorpay_plan_id: str | None


PLAN_CATALOG = {
    "free": Plan("free", "Free", 0, "INR", 1000, None),
    "pro": Plan(
        "pro",
        "Pro",
        49900,
        "INR",
        20000,
        os.getenv("RAZORPAY_PRO_PLAN_ID"),
    ),
    "business": Plan(
        "business",
        "Business",
        199900,
        "INR",
        100000,
        os.getenv("RAZORPAY_BUSINESS_PLAN_ID"),
    ),
}


class PlanRequest(BaseModel):
    plan_id: str


class PaymentVerification(BaseModel):
    razorpay_payment_id: str
    razorpay_subscription_id: str
    razorpay_signature: str


class BillingAccount(BaseModel):
    plan_id: str
    credits: int


class SubscriptionCheckout(BaseModel):
    key_id: str
    subscription_id: str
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
    subscription_id: str,
    payment_id: str,
    plan: Plan,
) -> None:
    try:
        subscription = client.subscription.fetch(subscription_id)
        payment = client.payment.fetch(payment_id)
    except (BadRequestError, GatewayError, ServerError) as exc:
        raise HTTPException(
            status_code=502,
            detail="Could not verify the payment with the provider.",
        ) from exc

    subscription_plan_id = subscription.get("plan_id")
    payment_subscription_id = payment.get("subscription_id")
    if (
        subscription_plan_id != plan.razorpay_plan_id
        or payment_subscription_id not in {None, subscription_id}
        or subscription.get("status") not in {"authenticated", "active"}
        or payment.get("status") != "captured"
        or payment.get("amount") != plan.amount
        or payment.get("currency") != plan.currency
    ):
        raise HTTPException(status_code=400, detail="Payment does not match the selected plan.")


def grant_verified_payment(
    user_id: str,
    plan: Plan,
    subscription_id: str,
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
                    "subscription_id": subscription_id,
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


def get_subscription_mapping(subscription_id: str, user_id: str) -> dict:
    try:
        mapping = subscriptions.find_one(
            {"_id": subscription_id, "user_id": user_id},
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="Could not load subscription.") from exc

    if mapping is None:
        raise HTTPException(status_code=404, detail="Subscription not found.")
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


@router.post("/subscription")
def create_subscription(
    request: PlanRequest,
    user: CurrentUser,
) -> BillingAccount | SubscriptionCheckout:
    plan = get_plan(request.plan_id)
    account = ensure_account(user["uid"])

    if plan.id == "free":
        return account_response(account)
    if not plan.razorpay_plan_id:
        raise HTTPException(status_code=503, detail="This plan is not configured.")

    client = get_razorpay_client()
    try:
        provider_plan = client.plan.fetch(plan.razorpay_plan_id)
        if (
            provider_plan.get("amount") != plan.amount
            or provider_plan.get("currency") != plan.currency
        ):
            raise HTTPException(
                status_code=503,
                detail="The configured billing plan does not match.",
            )

        subscription_record = client.subscription.create(
            {
                "plan_id": plan.razorpay_plan_id,
                "total_count": 120,
                "quantity": 1,
                "customer_notify": False,
                "notes": {
                    "benchwork_user_id": user["uid"],
                    "benchwork_plan_id": plan.id,
                },
            }
        )
        subscription_id = subscription_record["id"]
        subscriptions.insert_one(
            {
                "_id": subscription_id,
                "user_id": user["uid"],
                "plan_id": plan.id,
                "amount": plan.amount,
                "currency": plan.currency,
                "status": subscription_record.get("status", "created"),
                "created_at": datetime.now(timezone.utc),
            }
        )
    except HTTPException:
        raise
    except PyMongoError as exc:
        raise HTTPException(
            status_code=503,
            detail="Could not save the subscription.",
        ) from exc
    except (BadRequestError, GatewayError, ServerError) as exc:
        raise HTTPException(
            status_code=502,
            detail="Could not create a subscription.",
        ) from exc

    return SubscriptionCheckout(
        key_id=os.environ["RAZORPAY_KEY_ID"],
        subscription_id=subscription_id,
        plan_id=plan.id,
        amount=plan.amount,
        currency=plan.currency,
        account=account_response(account),
    )


@router.post("/verify")
def verify_subscription_payment(
    request: PaymentVerification,
    user: CurrentUser,
) -> BillingAccount:
    mapping = get_subscription_mapping(request.razorpay_subscription_id, user["uid"])
    plan = get_plan(mapping["plan_id"])
    if mapping.get("amount") != plan.amount or mapping.get("currency") != plan.currency:
        raise HTTPException(status_code=400, detail="Subscription does not match the selected plan.")
    key_secret = os.getenv("RAZORPAY_KEY_SECRET")
    if not key_secret:
        raise HTTPException(status_code=503, detail="Billing is not configured.")

    expected = hmac.new(
        key_secret.encode(),
        f"{request.razorpay_payment_id}|{request.razorpay_subscription_id}".encode(),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, request.razorpay_signature):
        raise HTTPException(status_code=400, detail="Invalid payment verification.")

    verify_provider_payment(
        get_razorpay_client(),
        request.razorpay_subscription_id,
        request.razorpay_payment_id,
        plan,
    )
    return grant_verified_payment(
        user["uid"],
        plan,
        request.razorpay_subscription_id,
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
    if event_name not in SUBSCRIPTION_EVENTS:
        return {"received": True}

    subscription = payload.get("payload", {}).get("subscription", {}).get("entity", {})
    payment = payload.get("payload", {}).get("payment", {}).get("entity", {})
    subscription_id = subscription.get("id")
    payment_id = payment.get("id")
    if not subscription_id or not payment_id:
        return {"received": True}

    try:
        mapping = subscriptions.find_one({"_id": subscription_id})
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="Could not load subscription.") from exc
    if mapping is None:
        return {"received": True}

    plan = get_plan(mapping["plan_id"])
    if mapping.get("amount") != plan.amount or mapping.get("currency") != plan.currency:
        return {"received": True}
    verify_provider_payment(
        get_razorpay_client(),
        subscription_id,
        payment_id,
        plan,
    )
    grant_verified_payment(
        mapping["user_id"],
        plan,
        subscription_id,
        payment_id,
        event_id,
    )
    return {"received": True}
