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


def _mock_loaded_layers(script: dict[str, Any], monkeypatch: pytest.MonkeyPatch, *paths: Path) -> list[Mock]:
    """Exercise real discovery and grouping with only the QGIS interface mocked."""
    namespace = script["main"].__globals__
    monkeypatch.setitem(namespace, "QgsRasterLayer", Mock)
    project = namespace["QgsProject"].instance()
    layers = []
    for index, path in enumerate(paths):
        layer = Mock()
        layer.type.return_value = namespace["QgsMapLayer"].RasterLayer
        layer.providerType.return_value = "gdal"
        layer.source.return_value = str(path)
        layer.name.return_value = f"Layer {index}"
        layers.append(layer)
    project.mapLayers.return_value = {str(index): layer for index, layer in enumerate(layers)}
    registry = namespace["QgsProviderRegistry"].instance()
    registry.decodeUri.side_effect = lambda _provider, uri: {"path": uri}
    return layers


def test_duplicate_loaded_paths_convert_once_and_repoint_both(
    script: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "subfolder").mkdir()
    source = tmp_path / "input.flt"
    source.write_bytes(b"original FLT")
    alias = tmp_path / "subfolder" / ".." / source.name
    layers = _mock_loaded_layers(script, monkeypatch, source, alias)
    namespace = script["main"].__globals__
    convert = Mock(return_value=(True, "", True))
    repoint = Mock(return_value=(True, ""))
    monkeypatch.setitem(namespace, "_convert_flt", convert)
    monkeypatch.setitem(namespace, "_replace_layer_source", repoint)

    assert script["main"]() == {"converted": 1, "repointed": 2, "failed": 0}
    assert convert.call_count == 1
    assert repoint.call_count == 2
    assert [call.args[0] for call in repoint.call_args_list] == layers
    assert all(call.args[1] == source.with_suffix(".tif") for call in repoint.call_args_list)


def test_loaded_destination_alias_is_protected_with_overwrite_enabled(
    script: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "subfolder").mkdir()
    source = tmp_path / "input.flt"
    output = source.with_suffix(".tif")
    source.write_bytes(b"original FLT")
    output.write_bytes(b"loaded TIFF")
    alias = tmp_path / "subfolder" / ".." / output.name
    layers = _mock_loaded_layers(script, monkeypatch, source, alias)
    namespace = script["main"].__globals__
    monkeypatch.setitem(namespace, "OVERWRITE_EXISTING_TIFS", True)
    assign = Mock(side_effect=AssertionError("Source CRS must not be changed"))
    repoint = Mock(side_effect=AssertionError("No layer should be repointed"))
    monkeypatch.setitem(namespace, "_assign_source_crs", assign)
    monkeypatch.setitem(namespace, "_replace_layer_source", repoint)

    assert script["main"]() == {"converted": 0, "repointed": 0, "failed": 1}
    assign.assert_not_called()
    repoint.assert_not_called()
    assert source.read_bytes() == b"original FLT"
    assert output.read_bytes() == b"loaded TIFF"
    for layer in layers:
        layer.setCrs.assert_not_called()
