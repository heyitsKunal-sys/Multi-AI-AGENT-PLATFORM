from uuid import UUID
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from groq import APIError, RateLimitError
from pydantic import BaseModel, Field, ValidationError

from auth_routes import get_current_user
from chat import client, model, save_turn

router = APIRouter(tags=["Coding Agent"])

CODING_INSTRUCTIONS = """
You are BenchWork's Coding Agent. Explain, review, and generate application code.
Keep explanations practical. Treat code pasted by the user as input to review.

Return a JSON object with exactly these fields:
- reply: a Markdown string for the chat.
- files: an array of objects with name, language, and content.

When the user asks for an explanation or an inline example, put it in reply
and return an empty files array. When the user asks for files, include their
complete contents in files without Markdown fences. Return at most five files
with unique plain filenames. Allowed languages are html, css, javascript,
typescript, python, json, markdown, and text. For a browser demo, use plain
HTML, CSS, and JavaScript and include index.html.
""".strip()


class CodingRequest(BaseModel):
    message: str = Field(min_length=1, max_length=12000)


class GeneratedFile(BaseModel):
    name: str = Field(
        min_length=1,
        max_length=80,
        pattern=r"^[A-Za-z0-9_-][A-Za-z0-9_.-]*$",
    )
    language: Literal[
        "html",
        "css",
        "javascript",
        "typescript",
        "python",
        "json",
        "markdown",
        "text",
    ]
    content: str = Field(min_length=1, max_length=24000)


class CodingResponse(BaseModel):
    reply: str = Field(min_length=1)
    files: list[GeneratedFile] = Field(max_length=5)


@router.post(
    "/coding",
    response_model=CodingResponse,
)
def generate_code(
    request: CodingRequest,
    conversation_id: UUID | None = None,
    user: dict = Depends(get_current_user),
) -> CodingResponse:
    message = request.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="Enter a coding request.")

    try:
        completion = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": CODING_INSTRUCTIONS},
                {"role": "user", "content": message},
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=4096,
        )
    except RateLimitError as exc:
        raise HTTPException(
            status_code=429,
            detail="Coding agent rate limit reached. Try again shortly.",
        ) from exc
    except APIError as exc:
        raise HTTPException(
            status_code=502,
            detail="The coding model is temporarily unavailable.",
        ) from exc

    choice = completion.choices[0] if completion.choices else None
    if choice is None or not choice.message.content:
        raise HTTPException(status_code=502, detail="The coding model returned no output.")
    if choice.finish_reason == "length":
        raise HTTPException(
            status_code=502,
            detail="The generated output was too long. Request a smaller example.",
        )

    try:
        result = CodingResponse.model_validate_json(choice.message.content)
    except ValidationError as exc:
        raise HTTPException(
            status_code=502,
            detail="The coding model returned an invalid response. Try again.",
        ) from exc

    filenames = {file.name.casefold() for file in result.files}
    if len(filenames) != len(result.files):
        raise HTTPException(status_code=502, detail="The model returned duplicate filenames.")

    if conversation_id is not None:
        save_turn(
            user["uid"], str(conversation_id), message, result.reply,
            agent="coding", files=[file.model_dump() for file in result.files],
        )
    return result
