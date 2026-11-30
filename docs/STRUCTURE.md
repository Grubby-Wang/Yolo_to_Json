# 项目结构说明（YoloToJson v1.3.7.0）

> 本文由接管时的实测结果整理，不是对 README 的复述。行号对应 `master_cr`，随阶段 1/2 的改动更新。
> 校验方式见文末「验证基线」。

## 1. 一句话定位

tkinter 桌面工具，把 YOLO 检测标注（`class_id cx cy w h`，归一化）转换成 LabelMe JSON；
附带两个独立工具窗口：**图像裁切** 与 **YOLO 标注**。纯 Python，唯一第三方依赖 Pillow，
用 PyInstaller 打包成单文件 `YoloToJson.exe`（约 29.7 MB，无控制台）。

| 项 | 实际值（已实测） |
|---|---|
| 版本 | `1.3.7.0`，`main.py` 的 `VERSION` 为唯一代码源 |
| Python | 3.14.4（`C:\Python314\python.exe`） |
| Pillow | 12.2.0 |
| PyInstaller | 6.20.0 |
| GUI | tkinter + ttk（`clam` 主题） |
| 分支 | `master_cr`（与 `origin/master_cr` 同步），另有 `main` |
| 代码量 | 14 个模块，共 4361 行；测试 8 个文件 1213 行 |
| 自动化测试 | 113 个用例（`tests/`，pytest），见 README「运行测试」 |

## 2. 目录结构

```
Yolo_to_json/
├── main.py                 806 行  主窗口 + 应用装配 + 转换生命周期
├── converter_worker.py     148 行  后台转换线程（queue → 主线程回调）
├── yolo_to_json.py         242 行  转换核心逻辑（无 GUI 依赖）
├── settings_manager.py     292 行  config.ini 持久化（含旧编码迁移）
├── lang.py                 315 行  i18n：中文/英文文案 + tr()
├── class_manager.py        300 行  类别映射表格组件（主窗口/标注器共用）
├── viewer_base.py          352 行  图像浏览基类（位图缓存/缩放/导航/坐标换算）
├── cropper_window.py       602 行  裁切工具窗口
├── image_cropper.py        158 行  裁切核心逻辑 + Region 归一化矩形
├── annotator_window.py    1416 行  标注工具窗口（框编辑/撤销/列表/筛选/删除/后台扫描/统计总览）
├── yolo_annotation.py      139 行  YOLO txt 读写 + classes.txt + 统计汇总（summarize_boxes）
├── ui_theme.py              50 行  颜色/字体/调色板常量（全项目唯一来源）
├── ui_kit.py                83 行  模态对话框基类 + 焦点恢复 + 回调队列排空
├── constants.py             16 行  图像扩展名等共享常量
├── tests/                 1213 行  pytest：核心逻辑 / 配置 / i18n / GUI / 标注器交互 / 结构约束 / 统计
├── build.spec                     PyInstaller 配置（hiddenimports 手写清单）
├── version_info.txt               Windows 版本资源（1.3.7.0）
├── requirements.txt               Pillow, pyinstaller
├── requirements-dev.txt           测试依赖（-r requirements.txt + pytest）
├── pytest.ini                     testpaths = tests
├── config.ini                     运行期生成的用户配置（.gitignore，未入库）
├── icon/                           main_label.ico / main_label.png（打包用）
├── docs/                           项目结构说明、优化清单、历史计划、界面截图（images/）
├── .vscode/                        launch.json（4 种调试）、settings.json
├── build/                          PyInstaller 中间产物（.gitignore）
├── dist/                           YoloToJson.exe（.gitignore）
└── __pycache__/                   Python 字节码（.gitignore）
```

## 3. 分层与依赖

依赖方向严格单向，核心层不 import UI：

```
                    main.py  ──────────────┐
                   /   |    \              │
        cropper_window │  annotator_window │
              │        │        │          │
        viewer_base ───┴────────┘          │
              │                            │
   image_cropper   yolo_annotation          │
              │        │                    │
              └───┬────┴────┬───────────────┘
                  │         │
            yolo_to_json  settings_manager  converter_worker
                  │         │
                  └── lang ─┴── ui_theme
```

- **核心层（无 tkinter）**：`yolo_to_json`、`image_cropper`、`yolo_annotation`、`settings_manager`、`converter_worker`、`lang`、`constants`。可被脚本直接调用（已验证）。
- **视图基类**：`viewer_base.ImageViewerBase`，只负责列表/索引/缩放/平移/坐标换算，鼠标事件通过 `on_draw_start/move/end` 钩子下沉到子类；位图按 `(图像, 显示宽, 显示高)` 缓存，拖拽只重画 overlay。
- **窗口层**：`main`（主窗口）、`cropper_window`（`CropWindow`）、`annotator_window`（`AnnotatorWindow`），三者都是 `tk.Toplevel`；`main` 持有 `_crop_win` / `_annot_win` 单例引用。
- **共享组件**：`class_manager.ClassManagerFrame`（两处复用）、`ui_theme`（颜色/字体的唯一来源）、`ui_kit`（`ModalDialog` 基类、`focus_window`、`drain_callbacks`）、`lang.tr()`、`constants.IMAGE_EXTENSIONS`。

