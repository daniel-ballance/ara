"""Translate Ara model options to the native CDP driver. Harness owns Chrome's lifetime."""

from dataclasses import dataclass, replace
from typing import Any

from pydantic import BaseModel, ConfigDict
from pydantic_ai_harness import CDPBrowser, CDPDriver

from ara._shims.main._models import ModelSpec, resolve_model_spec


class _DriverOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    model: str | ModelSpec
    text_model: str | ModelSpec | None = None
    tiebreak_model: str | ModelSpec | None = None
    max_steps: int | None = None
    max_page_chars: int | None = None
    tiebreak_below: float | None = None
    tiebreak_margin: float | None = None

    def build(self) -> CDPDriver:
        options = self.model_dump(exclude_none=True)
        for key in ("model", "text_model", "tiebreak_model"):
            if key in options:
                options[key] = resolve_model_spec(options[key])
        return CDPDriver(**options)


@dataclass(init=False)
class SpecCDPBrowser(CDPBrowser):
    @classmethod
    def get_serialization_name(cls) -> str:
        return "CDPBrowser"

    @classmethod
    def from_spec(cls, *, driver: str | dict[str, Any] | None = None, **kwargs: Any) -> CDPBrowser:
        if "profile" in kwargs:
            raise ValueError("CDPBrowser.profile requires a bound workspace")
        if driver is None:
            return CDPBrowser.from_spec(**kwargs)
        options = _DriverOptions.model_validate({"model": driver} if isinstance(driver, str) else driver)
        return replace(CDPBrowser.from_spec(**kwargs), driver=options.build())
