"""Convert the active QGIS FLT raster and repoint its layer to the COG TIFF.

Run this script from the QGIS Python editor after making one FLT layer active
in the Layers panel. The layer keeps its name, renderer, ID, and tree position.
EPSG:28350 is assigned to the source FLT before conversion and embedded inside
the output TIFF. This assigns CRS metadata without transforming coordinates.
The project is marked modified but is not saved automatically. The FLT format
may store its assigned CRS in its own PRJ sidecar; no TIFF PRJ is created.
"""

import uuid
from pathlib import Path

from osgeo import gdal, osr
from qgis.core import QgsCoordinateReferenceSystem, QgsProject, QgsProviderRegistry, QgsRasterLayer
from qgis.utils import iface

SCRIPT_VERSION = "2026-11-10.1"
TARGET_CRS = "EPSG:28350"


def _same_spatial_reference(left_wkt: str, right_wkt: str) -> bool:
    """Compare coordinate systems semantically instead of by WKT spelling."""
    if not left_wkt or not right_wkt:
        return False
    left_srs = osr.SpatialReference()
    right_srs = osr.SpatialReference()
    if left_srs.ImportFromWkt(left_wkt) != 0 or right_srs.ImportFromWkt(right_wkt) != 0:
        return False
    return bool(left_srs.IsSame(right_srs))


def _assign_source_crs(source_path: Path, target_projection: str) -> None:
    """Assign and verify the target CRS on an FLT before conversion."""
    source_dataset = gdal.Open(str(source_path), gdal.GA_Update)
    if source_dataset is None:
        message = "GDAL could not open the source FLT for its required CRS update."
        raise RuntimeError(message)
    try:
        if source_dataset.SetProjection(target_projection) != gdal.CE_None:
            message = f"GDAL could not assign {TARGET_CRS} to the source FLT."
            raise RuntimeError(message)
        source_dataset.FlushCache()
    finally:
        source_dataset = None

    check_dataset = gdal.Open(str(source_path), gdal.GA_ReadOnly)
    if check_dataset is None:
        message = "GDAL could not reopen the source FLT after assigning its CRS."
        raise RuntimeError(message)
    try:
        stored_projection = check_dataset.GetProjectionRef()
    finally:
        check_dataset = None
    if not _same_spatial_reference(target_projection, stored_projection):
        message = f"The source FLT did not retain the required {TARGET_CRS} assignment."
        raise RuntimeError(message)


