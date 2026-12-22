# Advisor V2：使用和验证

默认流程是：**读取当前输入和渲染条件 → 给出建议与替代方案 → 用户选择 → 配置节点**。关键帧试测和对照页已经接入，但不要求先完成试测才能采用候选。

入口仍是 `houdini/surface_advisor.py`，V1的 `recommend` 和 `apply_recommendation` 调用保留。V2目前使用已经跑通的SOP／PFS与Karma ROP工作流，不自动识别“飞溅”“黏性”等场景类别。

Python Shell输出、建议文字、错误和HTML页面使用英文；`docs/`下的说明文档使用中文。

## 1. 准备建议

在Houdini 21中选中两个原始节点：

- 一个正常工作的 `particlefluidsurface::3.0` PFS模板。
- 直接连接它的模拟 `filecache::2.0`。

下面以场景二第106帧为例。相机、材质、灯光继续使用 `/out/karma1` 对应的当前场景设置。

```python
import runpy
advisor = runpy.run_path(r"E:\NB-FLIP_Surface_Advisor\houdini\surface_advisor.py")
session = advisor["prepare_advisor"](
    scene_id="S02",
    preference="balanced",
    render_node="/out/karma1",
    frames=[106],
    render_object_path="/obj/VDB_S2",
)
manifest_path = session["manifest_path"]
preferred_id = session["advice"]["recommendation_id"]
```

`scene_id="S02"`表示用户声明使用场景二案例，不是程序识别出的标签。新输入可以省略 `scene_id`；程序以当前模板参数构造候选。场景一可改成 `scene_id="S01"`、`frames=[35]`。

`render_object_path`是你实际用来渲染液体的Geo，不一定是模拟所在的Geo。例如，你用单独的Geo通过Object Merge引入“File Cache → Null”，并在该Geo上赋予材质，就指定这个Geo。程序会保留它的材质、对象变换和Object Merge变换，只替换输入表面，同时排除同一模拟的其他液体渲染对象，避免重叠。省略时会尝试查找当前显示的对应渲染Geo；有多个无法区分时会提示明确指定。

若你的对象名字不是 `/obj/VDB_S2`，请改成实际路径；直接在模拟Geo中渲染时可省略此项。这里的Geo名称不限制候选必须为Polygon或VDB。

准备成功时会打印优先候选、对照页和会话路径，并新增少量PFS副本。它还会保存一份用于独立试测的HIP副本，**此时不生成试测几何缓存、不执行渲染，也不覆盖当前HIP文件**。

打开打印出的 `comparison.html`，即可先查看建议、参数和历史案例数据。页面的 `Current keyframe results` 在试测前显示待试测。

可用以下短命令查看候选ID，不回显整个会话字典：

```python
for candidate in session["advice"]["candidates"]:
    print(candidate["id"], candidate["label"], candidate["parameter_overrides"])
```

## 2. 直接采用建议

不需要试测时，可以直接配置优先候选：

```python
selection = advisor["choose_candidate"](manifest_path, preferred_id)
```

程序检查候选仍属于本次会话、输入连接和参数正确，然后配置一个下游File Cache。默认将它设为当前显示和渲染输出，**不触发整段缓存写盘**。原始PFS与模拟缓存的参数继续保留。

如果选择的是VDB，程序会设置对应的 `KARMA_LEVELSET_METHOD`；已经运行的Karma/IPR需要重新启动渲染进程读取设置。选择Polygon时不把Adaptivity当作VDB参数使用。

对照页也可以选择其他候选，点击 `Copy selection command`，再粘贴到Houdini Python Shell执行。浏览器页面本身不会写入Houdini场景。

## 3. 可选：先试测一个关键帧

第一次验证先只测试优先候选：

```python
job = advisor["run_preview"](
    manifest_path,
    candidate_ids=[preferred_id],
    frames=[106],
)
```

默认继承准备时渲染Geo上的材质。也可以在试测时指定材质，同一轮所有候选统一使用：

```python
# 使用已有材质；该材质需要存在于准备时保存的场景副本中。
job = advisor["run_preview"](manifest_path, material_path="/mat/whitewater")

# 或使用程序创建的默认透明液体材质，两条命令选择一条执行。
# job = advisor["run_preview"](manifest_path, material_path="default")
```

默认材质为MaterialX Standard Surface：Transmission 1、IOR 1.333、Specular Roughness 0.02、Base 0。它是统一对照用的透明液体材质，不是标定的蜂蜜材质。用 `material_path="inherit"` 可恢复准备时的原材质。也可以在 `prepare_advisor` 中设置上述 `material_path`，作为后续试测的默认选项；准备阶段不会修改渲染Geo的材质。新建或修改材质后，需重新准备会话，才能将变化保存进试测副本。

对照页逐帧记录实际使用的材质。采用候选时默认沿用它最近成功试测所用的材质；尚未试测时沿用准备时的设置。只有执行采用命令时，才会改变当前场景的渲染对象来源和选用材质。

试测要求模拟File Cache已开启 **Load from Disk**，且所选帧的输入文件确实存在。程序使用准备时保存的场景副本，在独立进程中生成试测缓存和渲染结果。不同VDB method在各自的新进程中运行；当前Houdini里的原始渲染输出和参数不用于轮流切换试测。

默认在后台运行，启动成功不等于渲染完成。可重复执行下面这条短命令查询进度并更新对照页：

```python
status = advisor["advisor_status"](manifest_path)
```