### 阶段 3 后的三条「只允许一处」约定

| 内容 | 唯一来源 | 约束 |
|---|---|---|
| 图像扩展名 | `constants.IMAGE_EXTENSIONS` | 视图、裁切、转换器都从这里取；`test_refactor.py` 断言三处是同一对象 |
| 菜单结构 | `main._build_menu()` | 启动与切语言都走它，`_setup_menu` 只创建空菜单 |
| 快捷键绑定 | `annotator_window._bind_keys()` 的 `bindings` 表 | 一次同时绑窗口与画布，`self._shortcuts` 可内省 |
| 颜色/字体 | `ui_theme.py` | 其它模块不得出现 `#RRGGBB` 字面量（测试可扩展为断言） |
| 模态对话框 | `ui_kit.ModalDialog` | 子类只填内容并调用 `_finish()` / `_cancel()` |

### 三个入口与生命周期

| 窗口 | 创建者 | 关闭行为 |
|---|---|---|
| 主窗口 | `main.main()` → `YoloToJsonApp()` | `_on_close` 存窗口几何 + 退出 |
| 裁切工具 | 菜单 工具 → `_open_cropper` | `_on_close` 存几何/输出模式 |
| 标注工具 | 菜单 工具 → `_open_annotator` | `_on_close` 存几何 + 未保存检查 |

## 4. 三条主要数据流

### 4.1 转换（YOLO txt → LabelMe JSON）
```
_start_conversion (main:607)
  → _gather_config + _validate
  → ConversionWorker.start()          [后台线程]
      → yolo_to_json.batch_convert_yolo_to_labelme
          为图像目录建一次 (stem+ext).lower() 索引 → 每 txt 查表
          → yolo_to_json.yolo_to_labelme_json → Pillow 取尺寸 → json.dump
  → root.after(100, _tick_worker)     [主线程轮询]
      → 排空 _callback_queue（进度/日志）
      → worker 结束则 _finish_conversion (main:655)
```
关键约定：worker 不碰任何 tkinter 对象，只往 `queue.Queue` 塞回调闭包；取消靠 `cancel_check()` 逐文件检查。

### 4.2 裁切（归一化框 → 逐图裁切）
`Region(x,y,w,h)` 归一化存储，`to_pixels()` 时按目标图尺寸换算，因此同一个框可套用到不同尺寸的图。
批量走 `BatchCropWorker`（cropper_window:205），逻辑在 `image_cropper.batch_crop`。

### 4.3 标注（编辑 → txt）
```
_open_folder
  → viewer.load_folder()            重新列目录（外部增删文件在此刷新）
  → _start_annotation_scan()        守护线程解析全部 txt → queue.Queue → after() 回填
       _annot_cache: path → boxes   （✓ 标记/筛选/跳转共用）
       期间列表不套用筛选，标题显示「扫描标注 n/total」
  → _refresh_img_list()             建行（换图/保存不再调用它）
换图 → _on_image_changed()
  → parse_yolo_txt；若无框且 .txt 不存在 → _ensure_empty_label() 生成空文件
标注列表双击类别格 → _open_class_editor()
  → 就地 Combobox：选已有名 = 改类（可撤销）；输入新名 = _append_class() 追加类
  → 新类随 classes.txt 在下次保存时落盘，并在标签筛选里出现
统计总览 → _show_stats()
  → 扫描未结束则 after 轮询等待（_open_stats_when_scanned），避免半个文件夹的数字
  → 汇总 _annot_cache（当前图未保存的修改用 viewer.get_boxes() 覆盖）
  → yolo_annotation.summarize_boxes(class_names, boxes) → (rows, total)
  → AnnotationStatsDialog（ModalDialog）：逐标签一行 + Total 行，形状列固定 7 种
画框/移动/缩放 → AnnotatorViewer.on_draw_* → Region 列表
  → _render_overlay_only()          只重画 overlay，位图走缓存
  → _begin/_commit_gesture 维护每图独立撤销栈
  → _save() → write_yolo_txt + 类别变更时写 classes.txt
导航 A/D → _nav_in_filter()         到首/末即停；只移动列表选中行
删除 (Shift+D) → _delete_image() → _do_delete()
  → release_image() 关闭句柄 → 图像与同名 txt 移到 图像目录的上一级/_delete
  → 删除后跳到当前筛选下最近的可见图像（无则清空画布）
```

> 线程约定：工作线程只往 `queue.Queue` 放数据，`self.after()` 与所有控件操作只在主线程执行
> （tkinter 不允许跨线程调用 `after`）。

## 5. 坐标系约定（改动时最容易出错的地方）

| 空间 | 载体 | 换算 |
|---|---|---|
| 图像像素 | `Region.to_pixels()/from_pixels()` | 归一化 × 图像宽高 |
| 画布像素 | `ViewerBase.image_to_canvas / canvas_to_image` | `ix*_scale+_off_x` |
| 视口缩放 | `_scale`（当前）、`_fit_scale`（适配）、`_user_scale`（None=自动适配） | `zoom_at()` 以光标为锚点 |

