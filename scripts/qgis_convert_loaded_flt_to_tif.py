"""Convert loaded FLT raster layers to TUFLOW 2026.3 COGs in QGIS 3.

Run this file from the QGIS Python editor. Each loaded GDAL raster whose
source ends in ``.flt`` is converted to ``<same name>.tif`` beside the FLT,
using the TUFLOW 2026.3 GDAL COG profile with overview generation disabled.
After a successful conversion, the existing QGIS layer is repointed to the
GeoTIFF while retaining its layer-tree position, display name, and renderer.

The script is self-contained and uses only PyQGIS and GDAL modules supplied by
QGIS. It is compatible with Python 3.9 and does not require ryan-tools.

Existing TIFFs are not overwritten by default. A conversion is first written
to a temporary TIFF in the destination folder, validated, and then renamed.
The source FLT and its HDR/PRJ sidecars are never removed.
"""

from __future__ import annotations

import math
import os
import uuid
from pathlib import Path
from typing import Dict, Optional, Tuple

from osgeo import gdal, osr
from qgis.core import Qgis, QgsMapLayer, QgsMessageLog, QgsProject, QgsProviderRegistry, QgsRasterLayer

SCRIPT_VERSION = "2026-11-04.3"

# -----------------------------------------------------------------------------
# TUFLOW 2026.3 COG profile with an explicit no-overviews override.
TUFLOW_GDAL_FORMAT = "COG"
TUFLOW_GDAL_CREATION_OPTIONS: Tuple[str, ...] = ("OVERVIEWS=NONE",)

# Enabling this may replace an existing TIFF. Loaded TIFF destinations are
# still protected because replacing a file that QGIS has open is unsafe.
OVERWRITE_EXISTING_TIFS = False

# False updates the current QGIS session but lets you review and save manually.
SAVE_PROJECT_AFTER_REPLACEMENT = False
# -----------------------------------------------------------------------------

LOG_TAG = "FLT to compressed GeoTIFF"


def _log(message: str, level: Qgis.MessageLevel = Qgis.Info) -> None:
    """Write a message to the Python console and QGIS message log."""
    print("[{}] {}".format(LOG_TAG, message))
    QgsMessageLog.logMessage(message, LOG_TAG, level)


def _validate_settings() -> Optional[str]:
    """Return an actionable error for invalid editable settings."""
    if TUFLOW_GDAL_FORMAT != "COG" or TUFLOW_GDAL_CREATION_OPTIONS != ("OVERVIEWS=NONE",):
        return "The profile must use GDAL format 'COG' with only the 'OVERVIEWS=NONE' creation option."
    if gdal.GetDriverByName(TUFLOW_GDAL_FORMAT) is None:
        return "This QGIS GDAL installation does not provide the COG driver."
    if not isinstance(OVERWRITE_EXISTING_TIFS, bool):
        return "OVERWRITE_EXISTING_TIFS must be True or False."
    if not isinstance(SAVE_PROJECT_AFTER_REPLACEMENT, bool):
        return "SAVE_PROJECT_AFTER_REPLACEMENT must be True or False."
    return None


def _decoded_source_path(layer: QgsRasterLayer, project: QgsProject) -> Optional[Path]:
    """Return a local source path for a loaded GDAL raster layer."""
    if layer.providerType().lower() != "gdal":
        return None

    decoded = QgsProviderRegistry.instance().decodeUri(layer.providerType(), layer.source())
    source_text = str(decoded.get("path") or layer.source().split("|", 1)[0])
    if not source_text:
        return None

    source_path = Path(source_text)
    if not source_path.is_absolute():
        project_directory = Path(project.absolutePath()) if project.absolutePath() else Path.cwd()
        source_path = project_directory / source_path
    return source_path.absolute()


def _path_key(path: Path) -> str:
    """Return a case-insensitive lexical key without dereferencing links."""
    return os.path.normcase(os.path.abspath(str(path)))


def _same_number(left: Optional[float], right: Optional[float]) -> bool:
    """Compare optional numeric metadata, treating two NaNs as equal."""
    if left is None or right is None:
        return left is right
    if math.isnan(left) and math.isnan(right):
        return True
    return left == right


def _same_spatial_reference(source_wkt: str, output_wkt: str) -> bool:
    """Compare coordinate systems semantically instead of by WKT spelling."""
    if source_wkt == output_wkt:
        return True
    if not source_wkt or not output_wkt:
        return False

    source_srs = osr.SpatialReference()
    output_srs = osr.SpatialReference()
    if source_srs.ImportFromWkt(source_wkt) != 0 or output_srs.ImportFromWkt(output_wkt) != 0:
        return False
    return bool(source_srs.IsSame(output_srs))


