import os
from io import BytesIO
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, Field, StringConstraints, ValidationError
from pptx import Presentation
from pptx.util import Inches, Pt

from auth_routes import get_current_user

router = APIRouter(tags=["PPT Agent"])

PPTX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.presentationml.presentation"
)

SlideTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
SlideBullet = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=140)]


class PresentationRequest(BaseModel):
    topic: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    slide_count: int = Field(default=5, ge=2, le=10)


class SlideContent(BaseModel):
    title: SlideTitle
    bullets: list[SlideBullet] = Field(min_length=2, max_length=4)
    speaker_notes: str = Field(max_length=500)


class PresentationOutline(BaseModel):
    slides: list[SlideContent]


def build_powerpoint(outline: PresentationOutline) -> bytes:
    presentation = Presentation()
    presentation.slide_width = Inches(13.333)
    presentation.slide_height = Inches(7.5)

    for content in outline.slides:
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide.shapes.title.text = content.title

        body = slide.placeholders[1].text_frame
        body.word_wrap = True

        for index, bullet in enumerate(content.bullets):
            paragraph = body.paragraphs[0] if index == 0 else body.add_paragraph()
            paragraph.text = bullet
            paragraph.level = 0
            paragraph.font.size = Pt(24)
            paragraph.space_after = Pt(12)

        notes = slide.notes_slide.notes_text_frame
        if notes is not None:
            notes.text = content.speaker_notes

    output = BytesIO()
    presentation.save(output)
    return output.getvalue()


@router.post("/ppt/generate", dependencies=[Depends(get_current_user)])
def generate_presentation(request: PresentationRequest) -> Response:
    api_key = os.getenv("GEMINI_API_KEY")
    model = os.getenv("GEMINI_MODEL")

    if not api_key or not model:
        raise HTTPException(status_code=503, detail="PPT generation is not configured.")

    prompt = (
        f"Create exactly {request.slide_count} slides on the topic below. "
        "The slide count includes the opening and closing slides. "
        "Give each slide a short title, two to four concise bullets, "
        "and brief speaker notes. Avoid inventing statistics or citations.\n\n"
        f"Topic: {request.topic}"
    )

    schema = PresentationOutline.model_json_schema()
    schema["properties"]["slides"].update(
        minItems=request.slide_count,
        maxItems=request.slide_count,
    )

    try:
        with genai.Client(api_key=api_key) as client:
            result = client.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_json_schema=schema,
                ),
            )
    except errors.APIError as exc:
        if exc.code == 429:
            raise HTTPException(
                status_code=429,
                detail="Presentation generation rate limit reached. Try again shortly.",
            ) from exc
        if exc.code == 503:
            raise HTTPException(
                status_code=503,
                detail="Gemini is currently busy. Try again shortly.",
            ) from exc
        raise HTTPException(
            status_code=502,
            detail="Gemini could not generate the presentation.",
        ) from exc

    try:
        outline = PresentationOutline.model_validate_json(result.text or "")
    except ValidationError as exc:
        raise HTTPException(
            status_code=502,
            detail="Gemini returned an invalid slide outline.",
        ) from exc

    if len(outline.slides) != request.slide_count:
        raise HTTPException(
            status_code=502,
            detail="Gemini returned a different slide count. Try again.",
        )

    return Response(
        content=build_powerpoint(outline),
        media_type=PPTX_MEDIA_TYPE,
        headers={
            "Content-Disposition": 'attachment; filename="benchwork-presentation.pptx"'
        },
    )