import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from fastapi import HTTPException

DOCUMENT_SERVICE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DOCUMENT_SERVICE_DIR))

os.environ.setdefault("DOCUMENT_STORAGE", "atlas")
os.environ.setdefault("MONGODB_URI", "mongodb://localhost:27017")
os.environ.setdefault("MONGODB_DB", "test")
os.environ.setdefault("DOCUMENT_SERVICE_API_KEY", "test-document-key")

import main


class FakeCollection:
    def __init__(self):
        self.indexes = []
        self.index_definitions = []
        self.records = []
        self.pipeline = None

    def list_search_indexes(self):
        return self.indexes

    def create_search_index(self, definition):
        self.index_definitions.append(definition)
        self.indexes.append({"name": definition["name"], "queryable": False})
        return definition["name"]

    def insert_many(self, records, ordered):
        del ordered
        self.records.extend(records)
        return SimpleNamespace(inserted_ids=[record["_id"] for record in records])

    def delete_many(self, query):
        self.records = [
            record for record in self.records
            if record["document_id"] != query["document_id"]
        ]

    def aggregate(self, pipeline):
        self.pipeline = pipeline
        return [
            {"page_number": 2, "text": "Persisted passage."},
        ]


class FakeDatabase:
    def __init__(self):
        self.collections = set()

    def list_collection_names(self):
        return list(self.collections)

    def create_collection(self, name):
        self.collections.add(name)


class DocumentServiceTests(TestCase):
    def test_document_service_key_is_required(self):
        with self.assertRaises(HTTPException) as raised:
            main.require_document_service_key("wrong-key")

        self.assertEqual(raised.exception.status_code, 401)

    def test_vector_index_definition_uses_384_dimensions_and_owner_filters(self):
        collection = FakeCollection()
        database = FakeDatabase()
        with (
            patch.object(main, "document_chunks", collection),
            patch.object(main, "mongodb_database", database),
        ):
            main.ensure_atlas_vector_index()

        definition = collection.indexes[0]
        self.assertEqual(definition["name"], main.VECTOR_INDEX_NAME)
        self.assertEqual(collection.index_definitions[0]["type"], "vectorSearch")
        index_definition = collection.index_definitions[0]["definition"]["fields"]
        vector_field = next(field for field in index_definition if field["type"] == "vector")
        self.assertEqual(vector_field["numDimensions"], 384)
        self.assertEqual(
            {field["path"] for field in index_definition if field["type"] == "filter"},
            {"document_id", "user_id"},
        )

        with (
            patch.object(main, "document_chunks", collection),
            patch.object(main, "mongodb_database", database),
        ):
            main.ensure_atlas_vector_index()

        self.assertEqual(len(collection.indexes), 1)

    def test_atlas_index_stores_document_and_user_ownership(self):
        collection = FakeCollection()
        vectors = [[0.1] * main.EMBEDDING_DIMENSIONS]
        with (
            patch.object(main, "document_chunks", collection),
            patch.object(main, "embed_texts", return_value=vectors),
        ):
            main.index_pages_atlas(
                UUID("11111111-1111-1111-1111-111111111111"),
                "user-1",
                [main.ExtractedPage(page_number=2, text="Persisted passage.")],
            )

        self.assertEqual(collection.records[0]["document_id"], "11111111-1111-1111-1111-111111111111")
        self.assertEqual(collection.records[0]["user_id"], "user-1")
        self.assertEqual(len(collection.records[0]["embedding"]), 384)
        self.assertIsInstance(collection.records[0]["embedding"][0], float)

    def test_atlas_retrieval_filters_document_and_user(self):
        collection = FakeCollection()
        vectors = [[0.1] * main.EMBEDDING_DIMENSIONS]
        with (
            patch.object(main, "document_chunks", collection),
            patch.object(main, "embed_texts", return_value=vectors),
        ):
            result = main.query_atlas_passages(
                UUID("11111111-1111-1111-1111-111111111111"),
                "user-1",
                "Find the passage.",
            )

        vector_filter = collection.pipeline[0]["$vectorSearch"]["filter"]
        self.assertEqual(
            vector_filter["document_id"],
            {"$eq": "11111111-1111-1111-1111-111111111111"},
        )
        self.assertEqual(vector_filter["user_id"], {"$eq": "user-1"})
        self.assertEqual(result.matches[0].page_number, 2)
