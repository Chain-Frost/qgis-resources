"""Convert loaded FLT raster layers to TUFLOW 2026.3 COGs in QGIS 4.

Run this file from the QGIS Python editor. Each loaded GDAL raster whose
source ends in ``.flt`` is converted to ``<same name>.tif`` beside the FLT,
using the TUFLOW 2026.3 GDAL COG profile with internal overviews. EPSG:28350 is
first assigned to each source FLT and is then embedded within each TIFF. This
assigns CRS metadata; it does not transform or resample raster coordinates.

Because the FLT/EHdr format cannot embed a CRS, GDAL may create or update the
FLT's own PRJ sidecar. The script never creates an external PRJ for the TIFF.
After a successful conversion, the existing QGIS layer is repointed to the
GeoTIFF while retaining its layer-tree position, display name, and renderer.

The script is self-contained and uses only PyQGIS and GDAL modules supplied by
QGIS 4 with Python 3.12 and does not require ryan-tools.

Existing TIFFs are not overwritten by default. A conversion is first written
to a temporary TIFF in the destination folder, validated, and then renamed.
The source FLT and its HDR sidecar are never removed.
"""

from __future__ import annotations

import math
import os
import uuid
from pathlib import Path

from osgeo import gdal, osr
from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsMapLayer,
    QgsMessageLog,
    QgsProject,
    QgsProviderRegistry,
    QgsRasterLayer,
)

SCRIPT_VERSION = "2026-12-05.1"

# -----------------------------------------------------------------------------
# Explicit LZW options prevent ambient GDAL ZSTD overview settings from
# affecting COG generation. One thread avoids codec races in QGIS builds.
TUFLOW_GDAL_FORMAT = "COG"
TUFLOW_GDAL_CREATION_OPTIONS: tuple[str, ...] = (
    "COMPRESS=LZW",
    "OVERVIEWS=IGNORE_EXISTING",
    "OVERVIEW_COMPRESS=LZW",
    "NUM_THREADS=1",
    "BIGTIFF=IF_SAFER",
)

TARGET_CRS = "EPSG:28350"

# Enabling this may replace an existing TIFF. Loaded TIFF destinations are
# still protected because replacing a file that QGIS has open is unsafe.
OVERWRITE_EXISTING_TIFS = False

# False updates the current QGIS session but lets you review and save manually.
SAVE_PROJECT_AFTER_REPLACEMENT = False
# -----------------------------------------------------------------------------

LOG_TAG = "FLT to compressed GeoTIFF"


def _log(message: str, level: Qgis.MessageLevel = Qgis.Info) -> None:
    """Write a message to the Python console and QGIS message log."""
    print(f"[{LOG_TAG}] {message}")
    QgsMessageLog.logMessage(message, LOG_TAG, level)


def _validate_settings() -> str | None:
    """Return an actionable error for invalid editable settings."""
    expected_options = (
        "COMPRESS=LZW",
        "OVERVIEWS=IGNORE_EXISTING",
        "OVERVIEW_COMPRESS=LZW",
        "NUM_THREADS=1",
        "BIGTIFF=IF_SAFER",
    )
    if TUFLOW_GDAL_FORMAT != "COG" or TUFLOW_GDAL_CREATION_OPTIONS != expected_options:
        return "The COG profile settings are invalid."
    if TARGET_CRS != "EPSG:28350":
        return "TARGET_CRS must remain EPSG:28350 for this workflow."
    target_srs = osr.SpatialReference()
    if target_srs.SetFromUserInput(TARGET_CRS) != 0:
        return "GDAL could not initialise the required EPSG:28350 CRS."
    if gdal.GetDriverByName(TUFLOW_GDAL_FORMAT) is None:
        return "This QGIS GDAL installation does not provide the COG driver."
    if not isinstance(OVERWRITE_EXISTING_TIFS, bool):
        return "OVERWRITE_EXISTING_TIFS must be True or False."
    if not isinstance(SAVE_PROJECT_AFTER_REPLACEMENT, bool):
        return "SAVE_PROJECT_AFTER_REPLACEMENT must be True or False."
    return None


def _decoded_source_path(layer: QgsRasterLayer, project: QgsProject) -> Path | None:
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
    return os.path.normcase(os.path.normpath(str(path.absolute())))


def _same_number(left: float | None, right: float | None) -> bool:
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


def _target_projection_wkt() -> str:
    """Return the GDAL WKT representation of the required output CRS."""
    target_srs = osr.SpatialReference()
    if target_srs.SetFromUserInput(TARGET_CRS) != 0:
        message = f"GDAL could not initialise {TARGET_CRS}."
        raise RuntimeError(message)
    return target_srs.ExportToWkt()