`Region.label` 存的是 **class_id 的字符串**（标注模块复用裁切模块的 dataclass 的方式）。

## 6. 配置持久化（`config.ini`，`[Settings]` 段）

| 键 | 读取方 | 说明 |
|---|---|---|
| `last_input_dir` / `last_image_dir` / `last_output_dir` | main | 上次路径 |
| `input_mode` | main | `single` / `batch` |
| `class_names` | main / annotator | JSON：`{"0": "defect"}` |
| `conflict_action` | main / cropper | 规范化为 `overwrite` / `skip`（含旧版中文值兼容） |
| `language` | main | `zh` / `en`，默认 `zh` |
| `window_geometry` | main | tkinter geometry 字符串 |
| `crop_*` | cropper | 输出模式/目录/自动保存/几何 |
| `annot_*` | annotator | 自动保存/几何/上次类别 id |
| `delete_remember` / `delete_default_yes` | annotator | 删除确认「不再询问」 |

写入策略：任何 `set_*` 立即整文件重写（`settings_manager._save:37`）。

## 7. 构建与版本号

版本号需同步 **3 处**（当前一致，均为 1.3.7.0）：`main.py:31` 的 `VERSION`、
`version_info.txt` 的 `filevers/prodvers/FileVersion/ProductVersion`、`README.md` 标题与正文。

`build.spec` 用 `hiddenimports` **手写**列出 12 个模块——新增模块若忘记登记，打包后才会在运行时 ImportError。
打包资源靠 `icon/main_label.png`（`datas`）与 `.ico`（`EXE.icon`）；运行期用 `_resource_path()` 兼容 `sys._MEIPASS`。

## 8. 既有约定

- 源文件 UTF-8；`config.ini` 以 UTF-8 读写，读取时依次尝试 `utf-8-sig → gbk`，
  旧编码文件会自动备份（`config.ini.bak_<时间戳>_<原因>`）并迁移为 UTF-8（`settings_manager._read_config_text`）。
- YOLO txt 写入 6 位小数；读取时对 `[0,1]` 越界值做钳制，非法行静默跳过。
- i18n：所有用户可见文案走 `lang.tr(key)`；`tr()` 对缺键/占位符不匹配**只警告不抛异常**
  （缺键返回键名，缺参数返回原始模板），以免一个措辞问题中断界面回调。
- 窗口内新增带文案的控件请用 `_bind_text(widget, key)` 登记，语言切换时由 `_refresh_texts()` 统一重译。
- 颜色/字体统一在 `ui_theme.py`（个别窗口仍写死颜色，见优化清单）。
- 代码注释与文档使用英文，README/界面文案中文优先。

## 9. 验证基线

在本机实测通过的项目，可作为后续改动的回归基线：

1. `python -m pytest`（`tests/`）→ 113 个用例，桌面会话下全通过；无显示环境时 GUI 用例自动跳过。
2. `python -m compileall` 全部 14 模块 → 无语法错误。
3. 隐藏窗口构造真实 GUI：主窗口 / 裁切窗口 / 标注窗口全部创建成功并能干净销毁
   （标题分别为 `YoloToJson — … v1.3.7.0`、`图像裁切工具 — YoloToJson`、`YOLO 标注工具 — YoloToJson`）。
4. 转换链路端到端：640×480 图 + 2 行 txt → JSON 两框，坐标 `[[224,144],[416,144],[416,336],[224,336]]` 正确。
5. 标注读写往返：`parse_yolo_txt → write_yolo_txt` 数值一致（仅格式化位数差异）。
6. 裁切链路：归一化 `(0.1,0.1,0.5,0.5)` → 320×240 输出正确。
7. 性能基线（1500 张图 / 4000×3000 大图）：拖动框 1.0 ms/帧、打开文件夹 43 ms（UI 阻塞）、
   按一次 A/D 12–24 ms、后台扫描 1500 张 ≈0.29 s。回归：`tests/test_annotator_flows.py`。
7. 疑似「PIL 占用图像文件导致 Shift+D 删除失败」**已排除**：jpg/png/bmp/tif 在图像对象存活时 `shutil.move` 均成功，不存在文件锁。
8. 旧版 GBK `config.ini` 不再导致启动崩溃：临时目录实测可正常启动、取值正确并自动迁移为 UTF-8。

## 10. 结构债状态（详见 `docs/OPTIMIZATION_BACKLOG.md`）

阶段 1–3 已关闭的项目：扩展名 3 处硬编码、菜单两份、模态对话框样板 5 处、巨型方法、
键位双绑、重复小工具、`remove_path` 精确匹配、颜色字面量 —— 均已收敛到唯一来源
（见 §3「只允许一处」表），由 `tests/test_refactor.py` 约束。

仍未做（不影响使用）：

- `class_manager.ClassManagerFrame.__init__`（46 行）未拆，拆分收益小。
- 每次设置变更仍整文件重写 `config.ini`（本地盘无感）。
- 两个窗口的 `_open_folder` 主体各自实现（业务差异大于共性）。
- 统计总览的 7 个形状列中除 `rectangle` 外恒为 0 —— 属于为将来分割/关键点标注预留的展示位。
