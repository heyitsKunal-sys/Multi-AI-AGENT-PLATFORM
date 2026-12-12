import os
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("GROQ_API_KEY", "test-key")
os.environ.setdefault("GROQ_MODEL", "test-model")
os.environ.setdefault("MONGODB_URI", "mongodb://localhost:27017")
os.environ.setdefault("MONGODB_DB", "test")
os.environ.setdefault("RAZORPAY_KEY_ID", "rzp_test_placeholder")
os.environ.setdefault("RAZORPAY_KEY_SECRET", "test-secret")
os.environ.setdefault("RAZORPAY_WEBHOOK_SECRET", "test-webhook-secret")

with patch("firebase_admin.initialize_app", return_value=object()):
    import billing_routes


class StatefulAccounts:
    def __init__(self, account=None):
        self.data = {} if account is None else {account["_id"]: deepcopy(account)}

    def find_one_and_update(self, query, update, **_kwargs):
        _ = _kwargs
        user_id = query["_id"]
        if user_id not in self.data:
            self.data[user_id] = deepcopy(update["$setOnInsert"])
        return deepcopy(self.data[user_id])

    def update_one(self, query, update):
        account = self.data.get(query["_id"])
        if account is None or account.get("free_granted") is True:
            return SimpleNamespace(modified_count=0)
        account["credits"] += update["$inc"]["credits"]
        account["free_granted"] = update["$set"]["free_granted"]
        return SimpleNamespace(modified_count=1)

    def find_one(self, query):
        account = self.data.get(query["_id"])
        return deepcopy(account) if account else None


class BillingTests(TestCase):
    def test_subscription_amount_and_credits_are_server_authoritative(self):
        def create_order(payload):
            _ = payload
            return {
                "id": "sub_test",
                "status": "created",
            }

        client = SimpleNamespace(
            plan=SimpleNamespace(
                fetch=lambda plan_id: {
                    "id": plan_id,
                    "item": {
                        "amount": 49900,
                        "currency": "INR",
                    },
                }
            ),
            order=SimpleNamespace(
                create=create_order,
            ),
        )

        with (
            patch.object(
                billing_routes,
                "ensure_account",
                return_value={
                    "plan_id": "free",
                    "credits": 1000,
                },
            ),
            patch.object(
                billing_routes,
                "get_razorpay_client",
                return_value=client,
            ),
            patch.object(billing_routes.orders, "insert_one") as insert,
        ):
            checkout =             billing_routes.create_order(
                billing_routes.PlanRequest(plan_id="pro"),
                {"uid": "user-1"},
            )

        self.assertEqual(checkout.amount, 49900)
        self.assertEqual(checkout.currency, "INR")
        self.assertEqual(checkout.plan_id, "pro")
        self.assertEqual(insert.call_args.args[0]["amount"], 49900)
        self.assertEqual(insert.call_args.args[0]["user_id"], "user-1")

    def test_invalid_checkout_signature_does_not_verify_or_grant(self):
        client = SimpleNamespace(
            utility=SimpleNamespace(
                verify_signature=lambda *args: (
                    args,
                    (_ for _ in ()).throw(
                        billing_routes.SignatureVerificationError(
                            "invalid signature"
                        )
                    ),
                )
            )
        )
        with (
            patch.object(
                billing_routes,
                "get_order_mapping",
                return_value={
                    "plan_id": "pro",
                    "user_id": "user-1",
                },
            ),
            patch.object(
                billing_routes,
                "get_razorpay_client",
                return_value=client,
            ),
            patch.object(billing_routes, "grant_verified_payment") as grant,
        ):
            with self.assertRaises(HTTPException) as raised:
                billing_routes.verify_order_payment(
                    billing_routes.PaymentVerification(
                        razorpay_payment_id="pay_test",
                        razorpay_order_id="order_test",
                        razorpay_signature="invalid",
                    ),
                    {"uid": "user-1"},
                )

        self.assertEqual(raised.exception.status_code, 400)
        grant.assert_not_called()

    def test_subscription_mapping_is_scoped_to_user(self):
        with patch.object(
            billing_routes.orders,
            "find_one",
            return_value=None,
        ):
            with self.assertRaises(HTTPException) as raised:
                billing_routes.get_order_mapping("order_test", "user-2")

        self.assertEqual(raised.exception.status_code, 404)

    def test_free_credit_is_granted_once_and_does_not_downgrade_paid_plan(self):
        accounts = StatefulAccounts(
            {
                "_id": "user-1",
                "plan_id": "pro",
                "credits": 500,
                "free_granted": False,
                "granted_events": [],
            }
        )

        with patch.object(billing_routes, "accounts", accounts):
            first = billing_routes.ensure_account("user-1")
            second = billing_routes.ensure_account("user-1")

        self.assertEqual(first["credits"], 1500)
        self.assertEqual(second["credits"], 1500)
        self.assertEqual(second["plan_id"], "pro")

    def test_duplicate_payment_replay_grants_once(self):
        account = {
            "_id": "user-1",
            "plan_id": "free",
            "credits": 1000,
            "free_granted": True,
            "granted_events": [],
        }

        def update_account(_query, update):
            _ = _query
            grant_key = update[0]["$set"]["granted_events"]["$concatArrays"][1][0]
            if grant_key in account["granted_events"]:
                return SimpleNamespace(modified_count=0)
            account["granted_events"].append(grant_key)
            account["credits"] += update[0]["$set"]["credits"]["$add"][1]
            account["plan_id"] = "pro"
            return SimpleNamespace(modified_count=1)

        def find_account(query):
            _ = query
            return deepcopy(account)

        with (
            patch.object(
                billing_routes.accounts,
                "update_one",
                side_effect=update_account,
            ),
            patch.object(
                billing_routes.accounts,
                "find_one",
                side_effect=find_account,
            ),
            patch.object(billing_routes.events, "update_one") as event_update,
        ):
            first = billing_routes.grant_verified_payment(
                "user-1",
                billing_routes.PLAN_CATALOG["pro"],
                "order_test",
                "pay_test",
                "checkout:pay_test",
            )
            second = billing_routes.grant_verified_payment(
                "user-1",
                billing_routes.PLAN_CATALOG["pro"],
                "order_test",
                "pay_test",
                "checkout:pay_test",
            )

        self.assertEqual(first.credits, 21000)
        self.assertEqual(second.credits, 21000)
        self.assertEqual(second.plan_id, "pro")
        self.assertEqual(event_update.call_count, 2)
        self.assertTrue(event_update.call_args_list[0].args[1]["$setOnInsert"]["granted"])
        self.assertFalse(event_update.call_args_list[1].args[1]["$setOnInsert"]["granted"])
