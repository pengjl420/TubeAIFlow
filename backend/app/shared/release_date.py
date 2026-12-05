import re
from datetime import date
from typing import Annotated

from pydantic import AfterValidator


def _validate_release_date(value: str) -> str:
    if re.fullmatch(r"[0-9]{8}", value):
        try:
            date.fromisoformat(value)
            return value
        except ValueError:
            pass
    raise ValueError("发布日期须为有效日期，格式为 YYYYMMDD")


ReleaseDate = Annotated[str, AfterValidator(_validate_release_date)]
