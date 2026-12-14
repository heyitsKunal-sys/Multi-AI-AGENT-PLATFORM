import json
import os
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

import httpx
from fastapi import HTTPException
from groq import APIError, RateLimitError
from pptx import Presentation

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("GROQ_API_KEY", "test-key")
os.environ.setdefault("GROQ_MODEL", "test-model")
os.environ.setdefault("MONGODB_URI", "mongodb://localhost:27017")
os.environ.setdefault("MONGODB_DB", "test")
os.environ.setdefault("DOCUMENT_SERVICE_API_KEY", "test-document-key")

with patch("firebase_admin.initialize_app", return_value=object()):
    import auto_routes
    import document_routes
    import ppt_routes


def completion(content: str):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


def rate_limit_error() -> RateLimitError:
    request = httpx.Request("POST", "https://api.groq.com/chat/completions")
    response = httpx.Response(429, request=request)
    return RateLimitError("rate limited", response=response, body=None)


def api_error() -> APIError:
    request = httpx.Request("POST", "https://api.groq.com/chat/completions")
    return APIError("provider failed", request=request, body=None)


class PdfGroqTests(TestCase):
    def test_index_allows_document_service_warmup_and_processing(self):
        document_id = UUID("11111111-1111-1111-1111-111111111111")
        upload = document_routes.UploadFile(BytesIO(b"%PDF-"), filename="guide.pdf")
        health = httpx.Response(
            200,
            json={"status": "ok"},
            request=httpx.Request("GET", "https://docs.example/health"),
        )
        indexed = httpx.Response(
            201, json={"document_id": str(document_id), "page_count": 1}
        )

        with (
            patch.object(document_routes.httpx, "get", return_value=health) as get,
            patch.object(document_routes.httpx, "post", return_value=indexed) as post,
            patch.object(document_routes.saved_documents, "insert_one") as insert,
        ):
            result = document_routes.index_document(upload, {"uid": "user-1"})

        self.assertEqual(get.call_args.kwargs["timeout"].read, 65.0)
        self.assertEqual(get.call_args.kwargs["timeout"].connect, 5.0)
        self.assertEqual(post.call_args.kwargs["timeout"], 120.0)
        self.assertEqual(result.document_id, document_id)
        self.assertEqual(insert.call_args.args[0]["user_id"], "user-1")

    def test_index_timeout_is_logged_and_does_not_save_document(self):
        upload = document_routes.UploadFile(BytesIO(b"%PDF-"), filename="guide.pdf")
        with (
            patch.object(document_routes, "verify_document_service"),
            patch.object(document_routes.httpx, "post", side_effect=httpx.ReadTimeout("")),
            patch.object(document_routes.saved_documents, "insert_one") as insert,
            self.assertLogs(document_routes.logger, level="WARNING") as logs,
            self.assertRaises(HTTPException) as raised,
        ):
            document_routes.index_document(upload, {"uid": "user-1"})

        self.assertEqual(raised.exception.status_code, 504)
        self.assertIn("index: ReadTimeout", logs.output[0])
        insert.assert_not_called()

    def test_document_service_calls_include_auth_and_owner(self):
        response = SimpleNamespace(
            status_code=200,
            content=b'{"document_id":"11111111-1111-1111-1111-111111111111","page_count":1}',
        )
        with patch.object(document_routes.httpx, "post", return_value=response) as post:
            document_routes.call_document_service(
                "index",
                expected_status=200,
                files={"file": ("guide.pdf", b"%PDF-", "application/pdf")},
                data={"user_id": "user-1"},
            )

        request_options = post.call_args.kwargs
        self.assertEqual(
            request_options["headers"]["X-BenchWork-Document-Key"],
            "test-document-key",
        )
        self.assertEqual(request_options["data"]["user_id"], "user-1")

    def test_answer_citations_and_saved_turn_persistence(self):
        retrieval = document_routes.PdfRetrieval(
            question="What is the topic?",
            matches=[
                document_routes.ExtractedPage(page_number=2, text="The topic is testing.")
            ],
        )
        with (
            patch.object(
                document_routes.saved_documents,
                "find_one",
                return_value={"filename": "guide.pdf"},
            ),
            patch.object(
                document_routes,
                "call_document_service",
                return_value=retrieval.model_dump_json().encode(),
            ),
            patch.object(
                document_routes.client.chat.completions,
                "create",
                return_value=completion("The topic is testing. [Page 2]"),
            ),
            patch.object(document_routes, "save_turn") as save_turn,
        ):
            answer = document_routes.ask_saved_document(
                UUID("11111111-1111-1111-1111-111111111111"),
                document_routes.DocumentQuestion(question="What is the topic?"),
                {"uid": "user-1"},
                UUID("22222222-2222-2222-2222-222222222222"),
            )

        self.assertEqual(answer.sources[0].page_number, 2)
        self.assertIn("[Page 2]", answer.answer)
        save_turn.assert_called_once()
        self.assertEqual(save_turn.call_args.kwargs["agent"], "pdf")

    def test_rate_limit_returns_429_without_persistence(self):
        retrieval = document_routes.PdfRetrieval(
            question="question",
            matches=[document_routes.ExtractedPage(page_number=1, text="passage")],
        )

        with (
            patch.object(
                document_routes.saved_documents,
                "find_one",
                return_value={"filename": "guide.pdf"},
            ),
            patch.object(
                document_routes,
                "call_document_service",
                return_value=retrieval.model_dump_json().encode(),
            ),
            patch.object(
                document_routes.client.chat.completions,
                "create",
                side_effect=rate_limit_error(),
            ),
            patch.object(document_routes, "save_turn") as save_turn,
        ):
            with self.assertRaises(HTTPException) as raised:
                document_routes.ask_saved_document(
                    UUID("11111111-1111-1111-1111-111111111111"),
                    document_routes.DocumentQuestion(question="question"),
                    {"uid": "user-1"},
                    UUID("22222222-2222-2222-2222-222222222222"),
                )

        self.assertEqual(raised.exception.status_code, 429)
        save_turn.assert_not_called()


