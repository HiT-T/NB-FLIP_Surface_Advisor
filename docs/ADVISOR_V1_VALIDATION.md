# 第一版 Advisor：使用和验证

本版没有 UI，也不自动识别流体形态。只有调用方明确声明是[场景一：角色拍击水面引起的飞溅](SCENE1_EXPERIMENT_RECORD.md)、实验条件一致时，才提供有范围限制的候选。建议来自 `dataset/scene1_performance.csv` 中用户报告的实验3数据，没有重新测量计时或存储占用。

## 已实现的判断

三个分辨率下，Polygon 的已测渲染时间和缓存均低于直接 Surface VDB，因此本版在已验证条件下优先提供 Polygon 候选。读取数据失败、缺失配置、存在重复配置、测试参数不一致，或成本数据不再支持这个判断时，不提供候选。

| preference | Voxel Scale | Adaptivity | 含义 |
| --- | ---: | ---: | --- |
| `detail` | 0.75 | 0.005 | 采用最细的已测分辨率，不保证细节完整 |
| `balanced` | 1.00 | 0.005 | 人工指定的折中候选，不是计算出的最优值 |
| `storage` | 1.25 | 0.005 | 较省缓存，相对0.75参考画面已有局部变化 |

这里 `parameter_overrides["voxelsize"]` 对应 PFS 的 **Voxel Scale**，不是绝对体素尺寸。Particle Separation 0.04 下，三个候选对应体素尺寸 0.03、0.04、0.05。Adaptivity 是这批 Polygon 实验的固定条件，不是由 Voxel Scale 推算的值；原有参数覆盖接口仍允许独立设置它们。

尚未实现：新场景特征提取、自动识别、自动渲染测试、质量阈值筛选、最优参数搜索。当前 SSIM/MAE 不用于跨分辨率质量排名；几何误差未作为统一参考的保真度门槛。性能记录只覆盖30–40帧，不能直接当成完整54帧或其他设备的预测。

## 只看建议：不需要选择节点

在 Houdini Python Shell 运行，使用变量接收结果，避免回显完整字典：

```python
import runpy
advisor = runpy.run_path(r"E:\NB-FLIP_Surface_Advisor\houdini\surface_advisor.py")
advice = advisor["recommend"](scene_id="S01", conditions_match=True, preference="balanced")
advisor["print_advice"](advice)
```

应显示 Polygon、Voxel Scale 1.0、Adaptivity 0.005，以及该候选的已测几何处理57秒、缓存195 MB、渲染308秒。共约四行；这些是历史测量，不是对当前输入的新计时。

改成 `scene_id="S02"`，或者不提供 `conditions_match=True`，应显示 `No recommendation`，`advice["recommendation"]` 为 `None`。无论哪种情况，`recommend` 都不创建节点。

## 实际配置：仍然选择原始两个节点

选中原始正常 PFS（`particlefluidsurface::3.0`）和直接连接它的 File Cache（`filecache::2.0`），模板 Particle Separation 应为0.04。执行：

```python
result = advisor["apply_recommendation"](scene_id="S01", conditions_match=True, preference="balanced")
```

应仅创建一个 Polygon PFS，Voxel Scale 1.0、Adaptivity 0.005，接到相同 File Cache；原模板其他参数继续继承，复制审计仍执行。详细复制日志保存在 `result["creation_log"]`，通常不回显；与节点路径有关的表达式警告仍显示，需结合原有审计说明检查。

每次再执行配置前，重新选中原始两个节点。复制选中模板可能使新副本也处于选中状态；三个节点同时选中时会拒绝执行。切换 `preference` 不会修改之前生成的节点，而是另建独立副本。

本版配置入口只创建 PFS；若后续需要独立 File Cache 和 experiment.json，可继续使用现有 `create_experiment`，把 `advice["recommendation"]["output_mode"]` 和 `parameter_overrides` 传入原接口。该实验接口仍有自身的帧范围设置，不会自动继承本次证据的30–40帧。

## 手动复核

按上面的命令检查推荐结果。未覆盖的场景应返回 `unverified`。在场景一满足条件时，确认只新增一个 Polygon PFS，参数与表中对应项一致，原节点参数与连接保持不变。渲染质量需结合对应实验与实际镜头另行判断。