def main() -> None:
    """Convert the active FLT layer without overwriting an existing TIFF."""
    layer = iface.activeLayer()
    if not isinstance(layer, QgsRasterLayer):
        message = "Select one FLT raster layer in the QGIS Layers panel."
        raise RuntimeError(message)

    decoded_source = QgsProviderRegistry.instance().decodeUri(layer.providerType(), layer.source())
    source_text = str(decoded_source.get("path") or layer.source().split("|", 1)[0])
    source_path = Path(source_text)
    if not source_path.is_absolute():
        project_folder = Path(QgsProject.instance().absolutePath() or Path.cwd())
        source_path = project_folder / source_path
    source_path = source_path.absolute()

    if source_path.suffix.lower() != ".flt" or not source_path.is_file():
        message = "The active layer must reference an existing .flt file."
        raise RuntimeError(message)
    if gdal.GetDriverByName("COG") is None:
        message = "This QGIS GDAL installation does not provide the COG driver."
        raise RuntimeError(message)

    output_path = source_path.with_suffix(".tif")
    if output_path.exists():
        message = f"Output already exists; nothing was changed: {output_path}"
        raise FileExistsError(message)

    target_srs = osr.SpatialReference()
    if target_srs.SetFromUserInput(TARGET_CRS) != 0:
        message = f"GDAL could not initialise the required {TARGET_CRS} CRS."
        raise RuntimeError(message)
    target_projection = target_srs.ExportToWkt()
    target_qgis_crs = QgsCoordinateReferenceSystem(TARGET_CRS)
    if not target_qgis_crs.isValid():
        message = f"QGIS could not initialise the required {TARGET_CRS} CRS."
        raise RuntimeError(message)

    _assign_source_crs(source_path, target_projection)
    layer.setCrs(target_qgis_crs)

    temporary_path = output_path.with_name(f".{output_path.stem}.{uuid.uuid4().hex}.temporary.tif")
    destination_reserved = False
    try:
        output_dataset = gdal.Translate(
            str(temporary_path),
            str(source_path),
            options=gdal.TranslateOptions(
                format="COG",
                creationOptions=[
                    "COMPRESS=LZW",
                    "OVERVIEWS=IGNORE_EXISTING",
                    "OVERVIEW_COMPRESS=LZW",
                    "NUM_THREADS=1",
                    "BIGTIFF=IF_SAFER",
                ],
                outputSRS=target_projection,
            ),
        )
        if output_dataset is None:
            message = f"GDAL could not convert {source_path}"
            raise RuntimeError(message)
        output_dataset.FlushCache()
        output_dataset = None

        if Path(str(temporary_path) + ".aux.xml").exists() or Path(str(temporary_path) + ".ovr").exists():
            message = "The converted TIFF relies on an external auxiliary or overview file."
            raise RuntimeError(message)

        check_dataset = gdal.Open(str(temporary_path), gdal.GA_ReadOnly)
        if check_dataset is None:
            message = "GDAL could not reopen the converted TIFF."
            raise RuntimeError(message)
        image_structure = check_dataset.GetMetadata("IMAGE_STRUCTURE")
        missing_overviews = max(check_dataset.RasterXSize, check_dataset.RasterYSize) > 512 and any(
            check_dataset.GetRasterBand(number).GetOverviewCount() == 0
            for number in range(1, check_dataset.RasterCount + 1)
        )
        projection_wkt = check_dataset.GetProjectionRef()
        check_dataset = None

        if image_structure.get("LAYOUT") != "COG":
            message = "The converted TIFF does not report a COG layout."
            raise RuntimeError(message)
        if image_structure.get("COMPRESSION") in (None, "NONE"):
            message = "The converted TIFF is not compressed."
            raise RuntimeError(message)
        if missing_overviews:
            message = "The converted COG is missing internal overviews."
            raise RuntimeError(message)
        if not projection_wkt:
            message = "The converted TIFF does not contain an internal CRS."
            raise RuntimeError(message)
        if not _same_spatial_reference(target_projection, projection_wkt):
            message = f"The converted TIFF does not contain the required {TARGET_CRS} CRS."
            raise RuntimeError(message)

        # Reserve the destination exclusively, then atomically replace only
        # that placeholder. This prevents a concurrent file from being lost.
        with output_path.open("xb"):
            destination_reserved = True
        temporary_path.replace(output_path)
        destination_reserved = False
    finally:
        temporary_files = (
            temporary_path,
            Path(str(temporary_path) + ".aux.xml"),
            Path(str(temporary_path) + ".ovr"),
            Path(str(temporary_path) + ".ovr.tmp"),
            Path(str(temporary_path) + ".msk"),
        )
        for temporary_file in temporary_files:
            temporary_file.unlink(missing_ok=True)
        if destination_reserved:
            output_path.unlink(missing_ok=True)

    old_source = layer.source()
    old_name = layer.name()
    provider_key = layer.providerType()
    renderer = layer.renderer().clone() if layer.renderer() is not None else None
    layer.setDataSource(str(output_path), old_name, provider_key)
    if not layer.isValid():
        layer.setDataSource(old_source, old_name, provider_key)
        if renderer is not None:
            layer.setRenderer(renderer)
        message = "QGIS rejected the TIFF data source; the layer was restored to its FLT source."
        raise RuntimeError(message)

    if renderer is not None:
        layer.setRenderer(renderer)
    layer.setCrs(target_qgis_crs)
    layer.setName(old_name)
    layer.triggerRepaint()
    QgsProject.instance().setDirty(True)

    message = (
        f"Assigned {TARGET_CRS} to the FLT, created the COG, and repointed '{old_name}' to {output_path}. "
        "Save the project to keep the new path."
    )
    print(message)
    iface.messageBar().pushSuccess("FLT conversion", message)


main()
