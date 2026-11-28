# NatureStyle —— 用 Origin MCP 画 Nature 风格图

- `STYLE.md` —— 风格规范（尺寸、字体、线条、颜色、标注规则和每种图的规则）。**以它为准。**
- `nature_style.py` —— 通用的 `Figure`（版式、边框、刻度、字体、面板字母、导出）和 17 个绘图预设，通过 originlab-mcp 驱动 Origin。生成绘图指令只用 Python 标准库，运行时需要 Python 的 `mcp` 客户端包。
- `plot_batch.py` —— **批量画图命令**。每个 Origin 实例整批复用一个 MCP 会话，支持 `--workers` 独立并行、失败重试和 `batch_log.csv`。
- `origin_worker.py` —— `plot_batch.py` 用来启动独立 Origin 实例的 MCP 入口。
- `benchmarks/` —— 本机测试的计时和图件一致性记录。
- `setup_env.py` —— 用并排的精简 MCP 副本时，在新电脑上一键安装（见下）。
- `plot_trial.py` —— **回归测试**：从 `SimData` 每类固定抽 3 个文件（共 54 张）批量画一遍，改了预设或公共样式后用它检查有没有改坏别的图。`python plot_trial.py` 画全部，`python plot_trial.py weibull ta` 只画几类，可加 `--workers 2`；输出在 `_trial/`（不进 git，可随时删）。
- `demo_figures.py` —— 用 `SimData` 的模拟数据画五张示例图，覆盖全部 17 个预设。
- `REFERENCES.md` —— 每种预设对应的 *Nature* 正刊参考图（文章、图号、图注要点）。
- `examples/` —— 示例图输出（PNG 600 dpi、PDF）。生成的 .opju 工程含本机绝对路径，不放进仓库，运行 `demo_figures.py` 会在本地重新生成。
- `palettes/` —— 发散色标 `BlueWhiteRed.PAL`（ColorBrewer RdBu）和 `Viridis.PAL`。
- `_work/`、`_trial/` —— 运行时生成的中间 CSV 和回归测试输出，不进 git，可随时删除。

## 运行环境

需要 **Windows + Origin**（在 Origin 2021 上验证过）。MCP 服务有两种用法：

**A. 用并排的精简副本（适合搬到新电脑）**：把这几个文件夹并排放好，路径任意（中文、空格都行）：

```text
任意文件夹\
├── NatureStyle\      本文件夹（_work\ 和 examples\ 不用复制，运行时自动生成）
├── originlab-mcp\    精简的 MCP 服务代码（不要复制里面的 .venv\）
└── SimData\          示例数据（只画自己的数据时可以不带）
```

装好 **Python 3.10 以上**，在 `NatureStyle` 里运行一次：

```powershell
python setup_env.py
```

它会在 `originlab-mcp\.venv` 建虚拟环境，装好 MCP 服务和测试过的依赖版本（要联网），然后自检。文件夹挪了位置就再运行一次。

**B. 用单独安装的 MCP 服务**（例如 MCP 客户端里已经配置好的那份）：用能导入 `mcp` 的 Python 运行脚本，例如 MCP 自己虚拟环境里的 Python，并用环境变量指定服务：

```powershell
$originMcpScripts = 'D:\MCP\originlab-mcp\.venv\Scripts'
$env:ORIGINLAB_MCP_EXE = Join-Path $originMcpScripts 'originlab-mcp.exe'
& (Join-Path $originMcpScripts 'python.exe') .\demo_figures.py
```

MCP 服务按以下顺序查找：`ORIGINLAB_MCP_EXE`、当前 Python 所在目录及其 `Scripts` 子目录、并排或内置的 `originlab-mcp\.venv`、PATH。当前 Python 缺少 `mcp` 而找到了并排的虚拟环境时，脚本会自动换用那里的 Python 重新运行。示例数据依次找 `NATURESTYLE_SIMDATA` 指定的路径、并排的 `SimData`、`NatureStyle` 内的 `SimData`。