def _validate_output(source_dataset: gdal.Dataset, output_path: Path) -> Tuple[bool, str]:
    """Check that the translated raster retains essential source properties."""
    output_dataset = gdal.Open(str(output_path), gdal.GA_ReadOnly)
    if output_dataset is None:
        return False, "GDAL could not reopen the output"

    try:
        if (
            output_dataset.RasterXSize != source_dataset.RasterXSize
            or output_dataset.RasterYSize != source_dataset.RasterYSize
            or output_dataset.RasterCount != source_dataset.RasterCount
        ):
            return False, "output dimensions or band count differ from the FLT"

        if output_dataset.GetGeoTransform() != source_dataset.GetGeoTransform():
            return False, "output geotransform differs from the FLT"
        if not _same_spatial_reference(source_dataset.GetProjectionRef(), output_dataset.GetProjectionRef()):
            return False, "output coordinate reference system differs from the FLT"

        for band_number in range(1, source_dataset.RasterCount + 1):
            source_band = source_dataset.GetRasterBand(band_number)
            output_band = output_dataset.GetRasterBand(band_number)
            if source_band.DataType != output_band.DataType:
                return False, "output data type differs for band {}".format(band_number)
            if not _same_number(source_band.GetNoDataValue(), output_band.GetNoDataValue()):
                return False, "output NoData value differs for band {}".format(band_number)
            if output_band.GetOverviewCount() != 0:
                return False, "output unexpectedly contains overviews for band {}".format(band_number)

        layout = output_dataset.GetMetadataItem("LAYOUT", "IMAGE_STRUCTURE")
        if (layout or "").upper() != "COG":
            return False, "output does not report the required COG layout"

        actual_compression = output_dataset.GetMetadataItem("COMPRESSION", "IMAGE_STRUCTURE")
        if not actual_compression or actual_compression.upper() in {"NONE", "UNCOMPRESSED"}:
            return False, "output COG is not compressed"
    finally:
        output_dataset = None

    return True, ""


def _remove_temporary_output(temporary_path: Path) -> None:
    """Remove only temporary files created by this script."""
    for path in (temporary_path, Path(str(temporary_path) + ".aux.xml")):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as error:
            _log("Could not remove temporary file {}: {}".format(path, error), Qgis.Warning)


def _convert_flt(source_path: Path, output_path: Path, loaded_path_keys: set[str]) -> Tuple[bool, str]:
    """Create and validate one compressed TIFF using a same-folder temp file."""
    if not source_path.is_file():
        return False, "source file does not exist: {}".format(source_path)

    output_exists = output_path.exists()
    if output_exists and not OVERWRITE_EXISTING_TIFS:
        return False, "destination already exists (overwrite is disabled): {}".format(output_path)
    if output_exists and _path_key(output_path) in loaded_path_keys:
        return False, "destination is currently loaded in QGIS and cannot be safely overwritten: {}".format(output_path)
    if output_exists:
        possible_sidecars = (
            Path(str(output_path) + ".aux.xml"),
            Path(str(output_path) + ".ovr"),
            Path(str(output_path) + ".msk"),
            output_path.with_suffix(".tfw"),
            output_path.with_suffix(".tifw"),
            output_path.with_suffix(".wld"),
        )
        existing_sidecars = [path for path in possible_sidecars if path.exists()]
        if existing_sidecars:
            return False, "existing TIFF has sidecar files that will not be replaced safely: {}".format(
                ", ".join(str(path) for path in existing_sidecars)
            )

    source_dataset = gdal.Open(str(source_path), gdal.GA_ReadOnly)
    if source_dataset is None:
        return False, "GDAL could not open {}".format(source_path)

    temporary_path = output_path.with_name(
        ".{}.{}.temporary.tif".format(output_path.stem, uuid.uuid4().hex)
    )
    try:
        translated = gdal.Translate(
            str(temporary_path),
            source_dataset,
            options=gdal.TranslateOptions(
                format=TUFLOW_GDAL_FORMAT,
                creationOptions=list(TUFLOW_GDAL_CREATION_OPTIONS),
            ),
        )
        if translated is None:
            return False, "GDAL translation failed for {}".format(source_path)
        translated.FlushCache()
        translated = None

        valid, reason = _validate_output(source_dataset, temporary_path)
        if not valid:
            return False, "validation failed for {}: {}".format(source_path, reason)

        # Repeat the collision check immediately before the atomic rename.
        if output_path.exists() and not OVERWRITE_EXISTING_TIFS:
            return False, "destination appeared during conversion: {}".format(output_path)
        os.replace(str(temporary_path), str(output_path))
        return True, ""
    except (OSError, RuntimeError) as error:
        return False, "conversion failed for {}: {}".format(source_path, error)
    finally:
        source_dataset = None
        _remove_temporary_output(temporary_path)


