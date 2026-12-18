"""Loads the client-approved fact sheet: the only source the agent may answer from."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "fact_sheet.yaml"
PRICE_RE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)")


def normalize_price(raw: str) -> str:
    value = float(raw.replace(",", ""))
    return f"{value:.2f}"


@dataclass(frozen=True)
class FactSheet:
    raw: dict
    text: str

    @property
    def business_name(self) -> str:
        return self.raw["business"]["name"]

    @property
    def service_towns(self) -> list[str]:
        return list(self.raw["service_area"]["towns"])

    @property
    def allowed_prices(self) -> set[str]:
        """Every dollar amount written in the fact sheet. Anything else is unapproved."""
        return {normalize_price(m) for m in PRICE_RE.findall(self.text)}


def load_facts(path: Path | str = DEFAULT_PATH) -> FactSheet:
    text = Path(path).read_text(encoding="utf-8")
    return FactSheet(raw=yaml.safe_load(text), text=text)
