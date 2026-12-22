# NB-FLIP Surface Advisor

[简体中文](docs/README-ZH.md) · [Research paper (PDF)](docs/Independence_Study.pdf) · [Workflow and validation](docs/ADVISOR_V5_VALIDATION.md)

Compare **Voxel Scale** and **Adaptivity** for a cached NB-FLIP shot in Houdini 21. Surface Advisor reconstructs Polygon surfaces with Particle Fluid Surface (PFS), renders them through your Karma setup, and shows how much time and disk space each setting costs. You can inspect the renders side by side before applying a setting to your scene.

![Houdini panel with the selected cup-filling render and measured trials](docs/images/surface-advisor-panel.png)

In this frame of the cup-filling shot, Cost and Balanced selected the same configuration. The large image shows the selected trial's Karma render.

## Install just the plugin

The panel uses `houdini/` and `dataset/`. Run these commands in **PowerShell** from the folder where you want to keep the plugin. Git fetches the latest revision and only the files needed for these directories and the repository root. The PDF and documentation stay on GitHub.

```powershell
git clone --depth 1 --filter=blob:none --sparse https://github.com/HiT-T/NB-FLIP_Surface_Advisor.git
cd NB-FLIP_Surface_Advisor
git sparse-checkout set houdini dataset
(Resolve-Path .\houdini\install_panel.py).Path
```

The last line prints the installer path. In Houdini, open **Windows → Python Shell** and replace the example path below with that path.

```python
import runpy
runpy.run_path(r"E:\NB-FLIP_Surface_Advisor\houdini\install_panel.py", run_name="__main__")
```

Restart Houdini and choose **Surface Advisor** from a pane's **+** menu. The panel opens in English. Select **中文** at the top right to switch languages.

- Tested on Windows with Houdini 21.0.440 and Karma XPU. The panel imports PySide6. The visual checks use NumPy and Pillow in Houdini's Python environment.
- The installer writes `$HOUDINI_USER_PREF_DIR/packages/nbflip_surface_advisor.json` pointing to the local `houdini/` folder. Keep both directories together. If you move them, update the registration path. To uninstall, remove this registration and restart Houdini.
- To add the paper and guides to this checkout later, run `git sparse-checkout add docs`. To update the plugin, run `git pull --ff-only` and restart Houdini.

## Compare a shot

1. **Prepare the shot.** Save the HIP. Cache the simulation to disk and enable **Load from Disk**. Connect the simulation File Cache 2.0 directly to a working PFS 3.0 template. Keep any container and collision inputs the shot requires.
2. **Select the inputs.** Select both nodes in the Network Editor and click **Use selection**. Check the preview frame, Karma ROP, camera, liquid render object, material and lights. If several objects could supply the liquid, specify the intended object.
3. **Run previews.** Use **Parameters and limits** to set a search range, include a specific configuration, mark a focus region or set a budget. Click **Prepare and render previews**. Each trial runs a real reconstruction and render, so check the ROP resolution and sample count first.
4. **Inspect the results.** Select a row for its image, visual tier, times and cache size. **Full comparison** opens the side-by-side HTML view. Check important silhouettes, highlights and thin connections at delivery size.
5. **Apply to scene.** In the original HIP, apply your chosen trial to set up the corresponding PFS and downstream File Cache and activate the render route. Check the output path before writing the full sequence. That write is a separate action.

By default, new sessions go in `NB-FLIP_advisor_runs/` under the project root. Use **Open existing run…** and select an existing `advisor.json` to revisit a V5 run without rendering again. Keep the run directory intact if you need its previews, logs or `final_cache/` files.

## How the choices work

Measurements from five earlier scenes guide the first trials. With the default budget of eight, the first round can include a fine reference, four historical settings and two exploratory settings. The current shot can trigger one more trial. Evaluation runs locally without an LLM.

The Advisor checks the render setup, compares images with the fine reference using SSIM, and checks local appearance and silhouettes where a reliable liquid matte is available. A valid fine reference defaults to Scale 0.25 and Adaptivity 0. It anchors the higher passing tier. The comparison includes passing trials and uncertain trials. Failed visual checks remain in the manifest.

| Role | Selection among passing trials with comparable measurements and within budget |
| --- | --- |
| **Cost** | Minimize reconstruction plus rendering time. Prefer a smaller cache within the time tie margin, which defaults to zero. |
| **Detail** | Choose the highest available visual tier. Break ties using the Cost rule. |
| **Balanced** | Move up a visual tier when both time and cache size stay within 15% of Cost by default. Otherwise keep Cost. |

Multiple roles can select the same trial. These checks estimate visible differences in the sampled shot. Inspect adjacent frames yourself for flicker or changes in connectivity. A single frame cannot establish animation quality or physical accuracy.

## Python Shell alternative

With the same two nodes selected, run the following in Houdini. Adjust the path and the default ROP `/out/karma1` for your scene.

