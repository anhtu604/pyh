"""Validated inventory and attribution for third-party anatomy assets."""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path, PureWindowsPath
from typing import Annotated, Literal

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    StringConstraints,
    model_validator,
)

Source = Literal["bodyparts3d", "hubmap", "z-anatomy"]
AssetKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Row = tuple[FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat]

def _relative_file(value: str) -> str:
    path = PureWindowsPath(value)
    if path.anchor or not path.name or ".." in path.parts or "\\" in value:
        raise ValueError("asset file must be a relative path with forward slashes")
    return value


RelativeFile = Annotated[Text, AfterValidator(_relative_file)]


_SOURCE_CREDITS = {
    "z-anatomy": ("Z-Anatomy", "CC BY-SA 4.0"),
    "bodyparts3d": ("BodyParts3D © DBCLS", "CC BY 4.0"),
    "hubmap": ("HuBMAP HRA", "CC BY 4.0"),
}

KNOWN_HISTOLOGY: frozenset[str] = frozenset({"hepatic_lobule", "muscle_fascicle"})
KNOWN_SUB_ANCHORS: frozenset[str] = frozenset(
    {
        "kidney_cortex_l",
        "kidney_cortex_r",
        "kidney_pyramid_l",
        "kidney_pyramid_r",
        "kidney_pelvis_l",
        "kidney_pelvis_r",
        "micro_hepatocyte",
        "micro_sinusoid",
        "micro_central_vein",
        "micro_substrate",
        "muscle_cut",
        "protein_zone",
        "amino_stream",
        "biceps_r",
        "biceps_l",
        "calf_l",
        "calf_r",
        "esophagus_narrow_upper",
        "esophagus_narrow_aortic",
        "esophagus_narrow_lower",
    }
)
KNOWN_PARTICLES: frozenset[str] = frozenset(
    {"glucose_new", "glycerol", "lactate", "amino_acid", "protein_chain"}
)


class AssetElement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: RelativeFile
    id: Text
    name: Text


class AnatomyAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source
    file: RelativeFile | None = None
    id: Text | None = None
    elements: list[AssetElement] = Field(default_factory=list)
    registration: tuple[Row, Row, Row, Row]
    material: AssetKey
    license: Text
    preferred: bool

    @model_validator(mode="after")
    def check_asset(self) -> AnatomyAsset:
        if not (self.file or self.id or self.elements):
            raise ValueError("asset requires a file, ID or elements")
        if self.license != _SOURCE_CREDITS[self.source][1]:
            raise ValueError(f"{self.source} requires {_SOURCE_CREDITS[self.source][1]}")
        if self.registration[3] != (0, 0, 0, 1):
            raise ValueError("registration must be an affine transform")
        return self


class AssetCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assets: dict[AssetKey, AnatomyAsset]

    def require(self, key: str) -> AnatomyAsset:
        try:
            return self.assets[key]
        except KeyError:
            raise ValueError(f"Unknown anatomy3d asset key: {key!r}") from None

    def is_valid_anchor(self, key: str) -> bool:
        return key in self.assets or key in KNOWN_SUB_ANCHORS

    def require_anchor(self, key: str) -> str:
        if not self.is_valid_anchor(key):
            raise ValueError(f"Unknown anatomy3d anchor key: {key!r}")
        return key

    def require_histology(self, key: str) -> str:
        if key not in KNOWN_HISTOLOGY:
            raise ValueError(f"Unknown anatomy3d histology key: {key!r}")
        return key

    def require_particle(self, key: str) -> str:
        if key not in KNOWN_PARTICLES:
            raise ValueError(f"Unknown anatomy3d particle key: {key!r}")
        return key

    def credit_line(self, used_keys: Iterable[str]) -> str:
        return source_credit_line(self.require(key).source for key in used_keys)


def source_credit_line(sources: Iterable[str]) -> str:
    used = set(sources)
    credits = [
        f"{name} ({license_name})"
        for source, (name, license_name) in _SOURCE_CREDITS.items()
        if source in used
    ]
    return "Mô hình 3D: " + " · ".join(credits) if credits else ""


class _CatalogLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        keys = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in keys:
                raise ValueError(f"Invalid or duplicate catalog key: {key!r}")
            keys.add(key)
        return super().construct_mapping(node, deep=deep)


def load_catalog(path: Path) -> AssetCatalog:
    with path.open(encoding="utf-8") as stream:
        return AssetCatalog.model_validate(yaml.load(stream, Loader=_CatalogLoader))

def missing_asset_files(asset_root: Path, catalog: AssetCatalog) -> list[Path]:
    expected = {
        Path("bodyparts3d", name)
        for name in ("isa_parts_list_e.txt", "isa_element_parts.txt", "isa_inclusion_relation_list.txt")
    }
    for asset in catalog.assets.values():
        source_dir = Path(asset.source)
        expected.add(source_dir / "SOURCE.txt")
        file_dir = source_dir
        if asset.source == "bodyparts3d":
            file_dir /= Path("obj", "isa_BP3D_4.0_obj_99")
        expected.update(file_dir / element.file for element in asset.elements)
        if asset.file:
            file = file_dir / asset.file
            expected.add(file)
            if asset.source == "hubmap":
                expected.add(file.with_name("crosswalk.csv"))
    return sorted(file for file in expected if not (asset_root / file).is_file())
