# QGIS resources

QGIS styles, print layouts, processing models, supporting workbooks, and utility scripts extracted from
[`Chain-Frost/ryan-tools`](https://github.com/Chain-Frost/ryan-tools).

The repository retains the original file history and commit attribution from `ryan-tools`. It is normally
checked out at `qgis-resources/` as a submodule of that repository.

## Layout

- `styles/`: QML styles, QPT layouts, and supporting spatial assets.
- `processing-models/`: QGIS processing models and the workbooks required to prepare their inputs. The
  [TUFLOW model notes](processing-models/tuflow/README.md) describe the culvert workbook and its generated tables.
- `scripts/`: scripts intended to run from the QGIS Python console or a configured PyQGIS environment.
- `tests/`: central location for Python tests (run with `python -m pytest tests`).

See [Python development and QGIS 4 validation](PYTHON_DEVELOPMENT.md) for the Windows/Python 3.12
baseline, Ruff and Pyright configuration, and validation requirements.

Workbooks are managed with Git LFS. Install Git LFS before cloning directly:

```powershell
git lfs install
git clone https://github.com/Chain-Frost/qgis-resources.git
```

When working through `ryan-tools`, initialise the checkout with:

```powershell
git submodule update --init qgis-resources
```

## License

This repository is licensed under the [Sustainable Use License v1.0](LICENSE) (`SUL-1.0`).

## FLT conversion scripts

- `scripts/qgis_convert_loaded_flt_to_tif.py` converts loaded FLT rasters to
  same-stem LZW COG TIFFs with internal overviews and repoints their QGIS layers.
- `scripts/qgis_convert_active_flt_to_tif.py` retains the original active-layer workflow from #8.
- [Selected-layer converter](scripts/qgis_convert_selected_flt_to_tif.py) is the
  maintained preview-first, source-preserving workflow from
  [ryan-tools #368](https://github.com/Chain-Frost/ryan-tools/pull/368).
  It processes the Layers panel selection, validates existing and new TIFFs,
  preserves layer identity and renderer, and never automatically saves the project.
  It does not assign CRS metadata to the FLT or alter its PRJ. A missing source
  or CRS requires a deliberate opt-in; the fallback CRS is output assignment,
  not reprojection.

The loaded-layer and active-layer scripts deliberately assign EPSG:28350 to the source FLT before conversion;
this can create or update its PRJ sidecar and does not transform coordinates.
Only use those two scripts where that CRS assignment has been confirmed. Execute explicitly
from the QGIS Python editor; those two scripts have no read-only preview mode.
Existing TIFFs are refused by default. Project changes remain in memory unless
the loaded-layer script's explicit save setting is enabled.

Review delivery 2026-12-01: changed scripts pass Ruff 0.16.6 lint/format and
Python 3.12 grammar/compilation checks on Windows Python 3.14.4. Native QGIS 4,
GDAL conversion, layer preservation and Windows/UNC publication acceptance
remain pending. Local Pyright execution is blocked by endpoint policy. The
maintained selected-layer converter is separately qualified at its original
ryan-tools #368 head 4519817b (10 native Linux QGIS 3.40.6/GDAL 3.10.3 tests and
ordinary Python tests). The resource migration preserves that implementation,
except for removal of the optional parent package banner, QGIS 4 policy text,
import placement, test paths and lint adaptation. Windows QGIS 4, desktop UI,
UNC/mapped-drive and source-integrity acceptance remain required. The resource
headless CI does not establish native raster correctness.

## MLGD report layout

`styles/MLGDResultsLayout.qpt` retains the project-specific final depth and
velocity report layout. It is an XML print template, without embedded model
rasters or vectors. Its stored layer, atlas and logo references use the
original Q:, P: and R: project/library locations; rebind them to the intended
project before use. Those external assets are not bundled. XML parsing was
checked during the 2026-12-07 parent delivery; native QGIS layout readback and
rendering remain application acceptance.