## 运行前检查

一条命令自检：`python nature_style.py --check`。它会显示用的是哪个 MCP 服务、工具是否齐全、Origin 是否连上，最后交还控制权。通过 MCP 客户端直接作图时，也可以手动检查：

1. 在实际使用的 MCP 连接上调用 `read_origin_session` 或 `get_origin_info`，确认能访问 Origin。
2. 确认服务提供所选预设需要的工具：`import_csv`、`execute_labtalk`、`remove_graph_label`、`export_graph`、`save_project`；带拟合的预设还要 `linear_fit` 或 `nonlinear_fit`。
3. 确认 CSV 路径可读、输出目录可写，并符合 MCP 服务配置的路径限制。画二维色图时确认 `palettes/BlueWhiteRed.PAL` 可用。
4. 用一个代表性 CSV 试画，确认列、轴和曲线对应正确，并检查导出的 PNG、PDF 和可编辑的 `.opju`。

## 作图后交还 Origin 控制权

- **脚本作图**：用 `run(...)`、`plot_batch.py` 或 `demo_figures.py` 作图时，每批结束会自动调用 `release_origin`，中途报错也会尝试释放。
- **直接调用 Origin MCP 作图时**（例如由 AI 助手逐步调用工具）：
  - 先完成本批所需的保存、导出和结果检查，再调用 `release_origin`，并把它作为本批最后一次 Origin 工具调用；
  - 如果中途失败且本批不再继续，也要尝试释放；
  - 释放失败时，在回复中说明。
- 释放后保留 Origin 窗口，供用户操作或关闭；下次作图时 MCP 会重新连接。

## 运行示例

Origin 要正在运行或能启动：

```powershell
python demo_figures.py
```

只画其中一张：在后面加 `ta`、`emission`、`device`、`fet`（转移、输出、Nyquist、Bode）或 `reliability`（统计箱线图、Weibull、断轴稳定性）；加 `-v` 显示每一步。每张图在一个新的 Origin 工程里生成（会先新建工程）。

## 自己用

### 批量画图（处理数据时用这个）

```powershell
python plot_batch.py power_law "data/fluence/*.csv" --out results/fluence
```

```powershell
python plot_batch.py kinetics_fit "data/KIN_*.csv" --out results/kinetics --set t_min=2.0
```

```powershell
python plot_batch.py spectra_lines PL_001.csv PL_002.csv --overlay --name PL_compare --out results --set "ytitle=PL intensity (counts)"
```

也可以把任务写进 CSV。列名为 `preset, file, name, options`，选项的写法见上面的 `--set`，一行有多个选项时用分号分隔。然后运行 `python plot_batch.py --jobs jobs.csv --out results`。

**独立实例并行**使用 originlab-mcp 虚拟环境中的 Python。下面的命令最多开三个新实例，会按实际任务数减少实例数。指定 `--workers 1` 可在一个新实例中串行跑批。省略 `--workers` 时走常规 MCP 连接。用常规连接时先保存现有工程，批次会为每张图新建工程。

```powershell
python plot_batch.py --jobs jobs.csv --out results --workers 3
```

在 Python 中可以用 `from plot_batch import Job, batch`，调用 `batch(jobs, "results", workers=3)`。新输出目录直接使用。指定的输出目录已存在时，批次会在其中创建一个新的 `run-*` 子目录。终端会显示实际路径，`batch_log.csv` 中的 `output_base` 指向每张图的实际文件位置。

### Origin 多实例并行与 MCP 提速

在本机 Windows + OriginPro 2021 上，使用同一批 8 张图比较单实例顺序执行和双实例并行。两种方式都完成导入、绘图、导出、保存和图层检查。预热后的耗时从 **43.8 秒降到 27.2 秒**，吞吐达到 **1.61 倍**，两轮的 PNG 逐像素一致。正式双实例批次共绘制 **190 张**，用时约 **8.8 分钟**，绘图调用无失败或自动重试。[双实例计时记录](benchmarks/dual_instance_trial.json)