def _assign_source_crs(source_path: Path, target_projection: str) -> tuple[bool, str]:
    """Assign and verify the target CRS on an FLT before conversion."""
    try:
        source_dataset = gdal.Open(str(source_path), gdal.GA_Update)
    except RuntimeError as error:
        return False, f"GDAL could not open the source FLT for its required CRS update: {error}"
    if source_dataset is None:
        return False, "GDAL could not open the source FLT for its required CRS update"

    try:
        if source_dataset.SetProjection(target_projection) != gdal.CE_None:
            return False, f"GDAL could not assign {TARGET_CRS} to the source FLT"
        source_dataset.FlushCache()
    except RuntimeError as error:
        return False, f"GDAL could not assign {TARGET_CRS} to the source FLT: {error}"
    finally:
        source_dataset = None

    try:
        check_dataset = gdal.Open(str(source_path), gdal.GA_ReadOnly)
    except RuntimeError as error:
        return False, f"GDAL could not reopen the source FLT after assigning its CRS: {error}"
    if check_dataset is None:
        return False, "GDAL could not reopen the source FLT after assigning its CRS"
    try:
        stored_projection = check_dataset.GetProjectionRef()
    finally:
        check_dataset = None

    if not _same_spatial_reference(target_projection, stored_projection):
        return False, f"the source FLT did not retain the required {TARGET_CRS} assignment"
    return True, ""


def _validate_output(
    source_dataset: gdal.Dataset,
    output_path: Path,
    expected_projection: str,
) -> tuple[bool, str]:
    """Check that the translated raster retains essential source properties."""
    external_sidecars = (Path(str(output_path) + ".aux.xml"), Path(str(output_path) + ".ovr"))
    if any(path.exists() for path in external_sidecars):
        return False, "output relies on an external auxiliary or overview file"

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
        output_projection = output_dataset.GetProjectionRef()
        if not output_projection:
            return False, "output TIFF does not contain an internal CRS"
        if not _same_spatial_reference(expected_projection, output_projection):
            return False, "output coordinate reference system differs from the expected CRS"

        for band_number in range(1, source_dataset.RasterCount + 1):
            source_band = source_dataset.GetRasterBand(band_number)
            output_band = output_dataset.GetRasterBand(band_number)
            if source_band.DataType != output_band.DataType:
                return False, f"output data type differs for band {band_number}"
            if not _same_number(source_band.GetNoDataValue(), output_band.GetNoDataValue()):
                return False, f"output NoData value differs for band {band_number}"
            needs_overviews = max(output_dataset.RasterXSize, output_dataset.RasterYSize) > 512
            if needs_overviews and output_band.GetOverviewCount() == 0:
                return False, f"output is missing internal overviews for band {band_number}"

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
    temporary_files = (
        temporary_path,
        Path(str(temporary_path) + ".aux.xml"),
        Path(str(temporary_path) + ".ovr"),
        Path(str(temporary_path) + ".ovr.tmp"),
        Path(str(temporary_path) + ".msk"),
    )
    for path in temporary_files:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as error:
            _log(f"Could not remove temporary file {path}: {error}", Qgis.Warning)


def _publish_output(temporary_path: Path, output_path: Path, *, overwrite: bool) -> None:
    """Publish a completed TIFF, refusing late arrivals unless overwrite is enabled."""
    if overwrite:
        temporary_path.replace(output_path)
    elif os.name == "nt":
        temporary_path.rename(output_path)
    else:
        output_path.hardlink_to(temporary_path)


