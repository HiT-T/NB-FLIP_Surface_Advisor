# 陌生镜头的表面设置推荐

当前版本可以在试渲完成后检查轮廓锯齿和明暗条纹。操作及场景五的验证结果见[关键帧渲染检查](ADVISOR_V4_VALIDATION.md)。

## 取得三个建议

在 Houdini 中选中原始模拟 File Cache 和直接连接的 Particle Fluid Surface 模板，把时间轴停在一帧已有模拟缓存的位置。推荐可以在建好相机之前运行。以下命令在 Houdini Python Shell 中执行。

```python
import runpy
api = runpy.run_path(r"E:\NB-FLIP_Surface_Advisor\houdini\surface_advisor.py")
advice = api["recommend_surface"]()
```

一次调用会打印 Detail、Cost、Balanced 各自的配置。多个目标相同时，共用同一份几何和预览。省略 `preference` 时没有预先选定的首选。已有脚本可以显式传入 `detail`、`time`、`storage` 或 `balanced`，只允许某种输出时也可设置 `required_output="polygon"` 或 `"vdb"`。

| 取舍 | 如何选择 |
|---|---|
| Detail（细节优先） | 优先采用相似案例中有细节依据的尺度，倾向较少的自适应减面。同等条件下再比较历史成本。实际液丝或液滴是否保留，要看本镜头。 |
| Cost（成本优先） | 使用历史几何处理加渲染时间；用时在最快组的 2% 以内时优先较小缓存。页面另列历史上最快与缓存最小分别由不同配置取得的情况。显式指定 storage 可优先缓存。 |
| Balanced（折中） | 用案例的视觉观察限定尺度，比较相对处理加渲染时间、相对磁盘占用，并对粗于细节参考档的尺度加权。该分数用于排列候选。 |

## 准备对照页，再按需渲染

场景五可以直接指定第 68 帧和已知节点。第一帧用于检索案例。相机和液体所用材质来自场景的渲染配置。

```python
session = api["prepare_surface_comparison"](
    frames=[68], pfs_path="/obj/Scene_5/pfs_check",
    cache_path="/obj/Scene_5/original_water", render_object_path="/obj/check_S5",
    render_node="/out/karma1")
```

打开输出目录中的 `comparison.html` 即可看每种取舍对应的配置和依据。`advisor.json` 保存推荐时的输入和清单。启用模拟缓存的 Load from Disk 后，如需试渲关键帧，可运行：

```python
job = api["run_preview"](session)
status = api["advisor_status"](session)
```

状态为 `complete` 后刷新页面。不同候选使用独立副本，保留原模板辅助输入。需要在工作场景中采用某组时，在页面选择它，再复制页面给出的 Houdini 命令。旧会话仍可打开并查看当时的推荐。

## 推荐依据

程序只用本地 Python 和场景一至四的证据。它读取当前输入缓存内名为 `surface` 的 SDF，比较网格最长轴、其余两轴与最长轴的比值、活跃体素占包围盒的比例。这四项取以 2 为底的对数，与各历史案例三个采样帧的中位数计算平均绝对差。最近距离至多 0.75 且领先第二近至少 0.12 时使用最近案例。若该案例没有对应测量，或匹配不够明确，则汇总既有案例的排名，优先采用多个案例测过的配置，有网格距离时让更近的案例有更高权重。缺少可用网格时各案例等权。尺度限制、距离阈值和取舍权重都是当前的经验规则。

各案例内部比较时间和存储，场景一至三的计时与 .bgeo.sc 缓存大小来自各自的测量批次，场景四采用 51–60 帧 Bias 1e-5 的对照。当前镜头的实际成本由本次预览或正式渲染记录。模板若直接使用 FLIP Container 的 Container 输出，则按该节点的粒子间距计算标注的 voxel size。其他来源不明的容器连接保留空值；可在预览 VDB 的 surface 网格核对实测尺寸。

## 用场景五检验

保存本次清单后，按[场景五的实验记录](SCENE5_EXPERIMENT_RECORD.md)渲染。看同帧上方液丝、左侧液滴和杯内轮廓，记录每组满足哪些要求。在满足同一要求的候选里比较用时和缓存，并记录 Advisor 漏掉的选择。第 68 帧旧预览只作为已有观察。S05 的渲染图像、视觉判断和成本数据均不进入本轮排序。
