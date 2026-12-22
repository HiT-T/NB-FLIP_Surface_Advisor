# NB-FLIP Surface Advisor

[English](../README.md) · [研究论文（英文 PDF）](Independence_Study.pdf) · [工作流程与验证方法](ADVISOR_V5_VALIDATION.md)

在 Houdini 21 里，为已经缓存的 NB-FLIP 镜头选择 **Voxel Scale（体素尺度）** 和 **Adaptivity（自适应减面程度）**。Surface Advisor 用 Particle Fluid Surface（PFS）重建多边形液面，沿用你的 Karma 设置试渲，记录各组用时和磁盘占用。你可以先并排看成片，再把选中的设置应用到场景。

![Houdini 面板显示容器填充镜头中选中的试渲图和各候选的实测结果](images/surface-advisor-panel.png)

在容器填充镜头的这一帧，Cost 和 Balanced 选中了同一组参数。左侧大图显示当前选中的 Karma 试渲结果。

## 只安装插件

运行面板需要 `houdini/` 和 `dataset/`。在准备存放插件的位置打开 **PowerShell**，依次执行以下命令。Git 只获取最新版的这两个目录和仓库根目录文件，论文与说明文档可在 GitHub 在线查看。

```powershell
git clone --depth 1 --filter=blob:none --sparse https://github.com/HiT-T/NB-FLIP_Surface_Advisor.git
cd NB-FLIP_Surface_Advisor
git sparse-checkout set houdini dataset
(Resolve-Path .\houdini\install_panel.py).Path
```

最后一行会打印安装脚本的路径。打开 Houdini 的 **Windows → Python Shell**，把下面示例中的路径换成刚才打印的路径，运行脚本。

```python
import runpy
runpy.run_path(r"E:\NB-FLIP_Surface_Advisor\houdini\install_panel.py", run_name="__main__")
```

重启 Houdini，点击窗格标签旁的 **+**，选择 **Surface Advisor**。面板默认使用英文，点击右上角的 **中文** 即可切换语言。

- 已在 Windows、Houdini 21.0.440 和 Karma XPU 上测试。面板使用 PySide6，图像检查需要 Houdini 的 Python 环境中有 NumPy 和 Pillow。
- 安装脚本会写入 `$HOUDINI_USER_PREF_DIR/packages/nbflip_surface_advisor.json`，指向本地的 `houdini/` 目录。请让两个目录保持同级。移动后需更新注册路径。卸载时删除这个注册文件并重启 Houdini。
- 以后需要把论文和说明文档也下载到本地时，进入项目目录运行 `git sparse-checkout add docs`。更新插件时运行 `git pull --ff-only`，然后重启 Houdini。

## 试渲一个镜头

1. **准备场景。** 保存 HIP，把模拟结果写入磁盘并开启 **Load from Disk**。将模拟用的 File Cache 2.0 直接接入可正常使用的 PFS 3.0 模板。保留镜头需要的容器和碰撞输入。
2. **读取输入。** 在网络编辑器里选中这两个节点，点击 **读取选中节点**。核对试渲帧、Karma ROP、相机、液体渲染对象、材质和灯光。如果有多个可能的液体对象，请明确指定实际参与渲染的那个。
3. **开始试渲。** 在 **候选参数与预算** 中可限定参数范围、指定必试组合、标记重点区域或设置预算。点击 **准备并开始试渲**。每组都会实际重建和渲染，运行前请先检查 ROP 的输出分辨率和采样数。
4. **查看结果。** 点选表格中的一行，查看试渲图、视觉档次、用时和缓存大小。点击 **查看完整对照** 打开并排比较的 HTML 页面。建议按交付尺寸检查重要轮廓、高光和细连接。
5. **应用到场景。** 在原 HIP 里应用选中的方案，配置相应的 PFS 和下游 File Cache，并启用相应渲染路径。写入整段缓存需要另行操作，写入前请核对输出路径。

新会话默认保存在项目根目录下的 `NB-FLIP_advisor_runs/`。点击 **打开已有试渲…**，选择已有的 `advisor.json`，即可直接查看 V5 运行结果，无需重新渲染。如需保留试渲图、日志或 `final_cache/` 里的文件，请保留整个会话目录。

## 推荐是怎样产生的

首轮选点参考前五个场景的实测记录。默认试渲预算为八组，首轮最多包括一组细参考、四组历史参数和两组探索参数。根据当前镜头的结果，还可以加试一组。评估在本地完成，无需调用大语言模型。

Advisor 先核对各组渲染设置，再使用 SSIM 比较候选图与细参考，检查局部外观。有可靠的液体遮罩时，还会检查轮廓。细参考默认为 Scale 0.25、Adaptivity 0，有效时固定进入较高的通过档。对照页展示通过组和待定组，视觉检查失败的组仍记录在会话清单中。

| 角色 | 在视觉通过、测量可比且满足预算的组中如何选择 |
| --- | --- |
| **Cost · 成本优先** | 选择几何重建与渲染总用时最短的组。在计时容差内优先选缓存较小的组。默认容差为零。 |
| **Detail · 细节优先** | 先选最高视觉档，同档再按 Cost 规则选择。 |
| **Balanced · 折中** | 默认允许总用时和缓存分别比 Cost 多出最多 15%。在此范围内能升档就升档，否则沿用 Cost。 |

同一组可以获得多个角色。这些检查用于估计所测镜头中可见的差别。闪烁、连接突然断开等问题还需查看相邻帧，单帧无法证明动画质量或物理准确性。

