from io import BytesIO
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from groq import APIError, RateLimitError
from pydantic import BaseModel, Field, StringConstraints, ValidationError
from pymongo.errors import PyMongoError
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt

from auth_routes import get_current_user
from chat import chat_turns, client, model, save_turn

router = APIRouter(tags=["PPT Agent"])
PPTX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
MAX_SAVED_PPTX_BYTES = 5 * 1024 * 1024
BACKGROUND = RGBColor.from_string("10141D")
SURFACE = RGBColor.from_string("1C2533")
ACCENT = RGBColor.from_string("76A9FF")
WHITE = RGBColor.from_string("F5F7FA")
MUTED = RGBColor.from_string("AEBBD0")

CurrentUser = Annotated[dict, Depends(get_current_user)]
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


def strict_json_schema(schema: dict) -> dict:
    if schema.get("type") == "object":
        schema["additionalProperties"] = False

    for value in schema.values():
        if isinstance(value, dict):
            strict_json_schema(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    strict_json_schema(item)

    return schema


def add_text(slide, text, x, y, width, height, *, size, color=WHITE, bold=False) -> None:
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(width), Inches(height))
    frame = box.text_frame
    frame.word_wrap = True
    frame.margin_left = frame.margin_right = Pt(0)
    frame.margin_top = frame.margin_bottom = Pt(0)
    paragraph = frame.paragraphs[0]
    paragraph.text = text
    paragraph.font.name = "Aptos"
    paragraph.font.size = Pt(size)
    paragraph.font.bold = bold
    paragraph.font.color.rgb = color


def add_rectangle(slide, x, y, width, height, color) -> None:
    shape = slide.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(width), Inches(height)
    )
    shape.fill.solid()
    shape.fill.fore_color.rgb = color
    shape.line.fill.background()


def build_powerpoint(outline: PresentationOutline) -> bytes:
    presentation = Presentation()
    presentation.slide_width = Inches(13.333)
    presentation.slide_height = Inches(7.5)
    slide_count = len(outline.slides)

    for number, content in enumerate(outline.slides, start=1):
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = BACKGROUND

        if number == 1:
            add_rectangle(slide, 0.8, 1.05, 0.65, 0.07, ACCENT)
            add_text(slide, content.title, 0.8, 1.35, 11.7, 1.85, size=43, bold=True)
            for index, bullet in enumerate(content.bullets):
                add_text(slide, bullet, 0.85, 3.25 + index * 0.72, 11.5, 0.65, size=19, color=MUTED)
        else:
            add_text(slide, content.title, 0.8, 0.75, 11.7, 1.3, size=32, bold=True)
            for index, bullet in enumerate(content.bullets):
                row_y = 2.22 + index * 1.04
                add_rectangle(slide, 0.8, row_y, 11.73, 0.88, SURFACE)
                add_rectangle(slide, 0.8, row_y, 0.05, 0.88, ACCENT if number == slide_count else MUTED)
                add_text(slide, bullet, 1.08, row_y + 0.13, 11.05, 0.63, size=19)

        add_rectangle(slide, 0.8, 6.83, 11.73, 0.015, SURFACE)
        add_text(slide, "BenchWork", 0.8, 6.98, 3, 0.25, size=10, color=MUTED)
        add_text(slide, f"{number:02d} / {slide_count:02d}", 11.65, 6.98, 0.88, 0.25, size=10, color=MUTED)
        notes = slide.notes_slide.notes_text_frame
        if notes is not None:
            notes.text = content.speaker_notes

    output = BytesIO()
    presentation.save(output)
    return output.getvalue()


def powerpoint_response(content: bytes, *, provider: str | None = None) -> Response:
    headers = {
        "Content-Disposition": 'attachment; filename="benchwork-presentation.pptx"',
        "Cache-Control": "private, no-store",
    }
    if provider:
        headers["X-Presentation-Provider"] = provider

    return Response(
        content=content,
        media_type=PPTX_MEDIA_TYPE,
        headers=headers,
    )


@router.post("/ppt/generate")
def generate_presentation(
    request: PresentationRequest, user: CurrentUser, conversation_id: UUID | None = None
) -> Response:
    prompt = (
        f"Create exactly {request.slide_count} slides for the requested topic. "
        "Use the first slide to introduce the topic, middle slides to explain one idea each, "
        "and the final slide for actionable takeaways. Each slide needs a title of at most "
        "80 characters, two to four distinct bullets of at most 140 characters each, "
        "and speaker notes of at most 500 characters. Use plain text and avoid invented "
        f"statistics or citations.\n\nRequested topic: {request.topic}"
    )

    schema = strict_json_schema(PresentationOutline.model_json_schema())
    schema["properties"]["slides"].update(minItems=request.slide_count, maxItems=request.slide_count)

    try:
        completion = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": "Return only a JSON object matching the supplied schema.",
                },
                {"role": "user", "content": prompt},
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "presentation_outline",
                    "schema": schema,
                    "strict": True,
                },
            },
            max_completion_tokens=4096,
        )
    except RateLimitError as exc:
        raise HTTPException(
            status_code=429,
            detail="Presentation generation rate limit reached. Try again shortly.",
        ) from exc
    except APIError as exc:
        raise HTTPException(
            status_code=502,
            detail="Presentation provider is temporarily unavailable.",
        ) from exc

    try:
        content = (
            completion.choices[0].message.content if completion.choices else None
        )
        outline = PresentationOutline.model_validate_json(content or "")
    except ValidationError as exc:
        raise HTTPException(
            status_code=502,
            detail="Presentation provider returned an invalid slide outline.",
        ) from exc

    if len(outline.slides) != request.slide_count:
        raise HTTPException(
            status_code=502,
            detail="Presentation provider returned a different slide count.",
        )

    content = build_powerpoint(outline)
    if conversation_id is not None:
        if len(content) > MAX_SAVED_PPTX_BYTES:
            raise HTTPException(status_code=413, detail="The generated presentation is too large to save.")
        save_turn(
            user["uid"], str(conversation_id), request.topic,
            f"Your {request.slide_count}-slide presentation is ready.",
            agent="ppt", presentation_id=str(uuid4()), presentation_bytes=content,
        )

    return powerpoint_response(content, provider="groq")


@router.get("/ppt/download/{presentation_id}")
def download_presentation(presentation_id: UUID, user: CurrentUser) -> Response:
    try:
        turn = chat_turns.find_one(
            {"user_id": user["uid"], "agent": "ppt", "presentation_id": str(presentation_id)},
            {"presentation_bytes": 1, "_id": 0},
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="Could not load the presentation.") from exc

    if not turn or not turn.get("presentation_bytes"):
        raise HTTPException(status_code=404, detail="Presentation not found.")

    return powerpoint_response(turn["presentation_bytes"])