查看返回的 `status["status"]`、各候选的 `completed_frames`、`failed_frames`，并刷新浏览器页面。完成的帧应有几何处理时间、缓存字节数、渲染时间、几何数量和图像。未测内存、显存显示 `Not measured`。失败帧会保留错误信息，不能当作已完成结果。

随后可以测试本次会话的全部候选：

```python
job = advisor["run_preview"](manifest_path)
```

如需91、106、120三帧，应在 `prepare_advisor` 时就传入 `frames=[91, 106, 120]`；`run_preview`可以选其中一部分，但不能扩展到未准备的帧。需要限制等待时间时，可传 `timeout_seconds`。

对照页提供同一场景帧的全局选择器，显示本次单帧结果，并与 `Historical measurements` 分开展示。PNG用于画面对照，EXR保留原始渲染。预览转换信息随结果记录；没有PNG时不会拿其他帧或其他候选的图片补位。

## 4. 选择与最终缓存

比较之后，使用页面复制的命令，或调用：

```python
selection = advisor["choose_candidate"](manifest_path, preferred_id)
```

检查新File Cache的输出路径和帧范围，再按自己的制作流程执行整段Save to Disk或最终渲染。关键帧试测记录继续保留，不作为整段动画的实测耗时。

## 本轮验证怎样算成功

1. **建议阶段：** 能从当前模板读取Particle Separation、Voxel Scale、Adaptivity和Karma设置，打印优先候选；不要求输入必须是场景一的0.04粒子间距。
2. **节点阶段：** 候选接入同一个模拟缓存，参数与记录一致，原始模板参数未被覆盖。仅选用VDB时，候选不携带Adaptivity覆盖。
3. **试测阶段：** 所选帧有实际输出和计时；失败能看到具体错误；历史344秒等记录不会显示成本次第106帧的耗时。
4. **对照阶段：** 切换帧号后，所有候选显示同一帧；缺失帧显示 `Not tested at this frame`；原图和预览能打开。
5. **选择阶段：** 采用任一候选后，新File Cache的输入、参数和路径正确；未自行触发整段缓存写盘。

这些检查验证工具流程。是否接受某种局部外观变化仍由使用者决定，不要求用一帧代替完整手动实验。

## 常用参数

| 参数 | 用途 |
|---|---|
| `preference="detail" / "balanced" / "storage"` | 按细节、折中或缓存偏好给出优先候选 |
| `required_output="any" / "polygon" / "vdb"` | 允许两种表示，或限制必须交付的输出类型 |
| `include_method0=True` | 额外加入默认VDB插值方式作对照 |
| `output_root=...` | 指定本次会话目录的上级目录；每次准备创建独立会话 |
| `candidate_overrides={候选ID: 参数字典}` | 独立调整指定候选参数；不得通过它改变输入粒子间距或conversion |
| `activate=False`（选择时） | 只记录选择并配置缓存节点，暂不切换显示和渲染输出 |
| `render_object_path="/obj/..."`（准备时） | 指定实际渲染液体的Geo，保留材质及Object Merge变换 |
| `material_path="/mat/..." / "default" / "inherit"`（准备或试测时） | 使用已有材质、默认透明液体材质，或准备时原有材质 |

场景一、二的历史数据用于说明候选依据。新输入沿用模板起点；CPU条件不会附上XPU案例的耗时作为本次依据。Karma XPU是目前主要的实际工作流。

## 已完成的开发验证（2026-11-04）

- 普通Python测试31项通过，涵盖V1兼容、V2候选规则、对照页和后台任务状态。
- V1独立Houdini回归6项通过；修复后V2会话与节点配置14项通过。新增检查覆盖“模拟Geo → Null → 单独渲染Geo”的材质保留、Object Merge来源、排除重复表面、默认材质和明确指定渲染对象。
- 小型端到端测试1项通过：使用单独的渲染Geo，完成Polygon和VDB method 1的两帧对照，并额外测试一帧默认透明液体材质。缓存、EXR、PNG、实际计时和对照页均生成，原始测试HIP未被覆盖。
- 使用用户保存的场景二试测副本，另外验证了第106帧的Polygon与VDB method 1；两者均使用 `/mat/whitewater`，沿用 `/obj/VDB_S2` 的对象与Object Merge变换，并排除原模拟Geo及另一份液体渲染对象。复查图片后，之前的重叠黑斑与VDB默认不透明外观已消失；原始HIP文件校验未变。这是单帧修复验证，不替代正式实验。

**旧会话需要重新准备。** 首次试测中直接把模拟Geo加入渲染的旧会话，没有捕获正确的材质及渲染对象信息，不能继续用于公平对照。修复后的程序会提示重新执行 `prepare_advisor`，旧图片和记录继续保留，不会自动覆盖。

实际输出分辨率遵循Karma ROP的Common Settings（`resolutionx`、`resolutiony`），不单凭相机分辨率判断。试测沿用当前渲染设置，4K和高samples也会照常执行；首次验证可先只测试一个候选的一帧。

本机端到端测试日志出现了 `Failed to initialize Optix` 和 `Unsupported ABI version`，因此本轮没有验证GPU正常参与渲染；流程完成也不能等同于GPU验证通过。对照页会保留设备初始化错误，并提供 `Worker log` 链接。需要检查当前显卡驱动与Houdini版本的兼容情况；本次未修改驱动。

准备完成后可以先核对候选参数和对照页，再按本文第3节在自己的场景测试第106帧。没有测量的内存、显存继续显示 `Not measured`。