## 通过 Python Shell 使用

在 Houdini 里保持上述两个节点选中，运行以下命令。请按本机和场景修改脚本路径及默认 ROP `/out/karma1`。

```python
import hou, runpy
api = runpy.run_path(r"E:\NB-FLIP_Surface_Advisor\houdini\surface_advisor.py")
session = api["prepare_polygon_comparison"](frames=[int(hou.frame())], render_node="/out/karma1", trial_budget=8)
job = api["run_preview"](session)
```

用以下命令查看进度和对照页路径。

```python
status = api["advisor_status"](session)
print(status["report_path"])
```

有多个渲染对象时用 `render_object_path` 指定液体对象。用 `seed` 复现首轮抽样，用 `output_root` 把运行结果保存到其他磁盘。`max_total_seconds` 和 `max_cache_mb` 可限制三个角色共用的时间与缓存预算。设置 `target_frame_count` 后，程序会根据已测帧均值估算指定帧数的成本。

如果任务失败，请查看 **运行日志** 和 `advisor.json` 里的最新任务。调整表面参数前，先检查对应帧的模拟缓存、渲染对象绑定和相机。[验证指南](ADVISOR_V5_VALIDATION.md)介绍了具体测量与判断方法。

## 研究论文与实验数据

Yuhan Li 的论文 [**Surface Representation and Parameter Selection for Narrow-Band FLIP Fluids**](Independence_Study.pdf) 对比了 Polygon 和直接渲染 Surface VDB 两条路线。当前面板为 Polygon 选参，下方的实验工具仍可创建两种输出。

| 实验记录 | 主要内容 |
| --- | --- |
| [S01 角色拍击水面](SCENE1_EXPERIMENT_RECORD.md) · [S02 黏性液体倾倒](SCENE2_EXPERIMENT_RECORD.md) · [S03 水幕溢流](SCENE3_EXPERIMENT_RECORD.md) | 表面表示、重建分辨率和可见细节 |
| [S04 双液柱碰撞](SCENE4_EXPERIMENT_RECORD.md) · [S05 容器填充](SCENE5_EXPERIMENT_RECORD.md) | 网格减面、渲染设置和视觉瑕疵 |
| [S06 滴落与断裂](SCENE6_EXPERIMENT_RECORD.md) | 在陌生镜头的三个关键帧上验证，附[盲评与实测数据](../dataset/scene6_blind_review.csv) |

[数据集](../dataset/)收录结构化测量和观察结果。部分记录保留了实验机的原始路径以便追溯。仓库未附模拟缓存、原始渲染序列及历史运行目录。S06 仅用于验证，未参与候选生成。

<details>
<summary>实验工具与早期接口</summary>

在 Houdini 中运行这些脚本。只读检查时，选中一个符合要求的 SOP，再调用 `runpy.run_path(path, run_name="__main__")`。读取几何时可能触发 SOP 计算。

| `houdini/` 下的脚本 | 用途 |
| --- | --- |
| `check_selected_sop.py` | 检查点数、图元数、属性、体积网格和包围盒。 |
| `inspect_pfs_node.py` | 查看 PFS 接线、参数及输出菜单的内部取值。 |
| `inspect_filecache_sop.py` | 查看缓存接线、路径、表达式和帧范围。 |
| `create_pfs_variants.py` | 基于选中的模拟 File Cache 复制 PFS，并核对模板参数。 |
| `create_experiment.py` | 创建 PFS 变体、缓存节点和实验目录，将参数快照写入 `experiment.json`。 |

运行后两个脚本前，每次都要重新选中原始 PFS 和输入缓存。以下示例创建两种表面输出，几何缓存不会自动写盘。

```python
import runpy
tools = runpy.run_path(r"E:\NB-FLIP_Surface_Advisor\houdini\create_pfs_variants.py")
nodes = tools["create_pfs_variants"](output_mode="both", parameter_overrides={"voxelsize": 1.0, "adaptivity": 0.01})
```

- 两个创建函数的 `output_mode` 均支持 `"polygon"`、`"vdb"` 和 `"both"`。数值和开关覆盖仅作用于副本。输出形式通过 `output_mode` 指定。`voxelsize` 对应 Voxel Scale，Adaptivity 影响多边形生成。
- `create_experiment()` 默认使用第 35 帧。使用前检查 `FRAME_START`、`FRAME_END` 与 `FRAME_STEP`。可通过 `output_root`、`OUTPUT_ROOT` 或 `NB_FLIP_EXPERIMENT_ROOT` 指定输出位置，默认使用已保存 HIP 同级的 `NB-FLIP_experiments/`。
- [V1](ADVISOR_V1_VALIDATION.md) 支持 `recommend(scene_id="S01", conditions_match=True)`。[V2](ADVISOR_V2_VALIDATION.md) 通过 `prepare_advisor(scene_id="S02")` 指定历史场景。[V3](ADVISOR_V3_VALIDATION.md) 介绍 `recommend_surface()` 和 `prepare_surface_comparison()`。另见 [V4 验证流程](ADVISOR_V4_VALIDATION.md)与[设计说明](ADVISOR_DESIGN.md)。

</details>

## 致谢与许可

面板顶部的装饰图使用了用户提供的 Nicola Harvey 作品 [Fluid Frontier](https://www.fluidfrontier.app/) 截图。项目代码采用 [MIT 许可证](../LICENSE)。
