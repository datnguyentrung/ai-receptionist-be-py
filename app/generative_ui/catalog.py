"""Load and cache the single canonical TBot custom catalog."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from a2ui.core import Catalog

from app.core.config import BASE_DIR, settings
from app.generative_ui.models import CatalogManifest


@dataclass(frozen=True)
class LoadedCatalog:
    document: dict[str, Any]
    sdk_catalog: Catalog
    raw: bytes
    sha256: str

    @property
    def catalog_id(self) -> str:
        return str(self.document["catalogId"])


@lru_cache(maxsize=1)
def load_catalog() -> LoadedCatalog:
    path = Path(settings.A2UI_CATALOG_PATH)
    if not path.is_absolute():
        path = BASE_DIR / path
    raw = path.read_bytes()
    document = json.loads(raw)
    sdk_catalog = Catalog.from_json(document)
    return LoadedCatalog(
        document=document,
        sdk_catalog=sdk_catalog,
        raw=raw,
        sha256=hashlib.sha256(raw).hexdigest(),
    )


def catalog_manifest() -> CatalogManifest:
    loaded = load_catalog()
    return CatalogManifest(
        catalogId=loaded.catalog_id,
        protocolVersion=str(loaded.document["protocolVersion"]),
        catalogHash=loaded.sha256,
        componentTypes=sorted(loaded.document["components"]),
    )
