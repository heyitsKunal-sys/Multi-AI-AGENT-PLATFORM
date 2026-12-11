import hashlib
import json
import os

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, HttpUrl, ValidationError
from redis import Redis
from redis.exceptions import RedisError

from auth_routes import get_current_user

router = APIRouter(tags=["Search Agent"])

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
SEARCH_CACHE_TTL_SECONDS = 300

redis_url = os.getenv("REDIS_URL")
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


@router.post("/search", response_model=SearchResponse)
def search_web(
    request: SearchRequest,
    response: Response,
    user: dict = Depends(get_current_user),
) -> SearchResponse:
    query = request.query.strip()
    if not query:
        raise HTTPException(status_code=422, detail="Enter a search query.")

    if search_cache is None:
        response.headers["X-Cache"] = "BYPASS"
        return fetch_tavily_results(query, request.include_images)

    cache_input = json.dumps([user["uid"], query, request.include_images])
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