class PresentationGroqTests(TestCase):
    def setUp(self):
        self.request = ppt_routes.PresentationRequest(topic="Testing", slide_count=3)
        self.outline = {
            "slides": [
                {
                    "title": f"Slide {index}",
                    "bullets": ["First point", "Second point"],
                    "speaker_notes": f"Notes {index}",
                }
                for index in range(1, 4)
            ]
        }

    def test_generation_uses_requested_slide_count_and_provider_header(self):
        with (
            patch.object(
                ppt_routes.client.chat.completions,
                "create",
                return_value=completion(json.dumps(self.outline)),
            ) as create,
            patch.object(ppt_routes, "save_turn") as save_turn,
        ):
            response = ppt_routes.generate_presentation(
                self.request,
                {"uid": "user-1"},
                UUID("33333333-3333-3333-3333-333333333333"),
            )

        presentation = Presentation(BytesIO(response.body))
        self.assertEqual(len(presentation.slides), 3)
        self.assertEqual(response.headers["X-Presentation-Provider"], "groq")
        save_turn.assert_called_once()

        request_options = create.call_args.kwargs
        schema = request_options["response_format"]["json_schema"]["schema"]
        self.assertFalse(schema["additionalProperties"])
        self.assertFalse(schema["$defs"]["SlideContent"]["additionalProperties"])

    def test_saved_presentation_is_owner_scoped(self):
        presentation_id = UUID("44444444-4444-4444-4444-444444444444")
        content = ppt_routes.build_powerpoint(
            ppt_routes.PresentationOutline.model_validate(self.outline)
        )

        with patch.object(
            ppt_routes.chat_turns,
            "find_one",
            return_value={"presentation_bytes": content},
        ) as find_one:
            response = ppt_routes.download_presentation(
                presentation_id, {"uid": "user-1"}
            )

        self.assertEqual(response.body, content)
        find_one.assert_called_once()
        self.assertEqual(
            find_one.call_args.args[0]["user_id"],
            "user-1",
        )

    def test_rate_limit_returns_429_without_persistence(self):
        with (
            patch.object(
                ppt_routes.client.chat.completions,
                "create",
                side_effect=rate_limit_error(),
            ),
            patch.object(ppt_routes, "save_turn") as save_turn,
        ):
            with self.assertRaises(HTTPException) as raised:
                ppt_routes.generate_presentation(
                    self.request,
                    {"uid": "user-1"},
                    UUID("33333333-3333-3333-3333-333333333333"),
                )

        self.assertEqual(raised.exception.status_code, 429)
        save_turn.assert_not_called()

    def test_provider_failure_does_not_persist(self):
        with (
            patch.object(
                ppt_routes.client.chat.completions,
                "create",
                side_effect=api_error(),
            ),
            patch.object(ppt_routes, "save_turn") as save_turn,
        ):
            with self.assertRaises(HTTPException) as raised:
                ppt_routes.generate_presentation(
                    self.request,
                    {"uid": "user-1"},
                    UUID("33333333-3333-3333-3333-333333333333"),
                )

        self.assertEqual(raised.exception.status_code, 502)
        save_turn.assert_not_called()

    def test_invalid_output_does_not_persist(self):
        with (
            patch.object(
                ppt_routes.client.chat.completions,
                "create",
                return_value=completion("{not valid json"),
            ),
            patch.object(ppt_routes, "save_turn") as save_turn,
        ):
            with self.assertRaises(HTTPException) as raised:
                ppt_routes.generate_presentation(
                    self.request,
                    {"uid": "user-1"},
                    UUID("33333333-3333-3333-3333-333333333333"),
                )

        self.assertEqual(raised.exception.status_code, 502)
        save_turn.assert_not_called()


class AutoRoutingTests(TestCase):
    def test_pdf_route_requires_attachment_when_missing(self):
        with patch.object(
            auto_routes.client.chat.completions,
            "create",
            return_value=completion('{"agent":"pdf"}'),
        ):
            response = auto_routes.route_request(
                auto_routes.AutoRouteRequest(
                    message="Summarize the attached document",
                    has_pdf=False,
                )
            )

        self.assertEqual(response.agent, "pdf")
        self.assertTrue(response.requires_pdf)

    def test_invalid_routing_output_returns_502(self):
        with patch.object(
            auto_routes.client.chat.completions,
            "create",
            return_value=completion('{"agent":"unknown"}'),
        ):
            with self.assertRaises(HTTPException) as raised:
                auto_routes.route_request(
                    auto_routes.AutoRouteRequest(message="Do something")
                )

        self.assertEqual(raised.exception.status_code, 502)
