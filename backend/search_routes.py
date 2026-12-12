import hashlib
import json
import os
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, HttpUrl, ValidationError
from redis import Redis
from redis.exceptions import RedisError

from auth_routes import get_current_user
from chat import save_turn

router = APIRouter(tags=["Search Agent"])

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
SEARCH_CACHE_TTL_SECONDS = 300

redis_url = os.getenv("REDIS_URL")
redis_host = os.getenv("REDIS_HOST")
redis_port = os.getenv("REDIS_PORT", "6379")
if redis_url is None and redis_host:
    redis_url = f"redis://{redis_host}:{redis_port}/0"
search_cache = (
    Redis.from_url(
        redis_url,
        decode_responses=True,
        socket_connect_timeout=1.0,
        socket_timeout=1.0,
    )
    if redis_url
    else None
)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=400)
    include_images: bool = False


class SearchSource(BaseModel):
    title: str
    url: HttpUrl
    content: str


class SearchResponse(BaseModel):
    answer: str | None = None
    results: list[SearchSource]
    images: list[HttpUrl] = Field(default_factory=list)


def fetch_tavily_results(query: str, include_images: bool) -> SearchResponse:
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        raise HTTPException(status_code=503, detail="Search is not configured.")

    try:
        response = httpx.post(
            TAVILY_SEARCH_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "query": query,
                "search_depth": "basic",
                "max_results": 5,
                "include_answer": True,
                "include_images": include_images,
            },
            timeout=15.0,
        )
        response.raise_for_status()
        return SearchResponse.model_validate(response.json())
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="Search timed out.") from exc
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 429:
            raise HTTPException(
                status_code=429,
                detail="Search rate limit reached. Try again shortly.",
            ) from exc
        raise HTTPException(
            status_code=502,
            detail="The search provider rejected the request.",
        ) from exc
    except (httpx.RequestError, ValueError) as exc:
        raise HTTPException(
            status_code=502,
            detail="Could not load search results.",
        ) from exc


def cached_search(
    request: SearchRequest, response: Response, user_id: str, query: str,
) -> SearchResponse:
    if search_cache is None:
        response.headers["X-Cache"] = "BYPASS"
        return fetch_tavily_results(query, request.include_images)

    cache_input = json.dumps([user_id, query, request.include_images])
    digest = hashlib.sha256(cache_input.encode("utf-8")).hexdigest()
    cache_key = f"benchwork:search:v1:{digest}"

    try:
        cached_json = search_cache.get(cache_key)
    except RedisError:
        response.headers["X-Cache"] = "BYPASS"
        return fetch_tavily_results(query, request.include_images)

    if cached_json is not None:
        try:
            cached_result = SearchResponse.model_validate_json(cached_json)
        except ValidationError:
            pass
        else:
            response.headers["X-Cache"] = "HIT"
            return cached_result

    result = fetch_tavily_results(query, request.include_images)

    try:
        search_cache.set(
            cache_key,
            result.model_dump_json(),
            ex=SEARCH_CACHE_TTL_SECONDS,
        )
    except RedisError:
        response.headers["X-Cache"] = "BYPASS"
    else:
        response.headers["X-Cache"] = "MISS"

    return result

@router.post("/search", response_model=SearchResponse)
def search_web(
    request: SearchRequest,
    response: Response,
    conversation_id: UUID | None = None,
    user: dict = Depends(get_current_user),
) -> SearchResponse:
    query = request.query.strip()
    if not query:
        raise HTTPException(status_code=422, detail="Enter a search query.")

    result = cached_search(request, response, user["uid"], query)
    if conversation_id is not None:
        save_turn(
            user["uid"], str(conversation_id), query,
            result.answer or "Here are the most relevant results.",
            agent="search", images=[str(url) for url in result.images],
            sources=[source.model_dump(mode="json") for source in result.results],
        )
    return result
