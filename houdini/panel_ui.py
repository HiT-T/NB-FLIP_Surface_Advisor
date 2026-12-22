"""Native Houdini Python Panel for the Polygon Surface Advisor."""

import importlib.util
from pathlib import Path

import hou
from PySide6 import QtCore, QtGui, QtWidgets as W


def _sibling(name):
    path = Path(__file__).with_name(name + ".py")
    spec = importlib.util.spec_from_file_location("nb_flip_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


QT = QtCore.Qt
STATES = {
    "prepared": ("Prepared", "已准备"), "not_run": ("Prepared", "已准备"),
    "not_started": ("Ready to render", "待开始试渲"),
    "pending": ("Pending", "等待中"), "queued": ("Queued", "已排队"),
    "running": ("Rendering", "试渲中"), "stopping": ("Stopping", "正在停止"),
    "cancelled": ("Stopped", "已停止"), "canceled": ("Stopped", "已停止"),
    "complete": ("Complete", "已完成"), "completed": ("Complete", "已完成"),
    "partial": ("Partially complete", "部分完成"), "failed": ("Failed", "失败"),
    "pass": ("Pass", "通过"), "fail": ("Fail", "未通过"),
    "uncertain": ("Uncertain", "待定"), "unavailable": ("Unavailable", "不可用"),
    "unreviewed": ("Awaiting review", "待评估"),
}
ROLES = {"cost": ("Cost", "成本"), "detail": ("Detail", "细节"), "balanced": ("Balanced", "折中")}
ROLE_HELP = {
    "cost": ("Cost · Fastest eligible total time; cache breaks a time tie.", "成本 · 达标组中总用时最短，时间并列时选缓存小的。"),
    "detail": ("Detail · Highest supported visual tier within the budget.", "细节 · 预算内有证据支持的最高视觉档。"),
    "balanced": ("Balanced · A higher visual tier within the extra time and cache allowances.",
                 "折中 · 在允许增加的时间和缓存范围内优先提升视觉档。"),
}


class AdvisorPanel(W.QWidget):
    def __init__(self, bridge=None, parent=None):
        super().__init__(parent)
        self.bridge = bridge if bridge is not None else _sibling("panel_bridge")
        theme = _sibling("panel_style")
        self.settings = QtCore.QSettings("NB-FLIP", "Surface Advisor")
        self.chinese = self.settings.value("panel/language", "en") == "zh"
        self.translations = []
        self.paths = {}
        self.manifest = None
        self.data = {}
        self.rows = {}
        self.preview_file = None
        self.preview_image = QtGui.QPixmap()
        self.preparing = False
        self.timer = QtCore.QTimer(self, interval=1500)
        self.timer.timeout.connect(self.refresh)

        root = W.QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.masthead = header = theme.Masthead()
        self.bind(header.set_title, "Surface Advisor", "液面重建顾问")
        self.language = W.QComboBox()
        self.language.addItems(["English", "中文"])
        self.language.setCurrentIndex(int(self.chinese))
        self.bind(self.language.setAccessibleName, "Panel language", "面板语言")
        self.language.currentIndexChanged.connect(self._change_language)
        header.language_box.addWidget(self.language)
        root.addWidget(header)
        self.tabs = W.QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setExpanding(False)
        self.tabs.setObjectName("advisorNavigation")
        root.addWidget(self.tabs, 1)
        self.setup = W.QWidget()
        self.results = W.QWidget()
        scroll = W.QScrollArea(frameShape=W.QFrame.Shape.NoFrame, widgetResizable=True)
        scroll.setWidget(self.setup)
        self.tabs.addTab(scroll, "")
        self.tabs.addTab(self.results, "")
        self.bind(lambda text: self.tabs.setTabText(0, text), "Shot setup", "镜头设置")
        self.bind(lambda text: self.tabs.setTabText(1, text), "Trial results", "试渲结果")
        self._build_setup()
        self._build_results()
        self.notice = W.QLabel(wordWrap=True)
        self.notice.setObjectName("statusMessage")
        self.notice.setTextFormat(QT.TextFormat.PlainText)
        self.notice.setTextInteractionFlags(QT.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.notice)
        self._use_selection(quiet=True)
        theme.apply(self)
        self._render_state()

    def word(self, english, chinese):
        return chinese if self.chinese else english

    def bind(self, setter, english, chinese):
        self.translations.append((setter, english, chinese))
        setter(self.word(english, chinese))

    def _change_language(self, index):
        self.chinese = bool(index)
        self.settings.setValue("panel/language", "zh" if self.chinese else "en")
        for setter, en, zh in self.translations:
            setter(self.word(en, zh))
        self._table_rows()
        self._render_state()

    def _button(self, en, zh, slot):
        button = W.QPushButton()
        self.bind(button.setText, en, zh)
        button.clicked.connect(slot)
        return button

    def _row(self, form, names, field):
        label = W.QLabel()
        self.bind(label.setText, *names)
        form.addRow(label, field)
        buddy = field if isinstance(field, W.QWidget) else field.itemAt(0).widget()
        label.setBuddy(buddy)
        self.bind(buddy.setAccessibleName, *names)

    def _path(self, form, key, names, category, placeholder=None):
        row = W.QHBoxLayout()
        row.setSpacing(4)
        line = W.QLineEdit()
        if placeholder:
            self.bind(line.setPlaceholderText, *placeholder)
        self.paths[key] = line
        row.addWidget(line)
        pick = W.QToolButton()
        pick.setText("…")
        self.bind(pick.setToolTip, "Choose " + names[0], "选择" + names[1])
        self.bind(pick.setAccessibleName, "Choose " + names[0], "选择" + names[1])
        pick.clicked.connect(lambda: self._pick(key, category, names))
        row.addWidget(pick)
        self._row(form, names, row)

    def _pick(self, key, category, names):
        types = {"pfs_path": "particlefluidsurface::3.0", "cache_path": "filecache::2.0"}
        options = {"title": self.word(*names), "node_type_filter": category}
        starting = self.paths[key].text().strip()
        if starting:
            options["initial_node"] = hou.node(starting)
        if key in types:
            options["custom_node_filter_callback"] = lambda n: n.type().name() == types[key]
        path = hou.ui.selectNode(**options)
        if path:
            self.paths[key].setText(path)

    def _use_selection(self, checked=False, quiet=False):
        nodes = list(hou.selectedNodes())
        pfs = [n for n in nodes if n.type().name() == "particlefluidsurface::3.0"]
        caches = [n for n in nodes if n.type().name() == "filecache::2.0"]
        if len(pfs) == 1 and not caches:
            connected = pfs[0].input(0)
            if connected and connected.type().name() == "filecache::2.0":
                caches = [connected]
        if len(pfs) == 1 and len(caches) == 1:
            self.paths["pfs_path"].setText(pfs[0].path())
            self.paths["cache_path"].setText(caches[0].path())
            self.notice.clear()
        elif not quiet:
            self.notice.setText(self.word("Select one PFS template and its simulation File Cache in the network.",
                                          "请在节点网络中选中一个 PFS 模板及其模拟 File Cache。"))

    def _form(self):
        form = W.QFormLayout()
        form.setFieldGrowthPolicy(W.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(W.QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setVerticalSpacing(8)
        return form

    def _section(self, owner, heading, button=None):
        card = W.QFrame()
        card.setObjectName("sectionCard")
        body = W.QVBoxLayout(card)
        body.setContentsMargins(14, 11, 14, 14)
        body.setSpacing(9)
        head = W.QHBoxLayout()
        title = W.QLabel(objectName="sectionTitle")
        self.bind(title.setText, *heading)
        head.addWidget(title, 1)
        if button:
            head.addWidget(button)
        body.addLayout(head)
        owner.addWidget(card)
        return body

    def _build_setup(self):
        layout = W.QVBoxLayout(self.setup)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(10)
        use = self._button("Use selection", "读取选中节点", self._use_selection)
        use.setObjectName("linkAction")
        scene = self._section(layout, ("Scene inputs", "场景输入"), use)
        form = self._form()
        scene.addLayout(form)
        self._path(form, "cache_path", ("Simulation cache", "模拟缓存"), hou.nodeTypeFilter.Sop,
                   ("Simulation File Cache SOP", "模拟使用的 File Cache SOP"))
        self._path(form, "pfs_path", ("PFS template", "PFS 模板"), hou.nodeTypeFilter.Sop,
                   ("Particle Fluid Surface SOP", "Particle Fluid Surface SOP"))
        self._path(form, "render_node", ("Karma ROP", "Karma 渲染节点"), hou.nodeTypeFilter.Rop)
        self.paths["render_node"].setText("/out/karma1")
        trials = self._section(layout, ("Trial settings", "试渲设置"))
        form = self._form()
        trials.addLayout(form)
        row = W.QHBoxLayout()
        self.frame = W.QSpinBox()
        self.frame.setRange(-999999, 999999)
        self.frame.setValue(int(hou.frame()))
        row.addWidget(self.frame)
        row.addWidget(self._button("Use current", "取当前帧", lambda: self.frame.setValue(int(hou.frame()))))
        row.addStretch()
        self._row(form, ("Preview frame", "试渲帧"), row)
        self.budget = W.QSpinBox()
        self.budget.setRange(1, 9999)
        self.budget.setValue(8)
        self._row(form, ("Trial budget", "试渲组数上限"), self.budget)
        self.advanced_toggle = W.QToolButton(checkable=True)
        self.advanced_toggle.setToolButtonStyle(QT.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.advanced_toggle.setArrowType(QT.ArrowType.RightArrow)
        self.bind(self.advanced_toggle.setText, "Parameters and limits", "候选参数与预算")
        trials.addWidget(self.advanced_toggle, alignment=QT.AlignmentFlag.AlignLeft)
        advanced = W.QWidget()
        extra = self._form()
        advanced.setLayout(extra)
        extra.setContentsMargins(0, 0, 0, 4)
        trials.addWidget(advanced)
        advanced.hide()
        self.advanced_toggle.toggled.connect(advanced.setVisible)
        self.advanced_toggle.toggled.connect(lambda open_: self.advanced_toggle.setArrowType(
            QT.ArrowType.DownArrow if open_ else QT.ArrowType.RightArrow))
        self._path(extra, "render_object_path", ("Liquid render object", "液面渲染对象"), hou.nodeTypeFilter.Obj,
                   ("Auto-detect from shot", "从镜头自动识别"))
        self.scale_bounds = self._range_row(extra, ("Voxel Scale", "体素尺度"), (0.25, 2.0), 0.000001, 999.0)
        self.adt_bounds = self._range_row(extra, ("Adaptivity", "自适应减面"), (0, 0.1), 0, 1)
        self.requested = W.QLineEdit()
        self.requested.setPlaceholderText("0.75, 0.005; 0.875, 0.02")
        self._row(extra, ("Include configurations", "指定参试参数组"), self.requested)
        self.roi = W.QLineEdit()
        self.bind(self.roi.setPlaceholderText, "Left, top, right, bottom (0–1)", "左，上，右，下（0–1）")
        self._row(extra, ("Focus region", "重点区域"), self.roi)
        self.target = W.QSpinBox()
        self.target.setRange(0, 999999)
        self.bind(self.target.setSpecialValueText, "Preview frame count", "使用试渲帧数")
        self._row(extra, ("Delivery frames", "成片帧数"), self.target)
        self.time_limit = self._limit(extra, ("Time limit (s)", "总用时上限（秒）"))
        self.cache_limit = self._limit(extra, ("Cache limit (MB)", "缓存上限（MB）"))
        self.alpha = W.QCheckBox()
        self.bind(self.alpha.setText, "Alpha contains only the liquid", "确认 Alpha 仅覆盖液体")
        self.bind(self.alpha.setToolTip, "Enable only when the render alpha isolates the liquid object.",
                  "仅在渲染 Alpha 能单独表示液体时勾选。")
        extra.addRow(self.alpha)
        self.run_button = self._button("Prepare and render previews", "准备并开始试渲", self._start)
        self.run_button.setObjectName("primaryAction")
        self.load_button = self._button("Open existing run…", "打开已有试渲…", self._load)
        actions = W.QHBoxLayout()
        actions.addWidget(self.run_button)
        actions.addWidget(self.load_button)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addStretch()

    def _range_row(self, form, names, defaults, minimum, maximum):
        row = W.QHBoxLayout()
        fields = []
        for i, value in enumerate(defaults):
            if i:
                row.addWidget(W.QLabel("–"))
            field = W.QDoubleSpinBox(decimals=6, minimum=minimum, maximum=maximum)
            field.setSingleStep(0.05 if names[0] == "Voxel Scale" else 0.005)
            field.setValue(value)
            self.bind(field.setAccessibleName, f"{names[0]} {'maximum' if i else 'minimum'}",
                      names[1] + ("最大值" if i else "最小值"))
            row.addWidget(field)
            fields.append(field)
        self._row(form, names, row)
        return fields

    def _limit(self, form, names):
        field = W.QDoubleSpinBox(decimals=3, minimum=0, maximum=999999999)
        self.bind(field.setSpecialValueText, "No limit", "不限")
        self._row(form, names, field)
        return field

    def _build_results(self):
        layout = W.QVBoxLayout(self.results)
        layout.setContentsMargins(16, 10, 16, 12)
        layout.setSpacing(6)
        toolbar = W.QHBoxLayout()
        self.status_text = W.QLabel(objectName="sectionTitle")
        self.status_text.setWordWrap(True)
        toolbar.addWidget(self.status_text, 1)
        self.restore = self._button("Open run…", "打开已有记录…", self._load)
        self.restore.setObjectName("linkAction")
        toolbar.addWidget(self.restore)
        layout.addLayout(toolbar)
        self.progress = W.QProgressBar(textVisible=True)
        layout.addWidget(self.progress)
        self.shot = W.QLabel(wordWrap=True)
        self.shot.setObjectName("metaText")
        self.shot.setTextFormat(QT.TextFormat.PlainText)
        self.shot.setTextInteractionFlags(QT.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.shot)
        self.result_split = split = W.QSplitter(QT.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(6)
        layout.addWidget(split, 1)
        stage = W.QFrame(objectName="sectionCard")
        stage_layout = W.QVBoxLayout(stage)
        stage_layout.setContentsMargins(1, 1, 1, 1)
        stage_layout.setSpacing(0)
        self.image = W.QLabel(alignment=QT.AlignmentFlag.AlignCenter, objectName="previewPlate")
        self.image.setMinimumSize(1, 38)
        self.image.setWordWrap(True)
        self.image.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Ignored)
        self.image.installEventFilter(self)
        self.bind(self.image.setAccessibleName, "Rendered image of the selected trial", "当前所选方案的渲染图")
        stage_layout.addWidget(self.image, 1)
        self.preview_title = W.QLabel(objectName="plateTitle", wordWrap=True)
        self.preview_title.setMargin(6)
        stage_layout.addWidget(self.preview_title)
        split.addWidget(stage)

        listing = W.QWidget(objectName="trialList")
        list_layout = W.QVBoxLayout(listing)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.setSpacing(5)
        shortcuts = W.QHBoxLayout()
        shortcuts.setSpacing(4)
        trials_title = W.QLabel(objectName="sectionTitle")
        self.bind(trials_title.setText, "Trials", "参数组")
        shortcuts.addWidget(trials_title, 1)
        self.role_buttons = {}
        for role, names in ROLES.items():
            button = self._button(*names, lambda click=False, r=role: self._jump_role(r))
            button.setObjectName("roleShortcut")
            button.setProperty("role", role)
            self.bind(button.setToolTip, *ROLE_HELP[role])
            shortcuts.addWidget(button)
            self.role_buttons[role] = button
        list_layout.addLayout(shortcuts)
        self.table = W.QTableWidget(0, 6)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(W.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setHorizontalScrollMode(W.QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(max(20, self.table.fontMetrics().height() + 8))
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Fixed)
        self.table.horizontalHeader().setDefaultAlignment(QT.AlignmentFlag.AlignLeft | QT.AlignmentFlag.AlignVCenter)
        self.table.viewport().installEventFilter(self)
        self.table.itemSelectionChanged.connect(self._selected)
        self.bind(self.table.setAccessibleName, "Trial configurations", "试渲参数组")
        list_layout.addWidget(self.table, 1)
        split.addWidget(listing)
        split.setSizes([310, 220])
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        self.apply_button = self._button("Apply to scene", "应用到场景", self._apply)
        self.apply_button.setObjectName("primaryAction")
        self.bind(self.apply_button.setToolTip, "Activate this trial’s surface and output cache in the source HIP.",
                  "在原 HIP 中激活所选组的液面与输出缓存节点。")
        actions = W.QHBoxLayout()
        layout.addLayout(actions)
        self.report_button = self._button("Full comparison", "查看完整对照", lambda: self._open("report_path"))
        self.log_button = self._button("Run log", "运行日志", lambda: self._open("log_path"))
        self.log_button.setObjectName("linkAction")
        self.stop_button = self._button("Stop", "停止", self._cancel)
        self.retry_start = self._button("Start prepared run", "开始已准备的试渲", self._start_prepared)
        for btn in (self.report_button, self.log_button, self.retry_start, self.stop_button):
            actions.addWidget(btn)
        actions.addStretch()
        actions.addWidget(self.apply_button)
        self._table_rows()

    def _options(self):
        values = {key: field.text().strip() for key, field in self.paths.items() if field.text().strip()}
        if not all(values.get(key) for key in ("cache_path", "pfs_path", "render_node")):
            raise ValueError(self.word("Choose a simulation cache, PFS template and Karma ROP.",
                                       "请选择模拟缓存、PFS 模板和 Karma 渲染节点。"))
        values.update(frames=[self.frame.value()], trial_budget=self.budget.value(),
                      scale_range=tuple(w.value() for w in self.scale_bounds),
                      adaptivity_range=tuple(w.value() for w in self.adt_bounds),
                      liquid_only_alpha=self.alpha.isChecked())
        if self.requested.text().strip():
            try:
                pairs = [tuple(float(v) for v in group.split(","))
                         for group in self.requested.text().replace("；", ";").replace("，", ",").split(";")]
                if any(len(pair) != 2 for pair in pairs):
                    raise ValueError
            except ValueError:
                raise ValueError(self.word("Enter scale, adaptivity pairs separated by a semicolon.",
                                           "每组填写尺度和减面值，用逗号分隔，两组之间用分号。")) from None
            values["requested_configs"] = pairs
        if self.roi.text().strip():
            try:
                roi = [float(v) for v in self.roi.text().replace("，", ",").split(",")]
                if len(roi) != 4 or not (0 <= roi[0] < roi[2] <= 1 and 0 <= roi[1] < roi[3] <= 1):
                    raise ValueError
            except ValueError:
                raise ValueError(self.word("Enter a focus rectangle as left, top, right, bottom in 0–1.",
                                           "重点区域填写左、上、右、下四个 0–1 数值，右和下应大于左和上。")) from None
            values["focus_region"] = roi
        for key, field in (("target_frame_count", self.target), ("max_total_seconds", self.time_limit),
                           ("max_cache_mb", self.cache_limit)):
            if field.value() > 0:
                values[key] = field.value()
        return values

    def _start(self):
        try:
            options = self._options()
        except ValueError as exc:
            self.notice.setText(str(exc))
            return
        self.preparing = True
        self._render_state()
        self.notice.setText(self.word("Preparing the shot in Houdini…", "正在 Houdini 中准备镜头…"))
        # HOM scene operations run in Houdini's UI thread. The actual Karma jobs run in child processes.
        dispatch = QtCore.QTimer(self, singleShot=True)
        dispatch.timeout.connect(lambda: self._prepare(options))
        dispatch.timeout.connect(dispatch.deleteLater)
        dispatch.start(0)

    def _prepare(self, options):
        try:
            manifest = str(self.bridge.prepare(**options))
            snapshot = self.bridge.snapshot(manifest)
            self.manifest = manifest
            self._update(snapshot)
            self.tabs.setCurrentIndex(1)
            self._start_prepared()
        except Exception as exc:
            self.notice.setText(str(exc))
        finally:
            self.preparing = False
            self._render_state()

    def _start_prepared(self):
        try:
            self.bridge.start(self.manifest)
            self.notice.clear()
        except Exception as exc:
            self.notice.setText(str(exc))
        self.refresh()

    def _load(self):
        initial = str(Path(self.manifest).parent if self.manifest else
                      Path(__file__).resolve().parents[1] / "NB-FLIP_advisor_runs")
        path, _ = W.QFileDialog.getOpenFileName(self, self.word("Open an Advisor run", "打开已有试渲"),
                                                initial, "Advisor (advisor.json);;JSON (*.json)")
        if path:
            self.open_manifest(path)

    def open_manifest(self, path):
        try:
            snapshot = self.bridge.snapshot(str(path))
        except Exception as exc:
            self.notice.setText(str(exc))
            return False
        self.manifest = str(snapshot["manifest_path"])
        self.notice.clear()
        self._update(snapshot)
        self.tabs.setCurrentIndex(1)
        return True

    def refresh(self):
        if not self.manifest:
            return
        try:
            self._update(self.bridge.snapshot(self.manifest))
        except Exception as exc:
            self.notice.setText(str(exc))

    def _update(self, snapshot):
        new_results = (self.data.get("active") and not snapshot["active"]
                       or self.data.get("manifest_path") != snapshot["manifest_path"])
        self.data = snapshot
        self._table_rows(reset_selection=new_results)
        self._render_state()
        if snapshot["active"]:
            if not self.timer.isActive():
                self.timer.start()
        else:
            self.timer.stop()
        if snapshot.get("errors"):
            self.notice.setText(snapshot["errors"][0])
            self.notice.setToolTip("\n".join(snapshot["errors"]))
        else:
            self.notice.setToolTip("")

    def _cancel(self):
        try:
            self.bridge.cancel(self.manifest)
            self.refresh()
            self.notice.setText(self.word("Stop requested. The current frame may finish first.",
                                          "已请求停止，当前帧可能会先完成。"))
        except Exception as exc:
            self.notice.setText(str(exc))

    def _selection(self):
        item = self.table.item(self.table.currentRow(), 0)
        return self.rows.get(item.data(QT.ItemDataRole.UserRole)) if item else None

    def _jump_role(self, role):
        cid = self.data.get("roles", {}).get(role)
        if cid in self.rows:
            self.table.selectRow(list(self.rows).index(cid))

    def _table_rows(self, reset_selection=False):
        headers = [("Scale", "尺度"), ("Adaptivity", "减面"), ("Review", "评估"),
                   ("Time (s)", "用时（秒）"), ("Cache", "缓存"), ("Role", "推荐")]
        self.table.setHorizontalHeaderLabels([self.word(*h) for h in headers])
        self.table.horizontalHeaderItem(3).setToolTip(self.word("Reconstruction + rendering time in seconds.",
                                                               "重建与渲染的合计用时，单位为秒。"))
        self.table.horizontalHeaderItem(5).setToolTip("\n".join(self.word(*h) for h in ROLE_HELP.values()))
        if not self.data:
            self._size_columns()
            return
        keep = self._selection()
        rows = self.data["candidates"]
        current = (None if reset_selection else (keep or {}).get("id")) or self.data.get("selected_id")
        role_ids = self.data.get("roles") or {}
        default_id = role_ids.get("balanced") or role_ids.get("detail") or role_ids.get("cost")
        ids = [c["id"] for c in rows]
        if current not in ids:
            current = default_id if default_id in ids else next(
                (r["id"] for r in rows if r.get("preview_path")), ids[0] if ids else None)
        self.rows = {c["id"]: c for c in rows}
        blocker = QtCore.QSignalBlocker(self.table)
        self.table.setRowCount(len(rows))
        for index, c in enumerate(rows):
            raw = c["state"]
            grade = self.word(*STATES.get(raw, (raw, raw)))
            if c.get("tier") is not None and raw == "pass":
                grade = self.word("Tier {}", "{} 档").format(c["tier"])
            roles = "\n".join(self.word(*ROLES[r]) for r in c["roles"] if r in ROLES)
            lines = max(1, len(c["roles"]))
            self.table.setRowHeight(index, max(self.table.verticalHeader().defaultSectionSize(),
                                                self.table.fontMetrics().lineSpacing() * lines + 6))
            size = c.get("cache_bytes")
            time = c.get("total_seconds")
            estimates = c.get("projected")
            cost_values = ["—" if time is None else f"{time:.2f}",
                           "—" if size is None else f"{size / 1_000_000:.2f} MB"]
            if estimates:
                cost_values = ["≈ " + v if v != "—" else v for v in cost_values]
            cells = [f'{c["scale"]:.6g}', f'{c["adaptivity"]:.6g}', grade, *cost_values, roles or "—"]
            for col, value in enumerate(cells):
                item = W.QTableWidgetItem(value)
                item.setData(QT.ItemDataRole.UserRole, c["id"])
                if col == 3:
                    item.setToolTip(self.word("Surface processing + rendering", "液面重建与渲染用时之和"))
                if c.get("reason") and col == 2:
                    item.setToolTip(c["reason"])
                if col == 5 and roles:
                    item.setToolTip("\n".join(self.word(*ROLE_HELP[r]) for r in c["roles"] if r in ROLE_HELP))
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                    swatch = QtGui.QPixmap(8, 8)
                    color = {"cost": "#bfbdbb", "detail": "#ecebea", "balanced": "#dfb69e"}
                    swatch.fill(QtGui.QColor(color[c["roles"][0]]))
                    item.setIcon(QtGui.QIcon(swatch))
                self.table.setItem(index, col, item)
            if c["id"] == current:
                self.table.selectRow(index)
        del blocker
        self._size_columns()
        self._selected()

    def _size_columns(self):
        header = self.table.horizontalHeader()
        widths = []
        for col in range(self.table.columnCount()):
            label = self.table.horizontalHeaderItem(col)
            if label is None:
                return
            text_width = header.fontMetrics().horizontalAdvance(label.text())
            widths.append(max(self.table.sizeHintForColumn(col), text_width) + 6)
        extra = max(0, self.table.viewport().width() - sum(widths))
        increase, remainder = divmod(extra, len(widths))
        for col, width in enumerate(widths):
            self.table.setColumnWidth(col, width + increase + int(col < remainder))

    def _render_state(self):
        active = self.data.get("active", False)
        self.run_button.setEnabled(not active and not self.preparing)
        self.load_button.setEnabled(not active and not self.preparing)
        self.restore.setEnabled(not active and not self.preparing)
        state = self.data.get("status", "")
        if self.data:
            frames = ", ".join(str(n) for n in self.data.get("frames", []))
            status = self.word(*STATES.get(state, (state, state)))
            self.status_text.setText(self.word("Frame {}  ·  {}", "帧 {}  ·  {}").format(frames, status))
        else:
            self.status_text.setText(self.word("Open a run or render previews from Shot setup.",
                                               "打开已有记录，或在镜头设置中开始试渲。"))
        self.shot.setText("   ·   ".join(filter(None, [self.data.get("camera_path"),
                                                        self.data.get("render_object_path")])))
        self.shot.setVisible(bool(self.shot.text()))
        self.stop_button.setVisible(active)
        self.stop_button.setEnabled(state != "stopping")
        retry = state in ("failed", "partial", "cancelled", "canceled")
        self.retry_start.setText(self.word("Retry previews", "重新试渲") if retry else
                                 self.word("Start prepared run", "开始已准备的试渲"))
        self.retry_start.setVisible(bool(self.data) and
                                   (retry or state in ("prepared", "not_run", "not_started", "pending")) and not active)
        self.report_button.setEnabled(self._has_file("report_path"))
        self.log_button.setEnabled(self._has_file("log_path"))
        self.progress.setVisible(active)
        for role, button in self.role_buttons.items():
            button.setEnabled(self.data.get("roles", {}).get(role) in self.rows)
        if active:
            rows = self.data["candidates"]
            done = sum(c["completed"] for c in rows)
            count = sum(c["expected"] for c in rows)
            self.progress.setRange(0, count)
            self.progress.setValue(done)
            self.progress.setFormat(self.word("%v / %m frame previews", "%v / %m 张预览"))
        self._selected()

    def _has_file(self, key):
        value = self.data.get(key)
        return bool(value and Path(value).is_file())

    def _selected(self):
        row = self._selection() or {}
        if row:
            self.masthead.set_configuration(row["scale"], row["adaptivity"])
            text = self.word("Voxel Scale {scale:.6g}    ·    Adaptivity {adaptivity:.6g}",
                             "体素尺度 {scale:.6g}    ·    自适应减面 {adaptivity:.6g}").format(**row)
            if row.get("source") == "fine_reference":
                text += self.word("    ·    Fine reference", "    ·    细参考")
            self.preview_title.setText(text)
        self.preview_title.setVisible(bool(row))
        path = row.get("preview_path")
        if path != self.preview_file:
            self.preview_image = QtGui.QPixmap(str(path)) if path else QtGui.QPixmap()
            self.preview_file = path
        self._fit_image()
        self.apply_button.setEnabled(bool(row.get("can_apply")) and not self.data.get("active"))

    def _fit_image(self):
        if self.preview_image.isNull():
            if not self.manifest:
                caption = self.word("Open a run to inspect its renders.", "打开试渲记录可查看画面。")
            elif self.data.get("active"):
                caption = self.word("Waiting for this preview…", "等待该组的渲染图…")
            elif self.data.get("status") in ("complete", "completed") and not self.rows:
                caption = self.word("No trials available for inspection. See the full comparison.",
                                    "没有可供查看的参数组，请打开完整对照。")
            else:
                caption = self.word("No render available for this trial.", "当前参数组暂无渲染图。")
            self.image.setText(caption)
        else:
            pixmap = self.preview_image.scaled(self.image.contentsRect().size(), QT.AspectRatioMode.KeepAspectRatio,
                                                QT.TransformationMode.SmoothTransformation)
            self.image.setPixmap(pixmap)

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.Type.Resize:
            if watched is getattr(self, "image", None):
                self._fit_image()
            elif hasattr(self, "table") and watched is self.table.viewport():
                self._size_columns()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "result_split"):
            wide = event.size().width() >= 980
            orientation = QT.Orientation.Horizontal if wide else QT.Orientation.Vertical
            if self.result_split.orientation() != orientation:
                self.result_split.setOrientation(orientation)
                self.result_split.setStretchFactor(1, 1 if wide else 0)
                width = max(1, self.result_split.width())
                left = round(width * 0.58)
                self.result_split.setSizes([left, width - left] if wide else [310, 220])

    def _apply(self):
        row = self._selection()
        if not row or not row.get("can_apply"):
            return
        try:
            result = self.bridge.apply(self.manifest, row["id"])
            self.refresh()
            self.notice.setText(self.word("Active output: {}", "已激活输出：{}").format(result["cache_node_path"]))
        except Exception as exc:
            self.notice.setText(str(exc))

    def _open(self, key):
        value = self.data.get(key)
        if value and QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(value))):
            return
        self.notice.setText(self.word("Could not open this file.", "无法打开该文件。"))


def create_panel():
    return AdvisorPanel()
