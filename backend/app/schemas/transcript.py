from typing import Literal

from pydantic import BaseModel


class TranscriptMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str