def _replace_layer_source(layer: QgsRasterLayer, output_path: Path) -> Tuple[bool, str]:
    """Repoint a layer while preserving its display name and renderer."""
    old_source = layer.source()
    old_name = layer.name()
    provider_key = layer.providerType()
    renderer = layer.renderer().clone() if layer.renderer() is not None else None

    layer.setDataSource(str(output_path), old_name, provider_key)
    if not layer.isValid():
        layer.setDataSource(old_source, old_name, provider_key)
        if renderer is not None:
            layer.setRenderer(renderer)
        return False, "QGIS rejected the new data source; the FLT source was restored"

    if renderer is not None:
        layer.setRenderer(renderer)
    layer.setName(old_name)
    layer.triggerRepaint()
    return True, ""


def main() -> Dict[str, int]:
    """Convert loaded FLT layers and return summary counts."""
    setting_error = _validate_settings()
    if setting_error is not None:
        _log(setting_error, Qgis.Critical)
        return {"converted": 0, "repointed": 0, "failed": 1}

    project = QgsProject.instance()
    raster_layers = [
        layer
        for layer in project.mapLayers().values()
        if layer.type() == QgsMapLayer.RasterLayer and isinstance(layer, QgsRasterLayer)
    ]

    loaded_paths = {
        _path_key(source_path)
        for layer in raster_layers
        for source_path in [_decoded_source_path(layer, project)]
        if source_path is not None
    }
    flt_layers = [
        (layer, source_path)
        for layer in raster_layers
        for source_path in [_decoded_source_path(layer, project)]
        if source_path is not None and source_path.suffix.lower() == ".flt"
    ]

    _log("Script version {} found {} loaded FLT layer(s).".format(SCRIPT_VERSION, len(flt_layers)))
    results = {"converted": 0, "repointed": 0, "failed": 0}
    conversions: Dict[str, Tuple[bool, Path, str]] = {}

    for layer, source_path in flt_layers:
        source_key = _path_key(source_path)
        output_path = source_path.with_suffix(".tif")

        if source_key not in conversions:
            _log("Converting {} -> {}".format(source_path, output_path))
            converted, reason = _convert_flt(source_path, output_path, loaded_paths)
            conversions[source_key] = (converted, output_path, reason)
            if converted:
                results["converted"] += 1
                _log("Created TUFLOW 2026.3 GDAL COG: {}".format(output_path))
            else:
                results["failed"] += 1
                _log(reason, Qgis.Critical)

        converted, converted_path, reason = conversions[source_key]
        if not converted:
            _log("Layer '{}' remains on its FLT source: {}".format(layer.name(), reason), Qgis.Warning)
            continue

        replaced, replace_reason = _replace_layer_source(layer, converted_path)
        if replaced:
            results["repointed"] += 1
            _log("Repointed layer '{}' to {}".format(layer.name(), converted_path))
        else:
            results["failed"] += 1
            _log("Could not repoint layer '{}': {}".format(layer.name(), replace_reason), Qgis.Critical)

    if results["repointed"]:
        project.setDirty(True)
        if SAVE_PROJECT_AFTER_REPLACEMENT:
            if not project.fileName():
                results["failed"] += 1
                _log("The project has no filename, so it could not be saved.", Qgis.Critical)
            elif project.write():
                _log("Saved QGIS project: {}".format(project.fileName()))
            else:
                results["failed"] += 1
                _log("QGIS could not save the project: {}".format(project.fileName()), Qgis.Critical)
        else:
            _log("Project changes are in memory. Review them, then save the project manually.", Qgis.Warning)

    _log(
        "Finished: {} file(s) converted, {} layer reference(s) updated, {} failure(s).".format(
            results["converted"], results["repointed"], results["failed"]
        ),
        Qgis.Warning if results["failed"] else Qgis.Success,
    )
    return results


if __name__ == "__main__":
    main()