后续用同一批 12 张图比较 2、3、4 个实例和两种 MCP 请求方式。各轮均在预热后计时，导出的 12 张 PNG 和图层结构均一致。新增一个 Origin 实例约花 18–20 秒。[12 张图的对照记录](benchmarks/instance_scaling_trial.json)

| Origin 实例数 | MCP 请求方式 | 外部请求数 | 耗时 |
|---|---|---:|---:|
| 2 | 逐步请求 | 578 | 48.4 秒 |
| 3 | 逐步请求 | 578 | 42.1 秒 |
| 4 | 逐步请求 | 578 | 45.5 秒 |
| 3 | 每图一次请求 | 12 | 43.1 秒 |
| 3 | 逐步请求复测 | 578 | 35.8 秒 |

- **先复用会话，再增加实例。** `plot_batch.py` 为每个实例建立一个 MCP 会话，整批期间从队列顺序取图。短批次可以使用单实例，长批次可从 3 个实例开始。4 个实例在这组负载里更慢，其他图型组合可用自己的样本计时。
- **确认进程独立。** 每个绘图进程用 `OriginExt.Application()` 显式创建专用 Origin 实例，并绑定独立的 MCP 会话。`ApplicationSI` 可能附到已打开的窗口。启动后核对不同的 PID 和独立的会话标记，最后一次保存和检查完成后分别调用 `release_origin`。[OriginLab COM 实例说明](https://docs.originlab.com/com/difference-of-application-applicationsi-and-applicationcomsi/)
- **按运行隔离文件。** 每次运行创建新的输出目录，各实例使用各自的中间目录，工程名和导出文件按样本及图型分配。重试也使用新的输出路径，防止覆盖仍在 Origin 窗口中打开的 `.opju`，触发保存失败对话框。
- **按目标减少操作。** 每图一次请求能减少约 98% 的外部 MCP 请求，这次没有测到出图提速。PL、Raman 等列结构一致的批次，可以用 Origin 图模板批量套版，减少重复设置。[Origin 批量绘图文档](https://docs.originlab.com/origin-help/graphing-batch-plotting/)

### 单张图（代码里调用）

每个预设都可以单独出一张图，格式和排版后的面板完全一样：字体、外框、刻度、配色，以及标注避开数据。只是不加面板字母，默认大小是一个 60 × 50 mm 的面板：

```python
from nature_style import single, run

run(single("power_law", "PD_001.csv", out="out/PD_001").calls)                # 导出 PD_001.png/.pdf/.opju
run(single("kinetics_fit", "KIN_002.csv", out="out/KIN_002", t_min=2.0).calls) # 预设自己的参数照常传
run(single("transfer_curves", "FET_001_transfer.csv", out="out/FET", width_mm=89, height_mm=70).calls)
```

### 多面板排版（需要组图时）

```python
from pathlib import Path
from nature_style import Figure, run

fig = Figure("FigMy", width_mm=120, height_mm=50, ncols=2)        # 一行两个面板
fig.ta_map(Path("my_ta.csv"))                                     # 面板 a
fig.linlog_kinetics(Path("my_kinetics.csv"), split=2.0)           # 面板 b
run(fig.finish(Path("out/Fig_My")).calls)                         # 合并、排版、标字母、导出
```

面板按添加顺序从左到右、从上到下排列。**项目里有什么**：组图的 .opju 里有合并后的美化整图（如 FigTA，导出的 png/pdf 就是它），以及每个面板单独的美化图（FigTAa、FigTAb…，和组图里那个面板一模一样，可以单独修改或复制）；单张图的 .opju 里只有那一张美化图。两种都不保留未美化的原始图；整图和各面板图共用同一组工作表，数据只导入一次。宽度建议用 89 / 120 / 180 mm，高度按每行 50 mm。预设只是记录下来，`finish()` 时才统一生成：先量出每个面板框外需要多少空间，再把外框排成对齐的网格（同列左右对齐、同行上下对齐、各列等宽）。

### 各预设需要的数据格式（CSV，第一行为表头）

| 预设 | 格式 |
|---|---|
| `spectra_lines(files, labels)` | 每个文件两列：x, y |
| `kinetics_fit(file)` | 第 1 列时间，其余每列一条动力学（列名即标签） |
| `linlog_kinetics(file)` | 同上 |
| `ta_map(file)` | 第 1 列延时，其余列为各波长（列名是波长数值） |
| `component_spectra(file)` | 第 1 列波长，其余每列一个成分（列名写寿命，如 `5.2 ps`） |
| `decay_residuals(file)` | 时间、计数、IRF |
| `power_law(file)` | 通量、信号、误差 |
| `polar(file)` | 角度（°）、通道 1、通道 2 |
| `stacked_offset(files, labels, reference=…)` | 每个文件两列；参考卡片：2θ, d, 相对强度, h, k, l |
| `dual_y_waveform(file)` | 时间 (ns)、右轴量、左轴量（列号可指定） |
| `transfer_curves(file)` | *V*<sub>GS</sub>，其余每列一个 *V*<sub>DS</sub> 下的 \|*I*<sub>D</sub>\|（A）；`ss_curve` 选哪条算 SS |
| `output_curves(file)` | *V*<sub>DS</sub>，其余每列一个 *V*<sub>GS</sub> 下的 *I*<sub>D</sub>（A） |
| `nyquist(files, labels)` | 频率 (Hz)、Z′、−Z″、\|Z\|、相角（与 `bode` 同一格式） |
| `bode(file)` | 同上 |
| `box_points(file, ytitle)` | 每列一组（列名是组名），每行一个器件，列长可不同 |
| `weibull(file)` | 每列一个应力条件的击穿时间（列名是条件），不需要排序 |
| `stability(file)` | 时间 (h)，其余每列一条归一化曲线；时间中有大空档时自动断轴 |

## 注意事项与已知限制

- `decay_residuals` 做的是**尾部拟合**（从峰后 0.3 ns 开始），不是带 IRF 的重卷积拟合。示例数据 TCSPC_001 实际有三个寿命（0.45、0.70、3.18 ns），双指数尾部拟合只能分辨出 0.70 和 3.19 ns 两个主要成分。需要分辨更快成分时用重卷积拟合。
- Origin 2021 的几个坑已在代码里处理，改代码时注意保留：
  - 加画曲线要带 `rescale:=0`，否则会重置已设好的坐标范围；
  - 加画曲线后 Origin 会自动重建图例，所以合并前统一删一遍；
  - 内置色标对象（Spectrum1）合并页面后尺寸失控，所以色标改成独立的细图层；
  - Origin 自带的极坐标图层不随页面排版缩放，所以极坐标图在方形直角坐标图层里手绘；
  - `plotxy … ogl:=<new>` 之后 `%H` 不一定是新图，所以先 `win -t p origin 名字` 再画；
  - 列公式里不能直接引用别的工作簿的列，要先 `range r=[Book]1!1`；
  - 没有纯 10ⁿ 刻度格式，且手动摆放的轴标题会被 Origin 自动挪回，所以 10ⁿ 刻度和对应轴标题都由预设自己画。
- `weibull` 的 β 是按每组 25 个样本拟合的，抽样误差本身就有 ±0.5 量级（示例 TBD_001 真实 β = 3.14，拟合 2.7–4.1）。
- 依赖 originlab-mcp 的修复：COM 单线程、Origin 2021 的 NLFit 回退（含 8.3 短文件名的 FDF 查找）、线宽单位、刻度长度与次刻度、图例位置、`remove_graph_label` 对不存在标签返回 not_found、`linear_fit` 失败时改用 `fitlr`、按边设置刻度数字。都已推到 fork（ProphetZ-star/originlab-mcp，提交 9bd73bb），并排的 `originlab-mcp` 就是这个版本的精简副本；单独安装 MCP 时也应使用包含这些修复的版本。
