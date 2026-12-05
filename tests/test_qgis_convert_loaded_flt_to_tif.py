"""Headless regression checks for loaded-layer path keys and safe publication."""

from __future__ import annotations

import runpy
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Run the console script against an empty, mocked project."""
    osgeo = Mock()
    osgeo.osr.SpatialReference.return_value.SetFromUserInput.return_value = 0
    core = Mock()
    core.QgsProject.instance.return_value.mapLayers.return_value = {}
    core.QgsCoordinateReferenceSystem.return_value.isValid.return_value = True
    monkeypatch.setitem(sys.modules, "osgeo", osgeo)
    monkeypatch.setitem(sys.modules, "qgis", Mock(core=core))
    monkeypatch.setitem(sys.modules, "qgis.core", core)
    path = Path(__file__).absolute().parents[1] / "scripts" / "qgis_convert_loaded_flt_to_tif.py"
    return runpy.run_path(str(path))


def test_equivalent_paths_share_conversion_and_loaded_destination_keys(script: dict[str, Any], tmp_path: Path) -> None:
    (tmp_path / "subfolder").mkdir()
    source = tmp_path / "input.flt"
    alias = tmp_path / "subfolder" / ".." / source.name
    key = script["_path_key"]
    assert key(source) == key(alias)
    assert key(source.with_suffix(".tif")) == key(alias.with_suffix(".tif"))


def test_publish_refuses_concurrent_destination(script: dict[str, Any], tmp_path: Path) -> None:
    staged = tmp_path / "staged.tif"
    output = tmp_path / "input.tif"
    staged.write_bytes(b"new")
    output.write_bytes(b"foreign")
    with pytest.raises(FileExistsError):
        script["_publish_output"](staged, output, overwrite=False)
    assert output.read_bytes() == b"foreign"
    assert staged.read_bytes() == b"new"


def test_publish_new_destination(script: dict[str, Any], tmp_path: Path) -> None:
    staged = tmp_path / "staged.tif"
    output = tmp_path / "input.tif"
    staged.write_bytes(b"new")
    script["_publish_output"](staged, output, overwrite=False)
    assert output.read_bytes() == b"new"