def _convert_flt(
    source_path: Path,
    output_path: Path,
    loaded_path_keys: set[str],
) -> tuple[bool, str, bool]:
    """Create and validate one compressed TIFF using a same-folder temp file."""
    if not source_path.is_file():
        return False, f"source file does not exist: {source_path}", False

    output_exists = output_path.exists()
    if output_exists and not OVERWRITE_EXISTING_TIFS:
        return False, f"destination already exists (overwrite is disabled): {output_path}", False
    if output_exists and _path_key(output_path) in loaded_path_keys:
        return (
            False,
            f"destination is currently loaded in QGIS and cannot be safely overwritten: {output_path}",
            False,
        )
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
            return (
                False,
                "existing TIFF has sidecar files that will not be replaced safely: {}".format(
                    ", ".join(str(path) for path in existing_sidecars)
                ),
                False,
            )

    target_projection = _target_projection_wkt()
    source_crs_assigned, assignment_error = _assign_source_crs(source_path, target_projection)
    if not source_crs_assigned:
        return False, f"CRS assignment failed for {source_path}: {assignment_error}", False

    source_dataset = gdal.Open(str(source_path), gdal.GA_ReadOnly)
    if source_dataset is None:
        return False, f"GDAL could not reopen {source_path} after assigning its CRS", True

    temporary_path = output_path.with_name(f".{output_path.stem}.{uuid.uuid4().hex}.temporary.tif")
    try:
        translated = gdal.Translate(
            str(temporary_path),
            source_dataset,
            options=gdal.TranslateOptions(
                format=TUFLOW_GDAL_FORMAT,
                creationOptions=list(TUFLOW_GDAL_CREATION_OPTIONS),
                outputSRS=target_projection,
            ),
        )
        if translated is None:
            return False, f"GDAL translation failed for {source_path}", True
        translated.FlushCache()
        translated = None

        valid, reason = _validate_output(source_dataset, temporary_path, target_projection)
        if not valid:
            return False, f"validation failed for {source_path}: {reason}", True

        # Repeat the collision check immediately before the atomic rename.
        if output_path.exists() and not OVERWRITE_EXISTING_TIFS:
            return False, f"destination appeared during conversion: {output_path}", True
        _publish_output(temporary_path, output_path, overwrite=OVERWRITE_EXISTING_TIFS)
        return True, "", True
    except (OSError, RuntimeError) as error:
        return (
            False,
            f"conversion failed for {source_path} after its CRS was assigned to {TARGET_CRS}: {error}",
            True,
        )
    finally:
        source_dataset = None
        _remove_temporary_output(temporary_path)


def _replace_layer_source(
    layer: QgsRasterLayer,
    output_path: Path,
    target_crs: QgsCoordinateReferenceSystem,
) -> tuple[bool, str]:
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
    layer.setCrs(target_crs)
    layer.setName(old_name)
    layer.triggerRepaint()
    return True, ""


def main() -> dict[str, int]:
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

    _log(f"Script version {SCRIPT_VERSION} found {len(flt_layers)} loaded FLT layer(s).")
    results = {"converted": 0, "repointed": 0, "failed": 0}
    conversions: dict[str, tuple[bool, Path, str, bool]] = {}
    source_crs_changed = False
    target_qgis_crs = QgsCoordinateReferenceSystem(TARGET_CRS)
    if not target_qgis_crs.isValid():
        _log(f"QGIS could not initialise the required {TARGET_CRS} CRS.", Qgis.Critical)
        return {"converted": 0, "repointed": 0, "failed": 1}

    for layer, source_path in flt_layers:
        source_key = _path_key(source_path)
        output_path = source_path.with_suffix(".tif")

        if source_key not in conversions:
            _log(f"Converting {source_path} -> {output_path}")
            converted, reason, source_crs_assigned = _convert_flt(source_path, output_path, loaded_paths)
            conversions[source_key] = (converted, output_path, reason, source_crs_assigned)
            if converted:
                results["converted"] += 1
                _log(
                    f"Assigned {TARGET_CRS} to the source FLT and created a TUFLOW 2026.3 GDAL COG "
                    f"with that internal CRS: {output_path}"
                )
            else:
                results["failed"] += 1
                _log(reason, Qgis.Critical)

        converted, converted_path, reason, source_crs_assigned = conversions[source_key]
        if source_crs_assigned:
            layer.setCrs(target_qgis_crs)
            source_crs_changed = True
        if not converted:
            _log(f"Layer '{layer.name()}' remains on its FLT source: {reason}", Qgis.Warning)
            continue

        replaced, replace_reason = _replace_layer_source(layer, converted_path, target_qgis_crs)
        if replaced:
            results["repointed"] += 1
            _log(f"Repointed layer '{layer.name()}' to {converted_path}")
        else:
            results["failed"] += 1
            _log(f"Could not repoint layer '{layer.name()}': {replace_reason}", Qgis.Critical)

    if source_crs_changed or results["repointed"]:
        project.setDirty(True)
        if SAVE_PROJECT_AFTER_REPLACEMENT:
            if not project.fileName():
                results["failed"] += 1
                _log("The project has no filename, so it could not be saved.", Qgis.Critical)
            elif project.write():
                _log(f"Saved QGIS project: {project.fileName()}")
            else:
                results["failed"] += 1
                _log(f"QGIS could not save the project: {project.fileName()}", Qgis.Critical)
        else:
            _log("Project changes are in memory. Review them, then save the project manually.", Qgis.Warning)

    _log(
        "Finished: {} file(s) converted, {} layer reference(s) updated, {} failure(s).".format(
            results["converted"], results["repointed"], results["failed"]
        ),
        Qgis.Warning if results["failed"] else Qgis.Success,
    )
    return results


# QGIS's Python editor executes scripts in the console namespace, where
# ``__name__`` is not necessarily ``"__main__"``.
main()