```python
import hou, runpy
api = runpy.run_path(r"E:\NB-FLIP_Surface_Advisor\houdini\surface_advisor.py")
session = api["prepare_polygon_comparison"](frames=[int(hou.frame())], render_node="/out/karma1", trial_budget=8)
job = api["run_preview"](session)
```

Check progress or locate the comparison page with the following commands.

```python
status = api["advisor_status"](session)
print(status["report_path"])
```

Use `render_object_path` to resolve an ambiguous object, `seed` to repeat the initial sampling, and `output_root` to put runs on another drive. You can set `max_total_seconds` and `max_cache_mb` for all three roles. With `target_frame_count`, the Advisor projects the sampled averages to that many frames. These are estimates.

If a job fails, inspect **Run log** and the latest job in `advisor.json`. Check the frame's input cache, object binding and camera before changing surface parameters. The [validation guide](docs/ADVISOR_V5_VALIDATION.md) explains the measurements and decisions.

## Research and data

[**Surface Representation and Parameter Selection for Narrow-Band FLIP Fluids**](docs/Independence_Study.pdf) by Yuhan Li compares Polygon and direct Surface VDB rendering. The current panel searches Polygon settings. The experiment utilities below can still build both outputs.

| Experiment records (Chinese) | Use |
| --- | --- |
| [S01 Character splash](docs/SCENE1_EXPERIMENT_RECORD.md) · [S02 Viscous pour](docs/SCENE2_EXPERIMENT_RECORD.md) · [S03 Overflowing sheet](docs/SCENE3_EXPERIMENT_RECORD.md) | Surface representation, resolution and visible detail |
| [S04 Colliding jets](docs/SCENE4_EXPERIMENT_RECORD.md) · [S05 Cup filling](docs/SCENE5_EXPERIMENT_RECORD.md) | Mesh simplification, rendering settings and visual failure cases |
| [S06 Droplet pinch-off](docs/SCENE6_EXPERIMENT_RECORD.md) | Held-out evaluation on three frames with [blind judgments and measurements](dataset/scene6_blind_review.csv) |

The [dataset](dataset/) contains structured measurements and judgments. Some records include original lab paths for provenance. The repository omits simulation caches, raw renders and old run directories. S06 is reserved for validation and does not feed candidate selection.

<details>
<summary>Experiment utilities and earlier APIs</summary>

Run these tools inside Houdini. For read-only inspection, select one matching SOP and use `runpy.run_path(path, run_name="__main__")`. Reading geometry may cook the SOP.

| Script under `houdini/` | Purpose |
| --- | --- |
| `check_selected_sop.py` | Inspect point and primitive counts, attributes, volume grids and bounds. |
| `inspect_pfs_node.py` | Inspect PFS inputs, parameters and output menu tokens. |
| `inspect_filecache_sop.py` | Inspect cache wiring, paths, expressions and frame range. |
| `create_pfs_variants.py` | Copy and audit the selected PFS using the selected input File Cache. |
| `create_experiment.py` | Create PFS variants, cache nodes, experiment directories and an `experiment.json` parameter snapshot. |

For the last two tools, select the original PFS and its input cache before each run. This example creates two variants without writing the geometry caches.

```python
import runpy
tools = runpy.run_path(r"E:\NB-FLIP_Surface_Advisor\houdini\create_pfs_variants.py")
nodes = tools["create_pfs_variants"](output_mode="both", parameter_overrides={"voxelsize": 1.0, "adaptivity": 0.01})
```

- Both creation functions accept `output_mode` values `"polygon"`, `"vdb"` and `"both"`. Numeric and toggle overrides apply to the copies. Choose the representation through `output_mode`. The `voxelsize` parameter controls Voxel Scale. Adaptivity affects polygon generation.
- `create_experiment()` defaults to frame 35. Check `FRAME_START`, `FRAME_END` and `FRAME_STEP` before use. Set `output_root`, `OUTPUT_ROOT` or `NB_FLIP_EXPERIMENT_ROOT` to choose a location. The default is `NB-FLIP_experiments/` beside the saved HIP.
- [V1](docs/ADVISOR_V1_VALIDATION.md) supports `recommend(scene_id="S01", conditions_match=True)`. [V2](docs/ADVISOR_V2_VALIDATION.md) uses `prepare_advisor(scene_id="S02")` for a declared case. [V3](docs/ADVISOR_V3_VALIDATION.md) documents `recommend_surface()` and `prepare_surface_comparison()`. See also the [V4 protocol](docs/ADVISOR_V4_VALIDATION.md) and [design notes](docs/ADVISOR_DESIGN.md).

</details>

## Credits

The decorative panel header uses a supplied screenshot from Nicola Harvey’s [Fluid Frontier](https://www.fluidfrontier.app/). The project code is available under the [MIT License](LICENSE).
