"""Nature-style multi-panel figures in Origin, driven through the originlab MCP server.

The style itself is specified in STYLE.md; every number used here comes from SPEC below.

    fig = Figure("FigTA", width_mm=180, height_mm=50, ncols=3)
    fig.ta_map(SIM / "ta/TA_001.csv")                      # panel a
    fig.component_spectra(SIM / "das/DAS_001.csv")          # panel b
    fig.linlog_kinetics(SIM / "kinetics/KIN_001.csv")       # panel c
    fig.finish(OUT / "Fig_TA")                              # merge, lay out, letter, export
    run(fig.calls)

Presets (one panel each): spectra_lines, kinetics_fit, linlog_kinetics, ta_map,
component_spectra, decay_residuals, power_law, polar, stacked_offset, dual_y_waveform,
transfer_curves, output_curves, nyquist, bode, box_points, weibull, stability.

Generating plot calls uses the standard library only. Running them requires the MCP Python client (`mcp`).
"""
from __future__ import annotations

import asyncio
import csv
import functools
import json
import math
import os
import re
import struct
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = HERE / "_work"            # derived CSVs (fit ranges, reference sticks) go here


EXE = "originlab-mcp.exe" if os.name == "nt" else "originlab-mcp"
BIN = "Scripts" if os.name == "nt" else "bin"


def bundled_venv() -> Path | None:
    """The virtualenv that setup_env.py makes in the originlab-mcp copy next to (or inside) this folder."""
    for root in (HERE.parent / "originlab-mcp", HERE / "originlab-mcp"):
        if (root / ".venv" / BIN / EXE).exists():
            return root / ".venv"
    return None


def find_mcp_server() -> str:
    """The originlab-mcp executable: $ORIGINLAB_MCP_EXE if set, else the one installed next to the Python
    running this script, else the bundled copy (setup_env.py), else originlab-mcp on PATH."""
    import shutil
    env = os.environ.get("ORIGINLAB_MCP_EXE")
    if env:
        if not Path(env).exists():
            raise SystemExit(f"ORIGINLAB_MCP_EXE points to a missing file: {env}")
        return env
    for cand in (Path(sys.executable).parent / EXE, Path(sys.executable).parent / BIN / EXE):
        if cand.exists():
            return str(cand)
    bundled = bundled_venv()
    if bundled:
        return str(bundled / BIN / EXE)
    found = shutil.which("originlab-mcp")
    if found:
        return found
    raise SystemExit("originlab-mcp not found: set ORIGINLAB_MCP_EXE to the installed originlab-mcp.exe, add it "
                     "to PATH, or run `python setup_env.py` once to install the copy next to this folder.")


def ensure_mcp():
    """The MCP client classes. When this Python lacks the `mcp` package but the bundled virtualenv exists,
    the running script is started again with that virtualenv's Python, so any Python can launch it."""
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        return ClientSession, StdioServerParameters, stdio_client
    except ImportError:
        pass
    bundled = bundled_venv()
    script = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    if bundled and script and script.suffix == ".py" and script.exists():
        py = bundled / BIN / ("python.exe" if os.name == "nt" else "python")
        if Path(sys.executable).resolve() != py.resolve():
            import subprocess
            raise SystemExit(subprocess.call([str(py), *sys.argv]))
    raise SystemExit("The 'mcp' package is missing from this Python: use a Python that has it, such as "
                     r"<originlab-mcp>\.venv\Scripts\python.exe, or run `python setup_env.py` once.")

# --------------------------------------------------------------------------- style spec
SPEC = {
    "font": "Arial", "font_pt": 7, "letter_pt": 8,
    "axis_pt": 0.5, "tick_pt": 2, "line_pt": 1.0, "symbol_pt": 2.8, "symbol_edge_pt": 0.5,
    "fit_pt": 1.5,                  # fit lines: heavier than data lines; dashes with square ends (@LCP = 1)
    "zero_line_rgb": "150,150,150",
    # room around a frame (mm), measured per panel and then shared along each column (see Figure)
    "margin": {"left": 9.5, "right": 2.0, "top": 3.2, "bottom": 10.3},
    "margin_right_wide": 10.5,      # dual-y right axis
    "colorbar_mm": 2.0, "colorbar_gap_mm": 1.5, "colorbar_room_mm": 12.0,   # 2D maps
    "map_extra_left_mm": 2.0,       # 4-digit log delay labels need more room than "-4"
    "key_line_mm": 3.0,             # line height of stacked text keys
    "tick_label_top_mm": 0.4,       # axis to the top of a plain x tick label a preset draws (level with Origin's)
    "xtitle_top_mm": 4.4,           # axis to the top of an x title a preset draws (where Origin puts its own)
    "tint": 0.5,                    # fit line over points of the same colour: colour mixed 50 % with white
}
# ordered series (delays, temperatures, ...): plasma-like, dark -> light
SEQ_ANCHORS = ["#0D0887", "#5B02A3", "#9A179B", "#CB4678", "#EB7852", "#E6A100"]
# categories: Okabe-Ito (colour-blind safe)
CAT = ["#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#000000"]
DIVERGING_PAL = HERE / "palettes" / "BlueWhiteRed.PAL"
SEQUENTIAL_PAL = HERE / "palettes" / "Viridis.PAL"       # non-negative maps (PL intensity), 0 -> max
FIT_COLOR = "#303030"           # fit and guide lines drawn over data: dark grey
TEXT_H_MM = SPEC["font_pt"] * 0.3528 * 1.15     # height of one line of text


def _rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _mix(a: str, b: str, f: float) -> str:
    """Colour a moved a fraction f of the way to colour b."""
    return "#" + "".join(f"{round(x + (y - x) * f):02X}" for x, y in zip(_rgb(a), _rgb(b)))


def hex_rgb(h: str) -> str:
    return ",".join(map(str, _rgb(h)))


def write_pal(path: Path, colors) -> Path:
    """An Origin colour palette (RIFF PAL, 256 entries) from evenly spaced colour stops ('#rrggbb' strings or
    RGB tuples), interpolated linearly between the stops."""
    stops = [tuple(_rgb(c)) if isinstance(c, str) else tuple(int(v) for v in c[:3]) for c in colors]
    if len(stops) < 2:
        raise ValueError("A palette needs at least two colours")
    rgb = []
    for i in range(256):
        x = i / 255 * (len(stops) - 1)
        k = min(int(x), len(stops) - 2)
        f = x - k
        rgb.append(tuple(round(a + (b - a) * f) for a, b in zip(stops[k], stops[k + 1])))
    data = struct.pack("<HH", 0x300, 256) + b"".join(bytes((r, g, b, 0)) for r, g, b in rgb)
    body = b"PAL data" + struct.pack("<I", len(data)) + data
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    return path


def tint(h: str, f: float = SPEC["tint"]) -> str:
    """`h` mixed with white by fraction f (lighter fit line over points of colour h)."""
    return _mix(h, "#FFFFFF", f)


def fit_color(series_color: str, n_series: int) -> str:
    """Fit line colour: dark grey for a single data series, a lighter shade of the series colour when a panel
    holds several coloured series (so each fit is told apart and still shows over its own points)."""
    return tint(series_color) if n_series > 1 else FIT_COLOR


def seq_colors(n: int) -> list[str]:
    """n ordered colours along SEQ_ANCHORS (anchors themselves when n is small, interpolated otherwise)."""
    last = len(SEQ_ANCHORS) - 1
    if n <= len(SEQ_ANCHORS):
        return [SEQ_ANCHORS[round(i * last / max(n - 1, 1))] for i in range(n)]
    out = []
    for i in range(n):
        p = i * last / (n - 1)
        a = min(int(p), last - 1)
        out.append(_mix(SEQ_ANCHORS[a], SEQ_ANCHORS[a + 1], p - a))
    return out


# --------------------------------------------------------------------------- small helpers
def lt(cmd: str, maxlen: int = 60, stop: bool = True) -> dict:
    return {"tool": "execute_labtalk", "args": {"command": cmd}, "maxlen": maxlen, "stop_on_error": stop}


def tool(name: str, maxlen: int = 80, stop: bool = True, **args) -> dict:
    return {"tool": name, "args": args, "maxlen": maxlen, "stop_on_error": stop}


def read_csv(path: Path) -> tuple[list[str], list[list[float]]]:
    with open(path, encoding="utf-8") as f:
        rows = list(csv.reader(f))
    header = rows[0]
    cols = [[float(r[j]) for r in rows[1:]] for j in range(len(header))]
    return header, cols


def write_csv(path: Path, header: list[str], cols: list[list[float]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        for row in zip(*cols):
            w.writerow(["" if (isinstance(v, float) and math.isnan(v)) else f"{v:.6g}" for v in row])
    return path


def nice_step(span: float, target: int = 5) -> float:
    raw = span / target
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def nice_range(lo: float, hi: float, target: int = 5, pad: float = 0.04) -> tuple[float, float, float]:
    span = hi - lo or abs(hi) or 1.0
    lo, hi = lo - pad * span, hi + pad * span
    step = nice_step(hi - lo, target)
    return math.floor(lo / step) * step, math.ceil(hi / step) * step, step


def log_hi(v: float) -> float:
    """Round up to 1, 2, 3 or 5 x 10^n (so 3000 ps stays 3000, not 10^4)."""
    mag = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 3, 5, 10):
        if v <= m * mag * 1.0001:
            return m * mag
    return 10 * mag


def axis_scale(ay: "Axis") -> float:
    """10^n factor taken out of a linear axis whose tick labels would be long: |values| >= 10^4 (5+ digits)
    or all below 0.01 (0.00x); 1 when the labels are short enough as they are."""
    top = max(abs(ay.lo), abs(ay.hi))
    if ay.log or top == 0 or 1e-2 <= top < 1e4:
        return 1.0
    return 10.0 ** math.floor(math.log10(top))


def scaled_axis(ay: "Axis") -> "Axis":
    f = axis_scale(ay)
    return Axis(ay.lo / f, ay.hi / f, ay.log)


def unit_open(title: str) -> int | None:
    """Index of the '(' that opens the unit in brackets at the end of an Origin title, matched past escape
    brackets such as \\+( ) and \\g( ): 'PL intensity (counts s\\+(-1))' -> the '(' before 'counts'.
    None when the title does not end in a unit in brackets (e.g. it ends in \\i(A))."""
    if not title.endswith(")"):
        return None
    depth = 0
    for i in range(len(title) - 1, -1, -1):
        if title[i] == ")":
            depth += 1
        elif title[i] == "(":
            depth -= 1
            if depth == 0:
                return None if i >= 2 and title[i - 2] == "\\" else i
    return None


def pow10_title(title: str, f: float) -> str:
    """'PL intensity (counts)' -> 'PL intensity (10^4 counts)' for an axis whose labels are divided by f = 10^4;
    the 10^n goes first inside the unit brackets, also when the unit has its own superscript (counts s^-1)."""
    if f == 1.0 or not title:
        return title
    tag = f"10\\+({round(math.log10(f))})"
    i = unit_open(title)
    if i is not None:
        return f"{title[:i + 1]}{tag} {title[i + 1:]}"
    return f"{title} ({tag})"


def short_log_ticks(lo: float, hi: float, width_mm: float, skip_lo: str | None = None) -> list[float] | None:
    """Labelled ticks for a log axis too short for decade labels alone (fewer than two decades inside it):
    1, 2, 5 x 10^n, with 3 added when that leaves only one, neighbouring labels at least 1 mm apart.
    `skip_lo`: a label already drawn at `lo` (the split point of a lin-log axis), kept clear of. None when the
    decades are enough (or nothing fits) and Origin's own labels stay."""
    d0, d1 = math.ceil(math.log10(lo) - 1e-9), math.floor(math.log10(hi) + 1e-9)
    if d1 - d0 + 1 >= 2:
        return None
    ax = Axis(lo, hi, log=True)

    def fits(vals):
        marks = ([(0.0, text_width_mm(skip_lo))] if skip_lo else []) + \
                [(ax.frac(v) * width_mm, text_width_mm(f"{v:g}")) for v in vals]
        return all(b[0] - a[0] >= (a[1] + b[1]) / 2 + 1.0 for a, b in zip(marks, marks[1:]))

    best = None
    for mults in ((1, 2, 5), (1, 2, 3, 5), (1,)):
        vals = [m * 10.0 ** d for d in range(d0 - 1, d1 + 1) for m in mults
                if lo * 1.0001 < m * 10.0 ** d <= hi * 1.0001]
        if vals and fits(vals):
            if len(vals) >= 2 or mults == (1,):
                return vals
            best = best or vals
    return best


def expdec2_init(t: list[float], y: list[float]) -> dict:
    """Starting values for y = A1 exp(-t/t1) + A2 exp(-t/t2) read off the trace: t2 from the 1/e point after
    the extremum; a trace that first grows (|y| rises to its extremum) gets a negative fast term (rise)."""
    ipk = max(range(len(y)), key=lambda i: abs(y[i]))
    peak, first = y[ipk], y[0]
    after = [i for i in range(ipk, len(y)) if abs(y[i]) < abs(peak) / math.e]
    t2 = max(t[after[0]] - t[ipk], t[ipk] + 1e-3) if after else 3 * t[-1]
    if ipk > 2 and abs(peak) > 1.2 * abs(first):                     # rise, then decay
        t1 = max((t[ipk] - t[0]) / 3, t[0])
        a2 = peak * math.exp(t[ipk] / t2)
        return {"A1": first - a2, "t1": t1, "A2": a2, "t2": t2}
    return {"A1": first / 2, "t1": max(t2 / 20, t[0]), "A2": first / 2, "t2": t2}


def lsq(x: list[float], y: list[float]) -> tuple[float, float]:
    """Least-squares straight line through (x, y): (slope, intercept)."""
    mx, my = sum(x) / len(x), sum(y) / len(y)
    slope = sum((a - mx) * (b - my) for a, b in zip(x, y)) / sum((a - mx) ** 2 for a in x)
    return slope, my - slope * mx


def log_range(lo: float, hi: float) -> tuple[float, float]:
    return 10 ** math.floor(math.log10(lo)), 10 ** math.ceil(math.log10(hi))


def fmt_pm(value: float, err: float | None) -> str:
    """'0.95 ± 0.02': error to 1 significant digit, value to the same decimal place."""
    if not err or err <= 0 or math.isnan(err):
        return f"{value:.3g}"
    digits = max(0, -int(math.floor(math.log10(err))))
    return f"{value:.{digits}f} \u00b1 {err:.{digits}f}"


def tick_label_chars(axis: "Axis", step: float | None = None) -> int:
    """Width (characters) of the longest tick label, for the automatic left margin."""
    if axis.log:
        vals = [axis.lo, axis.hi]
        return max(len(f"{v:g}") for v in vals)
    step = step or nice_step(axis.hi - axis.lo)
    dec = max(0, -int(math.floor(math.log10(step)))) if step < 1 else 0
    return max(len(f"{v:.{dec}f}") for v in (axis.lo, axis.hi))


def subst(formula: str, params: dict, x_expr: str) -> str:
    """Insert fitted parameter values and the x column into an Origin formula (whole words only)."""
    def repl(m: re.Match) -> str:
        w = m.group(0)
        if w == "x":
            return x_expr
        return f"({params[w]:.10g})" if w in params else w
    return re.sub(r"[A-Za-z_][A-Za-z0-9_]*", repl, formula)


# Arial advance widths (1/1000 em) for printable ASCII; other characters (Greek, ±, µ) count as 0.58 em
_ARIAL = dict(zip(
    " !\"#$%&'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~",
    [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278] + [556] * 10 +
    [278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722,
     778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500,
     556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500,
     500, 500, 334, 260, 334, 584]))


def text_width_mm(text: str, pt: float = SPEC["font_pt"]) -> float:
    """Rendered width of an Origin text string in Arial: \\+( ) and \\-( ) (super/subscript) count at 65 %,
    \\g( ) (Greek) at 0.58 em per letter, \\i( ) and \\b( ) as plain text."""
    em, scale, stack, i = 0.0, 1.0, [], 0
    while i < len(text):
        if text[i] == "\\" and i + 2 < len(text) and text[i + 2] == "(":
            tag = text[i + 1]
            stack.append((scale, tag))
            scale *= 0.65 if tag in "+-" else 1.0
            i += 3
            continue
        if text[i] == ")" and stack:
            scale, _ = stack.pop()
            i += 1
            continue
        greek = any(t == "g" for _, t in stack)
        em += scale * (580 if greek else _ARIAL.get(text[i], 580)) / 1000
        i += 1
    return em * pt * 0.3528


@dataclass
class Axis:
    lo: float
    hi: float
    log: bool = False

    def frac(self, v: float) -> float:
        if self.log:
            return (math.log10(max(v, 1e-300)) - math.log10(self.lo)) / (math.log10(self.hi) - math.log10(self.lo))
        return (v - self.lo) / (self.hi - self.lo)

    def at(self, frac: float) -> float:
        if self.log:
            return 10 ** (math.log10(self.lo) + frac * (math.log10(self.hi) - math.log10(self.lo)))
        return self.lo + frac * (self.hi - self.lo)


@dataclass
class Panel:
    kind: str                 # normal | split | broken | residual | dualy | polar | map
    graphs: list[str]         # source graph names in creation order
    cell: tuple[float, float, float, float]   # x, y, w, h in mm from page top-left
    extra: dict = field(default_factory=dict)


# Display names (Long name) of the graphs a preset makes, and of derived worksheets (by file-name tag)
PRESET_NAMES = {
    "spectra_lines": "光谱", "kinetics_fit": "动力学拟合", "linlog_kinetics": "动力学", "ta_map": "瞬态吸收二维图",
    "series_trend": "系列趋势", "spectral_peak_fit": "光谱峰拟合", "component_spectra": "成分谱", "decay_residuals": "荧光衰减", "power_law": "功率依赖", "polar": "偏振极坐标",
    "stacked_offset": "偏移叠加谱", "dual_y_waveform": "双Y轴波形", "transfer_curves": "转移曲线",
    "output_curves": "输出曲线", "nyquist": "Nyquist图", "bode": "Bode图", "box_points": "器件统计",
    "weibull": "Weibull分布", "stability": "稳定性",
}
WORK_TAGS = {
    "fitrange": "拟合区间", "norm": "归一化", "ss": "亚阈值拟合区间", "colorbar": "色标", "sticks": "参考卡片",
    "off": "偏移", "tail": "拟合区间", "shifted": "时间平移", "fit": "拟合区间", "xy": "极坐标数据",
    "polargrid": "极坐标网格", "us": "时间换算", "scaled": "单位换算", "bode": "Bode数据", "box": "箱线图数据",
}


def display_name(stem: str) -> str:
    """'FET_018_transfer' -> 'FET 018 transfer' (Origin long names read better with spaces)."""
    return stem.replace("_", " ").strip()


def _preset(fn):
    """Preset methods are recorded and only run inside finish(), twice: once to measure what each panel needs
    around its frame (tick labels, colour bar, right axis), once more on the shared frame grid."""
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        if self._replaying:
            return fn(self, *args, **kwargs)
        self._specs.append((fn, args, kwargs))
        return self
    return wrapper


class Figure:
    """Collects MCP calls for one multi-panel figure (one Origin project per figure).

    Layout: panels fill a ncols x nrows grid; frames (axes boxes) share edges along each column (left and
    right) and each row (top and bottom), and all columns get the same frame width. Room for tick labels,
    colour bars and right axes goes between the frames, sized by the widest need in each column."""

    def __init__(self, name: str, width_mm: float = 60, height_mm: float = 50, ncols: int = 1, nrows: int = 1,
                 *, work_dir: Path | str | None = None):
        self.name, self.w, self.h, self.ncols, self.nrows = name, width_mm, height_mm, ncols, nrows
        self._work_dir = Path(work_dir).resolve() if work_dir is not None else None
        self._specs: list[tuple] = []
        self._replaying = False
        self._grid: dict | None = None
        self._reset()

    @property
    def work_dir(self) -> Path:
        """Where this figure writes its derived CSVs: _work by default, or a folder of its own (parallel batches)."""
        return self._work_dir if self._work_dir is not None else WORK

    def _reset(self):
        self.panels: list[Panel] = []
        self.calls: list[dict] = [tool("new_project")]
        self._book = 0
        self._page_names = set()
        self._stem: dict[str, str] = {}
        self._occ: dict[str, dict] = {}
        self._overhang: dict[str, float] = {}      # graph -> mm the last x tick label sticks out on the right
        self._ychars: dict[str, int] = {}          # graph -> characters in its longest y tick label
        self._logax: dict[tuple, tuple] = {}       # (graph, layer) -> decades spanned by (x, y); 0 if linear

    def _build(self, grid: dict | None):
        self._reset()
        self._grid, self._replaying = grid, True
        try:
            for fn, args, kwargs in self._specs:
                n = len(self.panels)
                fn(self, *args, **kwargs)
                first = args[0] if args else None
                first = first[0] if isinstance(first, (list, tuple)) and first else first
                if len(self.panels) > n:
                    data = display_name(Path(first).stem) + " " if isinstance(first, (str, Path)) else ""
                    self.panels[-1].extra.setdefault("title", data + PRESET_NAMES.get(fn.__name__, fn.__name__))
        finally:
            self._replaying = False

    def _needs(self, p: Panel) -> tuple[float, float] | None:
        """Room (mm) a panel needs left and right of its frame, from the per-panel margins (ungridded build)."""
        if p.kind == "polar":
            return None                                   # no frame: the circle is fitted into its cell
        rects = self._layer_rects(p)                      # a map's colour bar counts as part of its frame
        right = p.cell[0] + p.cell[2] - max(r[0] + r[2] for r in rects)
        overhang = max((self._overhang.get(g, 0.0) for g in p.graphs), default=0.0)
        chars = max((self._ychars.get(g, 2) for g in p.graphs), default=2)
        left_auto = (SPEC["margin"]["left"] + max(0, chars - 2) * 1.3
                     + (SPEC["map_extra_left_mm"] if p.kind == "map" else 0))
        return max(min(r[0] for r in rects) - p.cell[0], left_auto), max(right, overhang)

    def _frame_grid(self) -> dict:
        m = SPEC["margin"]
        left = [[] for _ in range(self.ncols)]
        right = [[] for _ in range(self.ncols)]
        for i, p in enumerate(self.panels):
            nd = self._needs(p)
            if nd:
                left[i % self.ncols].append(nd[0])
                right[i % self.ncols].append(nd[1])
        L = [max(v) if v else m["left"] for v in left]
        R = [max(v) if v else m["right"] for v in right]
        fw = (self.w - sum(L) - sum(R)) / self.ncols         # same frame width in every column
        ch = self.h / self.nrows
        cells, frames = [], {}
        for i in range(len(self.panels)):
            r, c = divmod(i, self.ncols)
            x = sum(L[j] + fw + R[j] for j in range(c))
            cell = (x, r * ch, L[c] + fw + R[c], ch)
            cells.append(cell)
            frames[cell] = (x + L[c], r * ch + m["top"], fw, ch - m["top"] - m["bottom"])
        return {"cells": cells, "frames": frames}

    # ------------------------------------------------------------ plumbing
    def _cell(self) -> tuple[float, float, float, float]:
        i = len(self.panels)
        if self._grid:
            return self._grid["cells"][i]
        r, c = divmod(i, self.ncols)
        cw, ch = self.w / self.ncols, self.h / self.nrows
        return c * cw, r * ch, cw, ch

    def _axes_mm(self, cell, right_wide=False, ylab_chars=2) -> tuple[float, float, float, float]:
        """Axes box inside a cell; the left margin grows ~1.3 mm per tick-label character beyond 2.
        On the shared grid (second build) the frame comes from the grid instead."""
        if self._grid and cell in self._grid["frames"]:
            return self._grid["frames"][cell]
        m = SPEC["margin"]
        right = SPEC["margin_right_wide"] if right_wide else m["right"]
        left = m["left"] + max(0, ylab_chars - 2) * 1.3
        x, y, w, h = cell
        return x + left, y + m["top"], w - left - right, h - m["top"] - m["bottom"]

    def _import(self, path: Path) -> str:
        self._book += 1
        book = f"B{self._book}"
        self._page_names.update(name.casefold() for name in (book, self._book_title(path)))
        self._stem[book] = Path(path).stem          # import_csv names the sheet after the file
        # absolute path: the MCP server resolves relative paths against its own working directory
        self.calls.append(tool("import_csv", file_path=str(Path(path).resolve()), sheet_name=book, maxlen=60))
        self.calls.append(lt(f'win -a {book}; page.longname$="{self._book_title(Path(path))}";', 30, stop=False))
        return book

    def _book_title(self, path: Path) -> str:
        """Long name of an imported worksheet: the data name, plus what was done to it for files in _work
        (e.g. 'FET 018 transfer 亚阈值拟合区间')."""
        stem = path.stem
        if path.parent.resolve() != self.work_dir.resolve():
            return display_name(stem)
        stem = stem[len(self.name) + 1:] if stem.startswith(self.name + "_") else stem
        head, _, tag = stem.rpartition("_")
        if head.split("_")[0] in WORK_TAGS and tag.rstrip("0123456789") not in WORK_TAGS:   # norm_X / off_X
            tag, _, head = stem.partition("_")
        base = tag.rstrip("0123456789")
        if base in ("w", "lnw"):                                                     # Weibull ranks
            return f"{display_name(head)} Weibull{'线性化' if base == 'lnw' else '秩'} {int(tag[len(base):]) + 1}"
        if base in WORK_TAGS:
            return f"{display_name(head)} {WORK_TAGS[base]}".strip()
        return display_name(stem)

    def _sheet(self, book: str) -> str:
        return f"[{book}]{self._stem[book]}"

    def _new_graph_name(self) -> str:
        return f"g{len(self.panels) + 1}{chr(97 + sum(len(p.graphs) for p in self.panels) % 26)}"

    @staticmethod
    def _label_call(graph, text, x, y, size=SPEC["font_pt"], rgb="0,0,0", layer=0) -> dict:
        """Data-anchored text: add_text_label (axis coords = left/top of the text), then style it."""
        def post(data, graph=graph, size=size, rgb=rgb, layer=layer):
            n = data.get("label_name", "Text")
            return [lt(f"win -a {graph}; layer -s {layer + 1}; {n}.fsize={size}; {n}.font=font({SPEC['font']}); "
                       f"{n}.color=color({rgb}); {n}.background=0;", 30)]
        return {"tool": "add_text_label", "args": {"text": text, "x": x, "y": y, "graph_name": graph,
                "layer_index": layer}, "post": post, "maxlen": 100}

    def _label(self, graph, text, x, y, size=SPEC["font_pt"], rgb="0,0,0", layer=0):
        self.calls.append(self._label_call(graph, text, x, y, size, rgb, layer))

    # ------------------------------------------------------------ keeping text off the data
    def _occupy(self, graph, ax: Axis, ay: Axis, axes_mm, series=(), kind="line"):
        """Record what is drawn in `graph` (data coordinates) so text can be put where it covers nothing.
        kind: line (densified every 0.3 mm), scatter (symbols, counted heavier) or guide (reference lines,
        counted lightly). Positions are kept in mm from the frame's lower-left corner."""
        o = self._occ.setdefault(graph, {"ax": ax, "ay": ay, "w": axes_mm[2], "h": axes_mm[3], "pts": [], "boxes": []})
        W, H = o["w"], o["h"]
        wgt, rad = {"line": (1.0, 0.2), "scatter": (3.0, 0.6), "guide": (0.3, 0.1)}[kind]
        pts = o["pts"]

        def add(px, py):
            if -3 <= px <= W + 3 and -3 <= py <= H + 3:
                pts.append((px, py, wgt, rad))
        for xs, ys in series:
            prev = None
            for x, y in zip(xs, ys):
                if x != x or y != y or (ax.log and x <= 0) or (ay.log and y <= 0):     # NaN / off a log axis
                    prev = None
                    continue
                p = (ax.frac(x) * W, ay.frac(y) * H)
                if kind != "scatter" and prev is not None:
                    n = int(math.hypot(p[0] - prev[0], p[1] - prev[1]) / 0.3)
                    for j in range(1, n + 1):
                        f = j / (n + 1)
                        add(prev[0] + (p[0] - prev[0]) * f, prev[1] + (p[1] - prev[1]) * f)
                add(*p)
                prev = p
        return o

    @staticmethod
    def _box_cost(o, box, pad=0.8) -> float:
        """Data marks under a text box (padded), other text boxes it touches, and any part outside the frame."""
        x0, y0, x1, y1 = box
        cost = sum(wgt for px, py, wgt, r in o["pts"]
                   if x0 - pad - r <= px <= x1 + pad + r and y0 - pad - r <= py <= y1 + pad + r)
        cost += 100 * sum(1 for b in o["boxes"]
                          if x0 < b[2] + 0.4 and b[0] < x1 + 0.4 and y0 < b[3] + 0.4 and b[1] < y1 + 0.4)
        cost += 100 * (max(0, 0.5 - x0) + max(0, x1 - o["w"] + 0.5) + max(0, 0.5 - y0) + max(0, y1 - o["h"] + 0.5))
        return cost

    def _place(self, graph, w_mm, h_mm, candidates) -> tuple[float, float]:
        """Best of `candidates` ((left, top) in frame mm) for a w x h text block: fewest data marks and labels
        under it, earlier candidates winning ties. Reserves the spot; returns its (left, top) in frame mm."""
        o = self._occ[graph]
        _, i = min((self._box_cost(o, (x, y - h_mm, x + w_mm, y)) + 0.01 * i, i) for i, (x, y) in enumerate(candidates))
        x, y = candidates[i]
        o["boxes"].append((x, y - h_mm, x + w_mm, y))
        return x, y

    def _to_data(self, graph, x_mm, y_mm) -> tuple[float, float]:
        o = self._occ[graph]
        return o["ax"].at(x_mm / o["w"]), o["ay"].at(y_mm / o["h"])

    @staticmethod
    def _spots(o, w, h, prefer="upper right") -> list[tuple[float, float]]:
        """Candidate (left, top) spots for a w x h block: the corners and edge midpoints (`prefer` first),
        then a scan across the frame for crowded panels."""
        W, H = o["w"], o["h"]
        xl, xr, xm = 0.04 * W, W - 0.03 * W - w, (W - w) / 2
        yt, yb, ym = 0.96 * H, 0.04 * H + h, (H + h) / 2
        named = {"upper right": (xr, yt), "upper left": (xl, yt), "lower right": (xr, yb), "lower left": (xl, yb),
                 "upper middle": (xm, yt), "middle right": (xr, ym), "middle left": (xl, ym), "lower middle": (xm, yb)}
        spots = [named[prefer]] if prefer in named else []
        spots += [v for k, v in named.items() if k != prefer]
        for fy in (0.85, 0.7, 0.55, 0.4, 0.25):
            for fx in (0.15, 0.3, 0.45, 0.6):
                spots.append((min(fx * W, W - w - 0.6), max(fy * H, h + 0.6)))
        return spots

    def _key(self, graph, ax: Axis, ay: Axis, axes_mm, items, corner="auto", layer=0, points=None, kind="line"):
        """Stacked coloured text key (direct labelling instead of a legend box), put where it covers the
        fewest data marks: `corner` (upper right for "auto") if it is free, else another corner or edge,
        else the emptiest spot in the frame."""
        for (x, y), (text, color) in zip(self._key_positions(graph, ax, ay, axes_mm, [t for t, _ in items], corner,
                                                             points, kind), items):
            self._label(graph, text, x, y, rgb=hex_rgb(color), layer=layer)

    def _key_positions(self, graph, ax: Axis, ay: Axis, axes_mm, texts, corner="auto", points=None, kind="line"):
        """Data-coordinate (left, top) of each key line; see _key. `points` are registered as data first."""
        o = self._occupy(graph, ax, ay, axes_mm, points or (), kind)
        line = SPEC["key_line_mm"]
        w = max(text_width_mm(t) for t in texts)
        h = (len(texts) - 1) * line + TEXT_H_MM
        x, y = self._place(graph, w, h, self._spots(o, w, h, "upper right" if corner == "auto" else corner))
        return [self._to_data(graph, x, y - k * line) for k in range(len(texts))]

    def _zero_line(self, graph, ax: Axis, layer=1):
        self.calls.append(lt(f"win -a {graph}; layer -s {layer}; draw -n zl{layer} -l {{{ax.lo},0,{ax.hi},0}}; "
                             f"zl{layer}.color=color({SPEC['zero_line_rgb']}); zl{layer}.linetype=2; "
                             f"zl{layer}.linewidth=0.5;", 30))

    def _axes(self, graph, x: Axis, y: Axis, xstep=None, ystep=None, xtitle="", ytitle="", layer=0, y_values=True):
        """Scale, range, tick step and title of both axes; a None title leaves Origin's title alone.
        y_values=False: the y tick labels are hidden (offset plots), so no 10^n goes into the y title."""
        self._logax[(graph, layer)] = tuple(math.log10(a.hi / a.lo) if a.log else 0 for a in (x, y))
        last = None                     # x tick label at (or within 5 % of) the right end of the axis
        if x.log:
            d = math.floor(math.log10(x.hi) + 1e-9)
            if math.log10(x.hi) - d < 0.05 * math.log10(x.hi / x.lo):
                last = f"{10.0 ** d:g}"
        elif xstep:
            tick = math.floor(x.hi / xstep + 1e-6) * xstep
            if x.hi - tick < 0.05 * (x.hi - x.lo):
                last = f"{tick:g}"
        if last:
            self._overhang[graph] = max(self._overhang.get(graph, 0.0), text_width_mm(last) / 2 + 0.4)
        for name, a, step, title in (("x", x, xstep, xtitle), ("y", y, ystep, ytitle)):
            kw = {"axis": name, "graph_name": graph, "layer_index": layer, "maxlen": 40}
            f = axis_scale(a) if (name == "x" or y_values) else 1.0     # long labels: 10^n into the title
            if a.log:
                self.calls.append(tool("set_axis_scale", scale_type="log", **kw))
            self.calls.append(tool("set_axis_range", min_val=a.lo, max_val=a.hi, **kw))
            if step and not a.log:
                self.calls.append(tool("set_axis_step", step=step, **kw))
            if title is not None:
                self.calls.append(tool("set_axis_title", title=pow10_title(title, f), **kw))
            if f != 1.0:
                self.calls.append(lt(f"win -a {graph}; layer -s {layer + 1}; layer.{name}.label.divideby={f:g};", 30))
            if name == "y" and layer == 0:          # width of the y tick labels, for the left margin
                self._ychars[graph] = tick_label_chars(scaled_axis(a), (step or nice_step(a.hi - a.lo)) / f)

    @staticmethod
    def _sparse(ax: Axis, ay: Axis, axes_mm, series) -> bool:
        """True when neighbouring points are on average further apart than one symbol: the fit line then
        shows between them and can go underneath. Dense traces keep their fit on top, or it would vanish."""
        gaps = sorted(math.hypot((ax.frac(x1) - ax.frac(x0)) * axes_mm[2], (ay.frac(y1) - ay.frac(y0)) * axes_mm[3])
                      for xs, ys in series for x0, y0, x1, y1 in zip(xs, ys, xs[1:], ys[1:]))
        return bool(gaps) and gaps[len(gaps) // 2] >= SPEC["symbol_pt"] * 0.3528

    @staticmethod
    def _fits_behind(graph, n_points, n_fits) -> dict:
        """Move the fit curves (plotted after the n_points scatter plots) to the bottom of the draw order,
        so the data points sit on top of their fit lines (Origin draws plots in index order)."""
        return lt(f"win -a {graph}; layer -s 1; " +
                  "".join(f"layer -r {n_points + k + 1} {k + 1}; " for k in range(n_fits)), 40)

    def _no_legend(self, graph):
        call = tool("remove_graph_label", label_name="Legend", graph_name=graph, stop=False, maxlen=40)
        call["ok_if_not_found"] = True
        self.calls.append(call)

    def _plot_xy(self, graph, book, xcol, ycol, kind, new=False, layer=1):
        """kind: line | scatter | linesym (line through the points). Columns 1-based. Creates the graph when
        new=True (named `graph`)."""
        pid = {"line": 200, "scatter": 201, "linesym": 202}[kind]
        if new:
            # create the window by name first: after plotxy ogl:=<new>, %H is not always the new graph
            self.calls.append(lt(f"win -t p origin {graph}; plotxy iy:=[{book}]1!({xcol},{ycol}) plot:={pid} "
                                 f"ogl:=[{graph}]1!;", 40))
        else:
            self.calls.append(lt(f"plotxy iy:=[{book}]1!({xcol},{ycol}) plot:={pid} rescale:=0 "
                                 f"ogl:=[{graph}]{layer}!;", 40))

    def _line_style(self, graph, index, color, width=SPEC["line_pt"], dash=False, layer=0):
        self.calls += [tool("set_plot_color", color=color, plot_index=index, graph_name=graph, layer_index=layer, maxlen=40),
                       tool("set_plot_line_width", width=width, plot_index=index, graph_name=graph, layer_index=layer, maxlen=40)]
        if dash:
            self.calls.append(tool("set_plot_line_style", style="dash", plot_index=index, graph_name=graph,
                                   layer_index=layer, maxlen=40))

    def _symbol_style(self, graph, book, col, color, size=SPEC["symbol_pt"], layer=1):
        ds = f"{book}_{chr(64 + col)}"           # dataset name: book short name _ column short name
        self.calls.append(lt(f"win -a {graph}; layer -s {layer}; set {ds} -k 2; set {ds} -kf 1; set {ds} -z {size}; "
                             f"set {ds} -c color(30,30,30); set {ds} -csf color({hex_rgb(color)}); "
                             f"set {ds} -w {round(SPEC['symbol_edge_pt'] * 500)};", 30))

    def _fit(self, graph, fit_book, xcol, ycol, func, init, fixed, x_lo, x_hi, log_x, n=300, layer=1,
             on_result=None):
        """Origin NLFit via the MCP nonlinear_fit tool, then a dense fit curve drawn on top."""
        formula = {
            "ExpDec1": "y0+A1*exp(-x/t1)",
            "ExpDec2": "y0+A1*exp(-x/t1)+A2*exp(-x/t2)",
            "ExpDec3": "y0+A1*exp(-x/t1)+A2*exp(-x/t2)+A3*exp(-x/t3)",
            "Allometric1": "a*x^b",
        }[func]
        fbook = f"F{self._book}{ycol}"

        def post(data):
            params = {k: v["value"] for k, v in (data.get("parameters") or {}).items()}
            expr = subst(formula, params, "col(1)")
            grid = (f"10^(log({x_lo})+(data(1,{n})-1)/{n - 1}*(log({x_hi})-log({x_lo})))" if log_x
                    else f"{x_lo}+(data(1,{n})-1)/{n - 1}*({x_hi}-{x_lo})")
            title = f"{display_name(self._stem[fit_book])} {func} 拟合曲线"
            out = [lt(f'newbook; win -r %H {fbook}; page.longname$="{title}"; wks.ncols=2; wks.nrows={n}; '
                      f"col(1)={grid}; col(2)={expr};", 40),
                   lt(f"plotxy iy:=[{fbook}]1!(1,2) plot:=200 rescale:=0 ogl:=[{graph}]{layer}!;", 40)]
            if on_result:
                out += on_result(params, data)
            return out
        self.calls.append({"tool": "nonlinear_fit", "args": {
            "function_name": func, "x_col": xcol - 1, "y_col": ycol - 1, "sheet_name": self._sheet(fit_book),
            **({"initial_params": init} if init else {}), **({"fixed_params": fixed} if fixed else {})},
            "post": post, "maxlen": 300})
        return fbook

    # ------------------------------------------------------------ presets
    @_preset
    def spectra_lines(self, files: list[Path], labels: list[str], xtitle="Wavelength (nm)",
                      ytitle="Intensity (a.u.)", normalize=False, colors=None, key_corner="auto", xlim=None,
                      xlog=False):
        """Overlaid spectra (one file per curve, first two columns). Ordered series -> SEQ colours.
        xlog: logarithmic x axis (e.g. kinetics on a log time axis); points at x <= 0 are not shown."""
        cell = self._cell(); axes_mm = self._axes_mm(cell)
        g = self._new_graph_name()
        colors = colors or (seq_colors(len(files)) if len(files) > 2 else CAT[:len(files)])
        xs, ys, pts = [], [], []
        for k, f in enumerate(files):
            _, cols = read_csv(Path(f))
            y = cols[1]
            if normalize:
                m = max(y)
                y = [v / m for v in y]
                f = write_csv(self.work_dir / f"{self.name}_norm_{Path(f).stem}.csv", ["x", "y"], [cols[0], y])
            xs += cols[0]; ys += y
            pts.append((cols[0], y))
            b = self._import(Path(f))
            self._plot_xy(g, b, 1, 2, "line", new=(k == 0))
        self._no_legend(g)
        if xlog:
            keep = [(x, y) for x, y in zip(xs, ys) if x > 0]
            if not keep:
                raise ValueError("No points at x > 0 for a logarithmic x axis")
            xs, ys = [x for x, _ in keep], [y for _, y in keep]
            pts = [([x for x in px if x > 0], [y for x, y in zip(px, py) if x > 0]) for px, py in pts]
            lo, hi = xlim or (min(xs), max(xs))
            ax = Axis(10 ** math.floor(math.log10(lo) + 1e-9), log_hi(hi), log=True)
        else:
            ax = Axis(*(xlim or (min(xs), max(xs))))
        ylo, yhi, ystep = nice_range(min(0, min(ys)), max(ys) * 1.12)
        if min(ys) >= -0.02 * max(ys):               # non-negative data: start exactly at 0
            ylo = 0.0
        ay = Axis(ylo, yhi)
        self._axes(g, ax, ay, None if xlog else nice_step(ax.hi - ax.lo), ystep, xtitle, ytitle)
        for k, c in enumerate(colors):
            self._line_style(g, k, c)
        if len(files) > 1:                            # a single curve needs no key
            self._key(g, ax, ay, axes_mm, list(zip(labels, colors)), key_corner, points=pts)
        self.panels.append(Panel("normal", [g], cell))

    @_preset
    def kinetics_fit(self, file: Path, cols: list[int] | None = None, t_min=0.3, func="ExpDec2",
                     xtitle="Time delay (ps)", ytitle=r"\g(D)\i(A) (mOD)", key_corner="auto", fit_from=None, fit_window=None,
                     time_axis=None):
        """Scatter of kinetic traces on a log time axis with Origin NLFit curves on top (dashed; a lighter shade
        of each trace's colour when there are several traces, dark grey for a single one)."""
        if fit_from == "columns":
            return self._given_fit(file, ytitle, logarithmic=False, fit_window=fit_window, time_axis=time_axis)
        cell = self._cell(); axes_mm = self._axes_mm(cell)
        g = self._new_graph_name()
        header, data = read_csv(Path(file))
        cols = cols or list(range(2, len(header) + 1))
        sel = [i for i, t in enumerate(data[0]) if t >= t_min]
        self._import(Path(file))                  # full data kept in the project, though only t >= t_min is drawn
        fit_csv = write_csv(self.work_dir / f"{self.name}_{Path(file).stem}_fitrange.csv", header,
                            [[c[i] for i in sel] for c in data])
        fb = self._import(fit_csv)
        colors = CAT[:len(cols)]
        for k, ycol in enumerate(cols):           # only t >= t_min is shown (and fitted)
            self._plot_xy(g, fb, 1, ycol, "scatter", new=(k == 0))
            self._symbol_style(g, fb, ycol, colors[k])
        self._no_legend(g)
        ys = [v for c in cols for i, v in enumerate(data[c - 1]) if data[0][i] >= t_min]
        ax = Axis(10 ** math.floor(math.log10(t_min)), log_hi(max(data[0])), log=True)
        ylo, yhi, ystep = nice_range(min(ys), max(ys))
        ay = Axis(ylo, yhi)
        self._axes(g, ax, ay, None, ystep, xtitle, ytitle)
        for ycol in cols:
            ts, ys_ = [data[0][i] for i in sel], [data[ycol - 1][i] for i in sel]
            init = expdec2_init(ts, ys_) if func == "ExpDec2" else None
            self._fit(g, fb, 1, ycol, func, init, {"y0": 0}, t_min, max(data[0]), True)
        for k in range(len(cols)):                # fit curves are plotted after all scatter series
            self._line_style(g, len(cols) + k, fit_color(colors[k], len(cols)), width=SPEC["fit_pt"], dash=True)
        self._zero_line(g, ax)
        pts = [([data[0][i] for i in sel], [data[c - 1][i] for i in sel]) for c in cols]
        if self._sparse(ax, ay, axes_mm, pts):
            self.calls.append(self._fits_behind(g, len(cols), len(cols)))
        self._occupy(g, ax, ay, axes_mm, [([ax.lo, ax.hi], [0, 0])], "guide")
        self._key(g, ax, ay, axes_mm, [(header[c - 1], colors[k]) for k, c in enumerate(cols)], key_corner,
                  points=pts, kind="scatter")
        self.panels.append(Panel("normal", [g], cell))

    @_preset
    def linlog_kinetics(self, file: Path, split=2.0, t_lo=-1.0, xtitle="Time delay (ps)",
                        ytitle=r"\g(D)\i(A) (mOD)", left_frac=0.32, key_corner="auto"):
        """Time axis linear up to `split` (ps) and logarithmic after it: two layers, no gap."""
        cell = self._cell(); axes_mm = self._axes_mm(cell)
        gl, gr = self._new_graph_name() + "L", self._new_graph_name() + "R"
        header, data = read_csv(Path(file))
        b = self._import(Path(file))
        colors = CAT[:len(header) - 1]
        for k in range(2, len(header) + 1):
            self._plot_xy(gl, b, 1, k, "line", new=(k == 2))
        for k in range(2, len(header) + 1):
            self._plot_xy(gr, b, 1, k, "line", new=(k == 2))
        for g in (gl, gr):
            self._no_legend(g)
            for k, c in enumerate(colors):
                self._line_style(g, k, c)
        ys = [v for c in data[1:] for v in c]
        ylo, yhi, ystep = nice_range(min(ys), max(ys))
        nonneg = min(ys) >= -0.02 * max(ys)          # e.g. Kerr-gated PL counts: start at 0, no zero line
        if nonneg:
            ylo = 0.0
        ay = Axis(ylo, yhi)
        axl, axr = Axis(t_lo, split), Axis(split, log_hi(max(data[0])), log=True)
        self._axes(gl, axl, ay, 1.0, ystep, "", ytitle)
        self._axes(gr, axr, ay, None, ystep, None, "")
        if not nonneg:
            self._zero_line(gl, axl)
            self._zero_line(gr, axr)
        right_mm = (axes_mm[0], axes_mm[1], axes_mm[2] * (1 - left_frac), axes_mm[3])
        # a short log segment (e.g. 2-20 ps): Origin would label every integer; label 1, 2, 5 x 10^n instead
        ticks = short_log_ticks(axr.lo, axr.hi, right_mm[2], skip_lo=f"{split:g}")
        if ticks:
            # Origin would pull its x title up onto the hidden labels: the title is drawn here, centred on
            # the whole axis, where Origin puts it otherwise
            self._log_tick_labels(gr, axr, ay, right_mm, ticks)
            fx = (0.5 - left_frac) / (1 - left_frac) - 0.5 * text_width_mm(xtitle) / right_mm[2]
            self._label(gr, xtitle, axr.at(fx), ay.at(-SPEC["xtitle_top_mm"] / right_mm[3]))
        late = [i for i, t in enumerate(data[0]) if t >= split]
        if not nonneg:
            self._occupy(gr, axr, ay, right_mm, [([axr.lo, axr.hi], [0, 0])], "guide")
        self._key(gr, axr, ay, right_mm, [(f"{h}", c) for h, c in zip(header[1:], colors)], key_corner,
                  points=[([data[0][i] for i in late], [col[i] for i in late]) for col in data[1:]])
        self.panels.append(Panel("split", [gl, gr], cell, {"left_frac": left_frac, "xtitle": xtitle,
                                                               "split": split, "ay": ay,
                                                               "right_x_labels": not ticks}))

    @_preset
    def ta_map(self, file: Path, zlim=None, levels=40, xtitle="Wavelength (nm)", ytitle="Time delay (ps)",
               t_min=0.1, ztitle=r"\g(D)\i(A) (mOD)", scale="auto", time_axis="log", palette=None):
        """2D transient-absorption / time-resolved PL map: XYZ contour (handles non-uniform delays), log delay
        axis, no contour lines, colour bar on the right. scale: "diverging" (blue-white-red, symmetric about 0),
        "sequential" (viridis from 0 to the maximum; negative noise gets the lowest colour) or "auto"
        (sequential when the shown data has no real negative part: min >= -2 % of max).
        time_axis: "log" (delays from t_min) or "linear" (all delays). palette: colour stops (low to high) to
        use instead of the scale's own palette."""
        cell = self._cell()
        g = self._new_graph_name()
        header, data = read_csv(Path(file))
        linear = time_axis == "linear"
        # on a log axis the coherent artefact near 0 is not shown
        shown = [i for i, t in enumerate(data[0]) if linear or t >= t_min]
        zs = [c[i] for c in data[1:] for i in shown]
        if scale == "auto":
            scale = "sequential" if min(zs) >= -0.02 * max(zs) else "diverging"
        seq = scale == "sequential"
        zmax = zlim or (max(zs) if seq else max(abs(v) for v in zs))
        # nothing clipped (no white specks), but rounded up as little as possible: the tightest of the nice
        # limits for 4-6 ticks (6.07 -> +-7.5 rather than +-10; 32234 -> 0-40000)
        zmax, step = min((math.ceil(zmax / st) * st, -st)
                         for st in {nice_step(zmax if seq else 2 * zmax, n) for n in (4, 5, 6)})
        step = -step
        zlo, pal = (0.0, SEQUENTIAL_PAL) if seq else (-zmax, DIVERGING_PAL)
        if palette:
            pal = write_pal(self.work_dir / f"{self.name}_palette.pal", palette)
        cmap = (f'layer.cmap.zmin={zlo}; layer.cmap.zmax={zmax}; layer.cmap.numMajorLevels=1; '
                f'layer.cmap.numMinorLevels={levels}; layer.cmap.SetLevels(); layer.cmap.load("{pal}"); '
                f'layer.cmap.stretchPal=1; layer.cmap.updateScale(); Spectrum1.show=0;')
        b = self._import(Path(file))
        xyz = f"XYZ{self._book}"
        floor = zlo + 0.001 * (zmax - zlo)      # inside the lowest level: noise below 0 gets the lowest colour
        self.calls += [
            lt(f'newbook; win -r %H {xyz}; page.longname$="{display_name(Path(file).stem)} XYZ"; wks.ncols=3;', 30),
            lt(f"w2xyz iw:=[{b}]1! format:=xcol xlabel:=param param:=L ycol:=1 oz:=[{xyz}]1!(1,2,3);", 40)]
        zc = 3
        if seq:     # plot a copy of Z raised to the lowest level, max(z, floor); the data stay as measured
            zc = 4
            self.calls.append(lt(f"win -a {xyz}; wks.ncols=4; col(4)=(col(3)+{floor}+abs(col(3)-{floor}))/2; "
                                 f'wks.col4.lname$="Z (colour, >= 0)"; wks.col3.type=2;', 30))   # 2: disregard
        self.calls += [
            lt(f"win -a {xyz}; wks.col1.type=4; wks.col2.type=1; wks.col{zc}.type=6; "
               f"plotxyz iz:=[{xyz}]1!{zc} plot:=243 ogl:=<new template:=contour>; win -r %H {g}; "
               "page.speedmode=0; layer.maxpts=0;", 40),
            lt(f"win -a {g}; " + cmap, 30),
        ]
        self._no_legend(g)
        # colour bar = a thin contour layer of z = y, same palette and levels, scale on its right axis
        gc = g + "C"
        n = 101
        # 0.999 about the middle: the end rows must sit inside [zlo, zmax] or they get the "below"/"above" colour
        zbar = [(zlo + zmax) / 2 + 0.999 * (zmax - zlo) * (i / (n - 1) - 0.5) for i in range(n)]
        bar = write_csv(self.work_dir / f"{self.name}_colorbar.csv", ["x", "z", "zz"],
                        [[0.0] * n + [1.0] * n, zbar * 2, zbar * 2])
        cb = self._import(bar)
        self.calls += [
            lt(f"win -a {cb}; wks.col1.type=4; wks.col2.type=1; wks.col3.type=6; "
               f"plotxyz iz:=[{cb}]1!3 plot:=243 ogl:=<new template:=contour>; win -r %H {gc}; "
               "page.speedmode=0; layer.maxpts=0;", 40),
            lt(f"win -a {gc}; " + cmap, 30),
        ]
        self._no_legend(gc)
        az = Axis(zlo, zmax)
        self._axes(gc, Axis(0, 1), az, None, step, "", "", layer=0)
        # colour-bar labels follow the 10^n rule (0-40000 -> 0-4, 10^4 into the title); the right-hand room is
        # sized to the labels and the title, which breaks before its unit when longer than the frame is high
        f = axis_scale(az)
        title = pow10_title(ztitle, f)
        dec = max(0, -math.floor(math.log10(step / f) + 1e-9))
        lab_w = max(text_width_mm(f"{v / f:.{dec}f}") for v in (zlo, zmax))
        i = unit_open(title)
        if text_width_mm(title) > self._axes_mm(cell)[3] + 5.0 and i:
            title = title[:i].rstrip() + "%(CRLF)" + title[i:]
        lines = title.count("%(CRLF)") + 1
        right = max(SPEC["colorbar_room_mm"] - SPEC["colorbar_gap_mm"] - SPEC["colorbar_mm"]
                    + SPEC["margin"]["right"], 1.0 + lab_w + 1.4 + lines * TEXT_H_MM + 0.5)
        wl = [float(h) for h in header[1:]]
        ax = Axis(min(wl), max(wl))
        if linear:
            ts = [data[0][i] for i in shown]
            ay = Axis(min(ts), max(ts))
            self._axes(g, ax, ay, nice_step(ax.hi - ax.lo, 4), nice_step(ay.hi - ay.lo, 5), xtitle, ytitle)
        else:
            ay = Axis(t_min, log_hi(max(data[0])), log=True)
            self._axes(g, ax, ay, nice_step(ax.hi - ax.lo, 4), None, xtitle, ytitle)
        self.panels.append(Panel("map", [g, gc], cell, {
            "zmax": zmax, "ztitle": title, "zscale": f,
            "colorbar_room": SPEC["colorbar_gap_mm"] + SPEC["colorbar_mm"] + right - SPEC["margin"]["right"]}))

    @_preset
    def component_spectra(self, file: Path, prefix=r"\g(t) = ", xtitle="Wavelength (nm)",
                          ytitle="DAS (mOD)", key_corner="auto"):
        """Global-analysis component spectra (DAS/EAS/SAS): one colour per component, zero line,
        lifetimes as coloured text (taken from the column headers)."""
        cell = self._cell(); axes_mm = self._axes_mm(cell)
        g = self._new_graph_name()
        header, data = read_csv(Path(file))
        b = self._import(Path(file))
        colors = CAT[:len(header) - 1]
        for k in range(2, len(header) + 1):
            self._plot_xy(g, b, 1, k, "line", new=(k == 2))
        self._no_legend(g)
        ys = [v for c in data[1:] for v in c]
        ylo, yhi, ystep = nice_range(min(ys), max(ys) * 1.05)
        ax, ay = Axis(min(data[0]), max(data[0])), Axis(ylo, yhi)
        self._axes(g, ax, ay, nice_step(ax.hi - ax.lo, 4), ystep, xtitle, ytitle)
        for k, c in enumerate(colors):
            self._line_style(g, k, c)
        self._zero_line(g, ax)
        items = [((h if h == "long-lived" else prefix + h), c) for h, c in zip(header[1:], colors)]
        self._occupy(g, ax, ay, axes_mm, [([ax.lo, ax.hi], [0, 0])], "guide")
        self._key(g, ax, ay, axes_mm, items, key_corner, points=[(data[0], c) for c in data[1:]])
        self.panels.append(Panel("normal", [g], cell))

    @_preset
    def series_trend(self, file: Path, xtitle="Condition", ytitle="Value"):
        """Linear scatter. Optional labelled Y standard errors can be sparse."""
        header, cols = read_csv(Path(file))
        x, y = cols[:2]
        if not x or not all(math.isfinite(v) for col in (x, y) for v in col):
            raise ValueError("A series needs finite xy pairs")
        bars = len(header) >= 3 and header[2] in ("Y_local_SE", "Y_round_SE")
        errors = cols[2] if bars else [math.nan] * len(y)
        if any(e < 0 or math.isinf(e) for e in errors):
            raise ValueError("Invalid standard error")
        present = [i for i, e in enumerate(errors) if math.isfinite(e)]
        absent = [i for i, e in enumerate(errors) if not math.isfinite(e)]
        cell = self._cell()
        graph = self._new_graph_name()

        def subset(indices, count, tag):
            if len(indices) == len(x) and len(cols) == count:
                return Path(file)
            # Never give Origin a missing error as a numeric zero. Keep the
            # original precision, including near-coincident experimental x.
            target = self.work_dir / f"{self.name}_{Path(file).stem}_{tag}.csv"
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(header[:count])
                writer.writerows([col[i] for col in cols[:count]] for i in indices)
            return target

        if present:
            book = self._import(subset(present, 3, "with_SE"))
            self.calls.append(tool("set_column_designations", designations="XYE", sheet_name=book))
            self.calls.append(lt(f"win -t p origin {graph}; plotxy iy:=[{book}]1!(1,2,3,) "
                                 f"plot:=201 ogl:=[{graph}]1!;", 40))
            self._symbol_style(graph, book, 2, CAT[0], size=3.0)
        if absent:
            book = self._import(subset(absent, 2, "without_SE"))
            self._plot_xy(graph, book, 1, 2, "scatter", new=not present)
            self._symbol_style(graph, book, 2, CAT[0], size=3.0)
        self._no_legend(graph)
        xl, xh, xs = nice_range(min(x), max(x))
        low = min(y + [y[i] - errors[i] for i in present])
        high = max(y + [y[i] + errors[i] for i in present])
        yl, yh, ys = nice_range(low, high)
        self._axes(graph, Axis(xl, xh), Axis(yl, yh), xs, ys, xtitle, ytitle)
        self.panels.append(Panel("normal", [graph], cell))

    @_preset
    def spectral_peak_fit(self, file: Path, ytitle="Intensity"):
        """Linear spectral axis, signed component curves, supplied total fit and residuals."""
        return self._given_fit(file, ytitle, logarithmic=False, spectral=True)

    def _given_fit(self, file, ytitle, logarithmic, fit_window=None, spectral=False, time_axis=None):
        """Draw supplied fit values in contiguous runs. For TA, both panels share the fitted time window.
        time_axis: None (chosen from the data), "linear", "log" (points at t <= 0 not shown) or "linlog"
        (linear up to the 2 ps split, logarithmic after it, when the data cross the split)."""
        header, data = read_csv(Path(file))
        finite = math.isfinite
        self._import(Path(file))  # Keep the complete physical-time table in the Origin project.
        if logarithmic:
            keep = list(range(len(data[0])))
        else:
            residuals = data[header.index("Residual")]
            valid = [t for t, r in zip(data[0], residuals) if finite(t) and finite(r)]
            if not valid:
                raise ValueError("No finite residuals")
            lo, hi = fit_window if fit_window is not None else (min(valid), max(valid))
            keep = [i for i, t in enumerate(data[0]) if lo <= t <= hi]
        if not keep:
            raise ValueError("No observations inside the specified fit window")
        t = [data[0][i] for i in keep]
        columns = {k: [v[i] for i in keep] for k, v in zip(header[1:], data[1:])}
        observed, fitted, residual = (columns[k] for k in ("Observed", "Fit", "Residual"))
        visible = [y for y in observed if finite(y) and (y > 0 or not logarithmic)]
        if not visible:
            raise ValueError("No visible observations")
        peaks = [key for key in columns if key.startswith("Peak")] if spectral else []
        if spectral and not 1 <= len(peaks) <= 4:
            raise ValueError("Expected one to four Peak columns")
        lo, hi = min(t), max(t)
        split_at = 0.002 if "(ns)" in header[0] else 2.0
        # A long cross-zero trace needs room for its rising edge as well as late-time dynamics.
        mode = None if spectral else time_axis
        positive = [x for x in t if x > 0]
        if mode == "log" and (not positive or max(positive) <= min(positive)):
            mode = None
        if mode == "linlog" and not lo < split_at < hi:
            mode = None
        if mode is None:
            split = not spectral and not logarithmic and -5 * split_at <= lo <= 0 and hi >= 20 * split_at
        else:
            split = mode == "linlog"
        if mode == "log":
            plo, phi = min(positive), max(positive)
            axes = [(Axis(plo / (phi / plo) ** 0.012, phi * (phi / plo) ** 0.012, log=True), None)]
        elif mode == "linear":
            pad = (hi - lo) * 0.008
            axes = [(Axis(lo - pad, hi + pad), nice_step(hi - lo + 2 * pad, 5))]
        elif split:
            axes = [(Axis(lo - 0.02 * (split_at - lo), split_at), nice_step(split_at - lo, 3)),
                    (Axis(split_at, hi * (hi / split_at) ** 0.018, log=True), None)]
        elif not spectral and not logarithmic and lo > 0 and hi / lo >= 10:
            axes = [(Axis(lo / (hi / lo) ** 0.012, hi * (hi / lo) ** 0.012, log=True), None)]
        else:
            pad = (hi - lo) * 0.008 if not logarithmic else 0
            if lo == hi:
                pad = max(abs(lo) * 0.01, 1e-6)
            axes = [(Axis(lo - pad, hi + pad), nice_step(hi - lo + 2 * pad, 5))]
        if logarithmic:
            # the decay from the peak sets the bottom: noise before time zero would stretch the axis by decades
            peak = max(range(len(observed)), key=lambda i: observed[i] if finite(observed[i]) else -math.inf)
            decay = [y for y in observed[peak:] if finite(y) and y > 0] or visible
            bottom = max(min(decay), max(visible) * 1e-5)
            ay, ystep = Axis(10 ** math.floor(math.log10(bottom) + 1e-9), log_hi(max(visible) * 1.5), log=True), None
            chars = tick_label_chars(ay)
        else:
            values = visible + [y for y in fitted if finite(y)]
            values.extend(y for k in peaks for y in columns[k] if finite(y))
            lo, hi, ystep = nice_range(min(values), max(values))
            ay = Axis(lo, hi)
            chars = tick_label_chars(ay, ystep)
        cell = self._cell()
        axes_mm = self._axes_mm(cell, ylab_chars=chars)
        main_mm = (axes_mm[0], axes_mm[1], axes_mm[2], axes_mm[3] * (1 - 0.27) - 2.5)   # see _layer_rects
        prefix = self._new_graph_name()
        shown = [(x, y) for x, y in zip(t, observed) if finite(y) and (y > 0 or not logarithmic)]
        ob = self._import(write_csv(self.work_dir / f"{prefix}_observed.csv", [header[0], "Observed"],
                                    [[x for x, _ in shown], [y for _, y in shown]]))
        segments = []
        curves = [(key, CAT[i+2]) for i, key in enumerate(peaks)] if spectral else [("IRF", "#999999")]
        for key, color in curves + [("Fit", CAT[1])]:
            if key not in columns:
                continue
            start = None
            for i, y in enumerate(columns[key] + [math.nan]):
                if finite(y) and (not logarithmic or y > 0):
                    if start is None:
                        start = i
                    continue
                if start is None:
                    continue
                segment = self._import(write_csv(self.work_dir / f"{prefix}_{key}{len(segments)}.csv", [header[0], key],
                                                 [t[start:i], columns[key][start:i]]))
                segments.append((segment, "line" if i - start > 1 else "scatter", color,
                                 SPEC["fit_pt"] if key == "Fit" else 0.75))
                start = None
        sigma = columns.get("Sigma", [math.nan] * len(t))
        weighted = any(finite(s) and s > 0 and finite(r) for s, r in zip(sigma, residual))
        pairs = [(x, r / s if weighted else r) for x, r, s in zip(t, residual, sigma)
                 if finite(r) and (not weighted or (finite(s) and s > 0))]
        if not pairs:
            raise ValueError("No finite residuals")
        xt, yr = zip(*pairs)
        title = "Weighted residual" if weighted else "Residual"
        rb = self._import(write_csv(self.work_dir / f"{prefix}_residual.csv", [header[0], title], [xt, yr]))
        extent = max(map(abs, yr)) or 1.0
        lo, hi, step = nice_range(-extent, extent, target=3)
        main_graphs, residual_graphs = [], []
        pow10_y = False
        for column, (ax, xstep) in enumerate(axes):
            gm, gr = f"{prefix}M{column}", f"{prefix}R{column}"
            main_graphs.append(gm)
            residual_graphs.append(gr)
            self._plot_xy(gm, ob, 1, 2, "scatter", new=True)
            self._symbol_style(gm, ob, 2, CAT[0], size=1.6)
            for index, (book, kind, color, width) in enumerate(segments, 1):
                self._plot_xy(gm, book, 1, 2, kind)
                self._line_style(gm, index, color, width=width, dash=spectral and width == 0.75)
            self._plot_xy(gr, rb, 1, 2, "scatter", new=True)
            self._symbol_style(gr, rb, 2, CAT[0], size=1.4)
            self._no_legend(gm)
            self._no_legend(gr)
            self._axes(gm, ax, ay, xstep, ystep, "", ytitle)
            if logarithmic:
                pow10_y = self._auto_pow10(gm, "y", ax, ay, main_mm, ytitle)
            self._axes(gr, ax, Axis(lo, hi), xstep, step, header[0], title)
            self._zero_line(gr, ax)
        self.panels.append(Panel("split_residual" if split else "residual", main_graphs + residual_graphs, cell,
                                 {"frac": 0.27, "ylab_chars": chars, "pow10_y": pow10_y, "xtitle": header[0]}))

    @_preset
    def decay_residuals(self, file: Path, func="ExpDec2", tail_from_peak=0.3, t_max=None,
                        xtitle=None, ytitle="Counts", time_unit="ns", tail_from_peak_ns=None, fit_from=None,
                        time_axis=None):
        """TCSPC / Kerr decay on a log count axis with IRF, tail fit, and weighted residuals below.
        Times are in `time_unit` (ns for TCSPC, ps for Kerr-gated data): the x title (default "Time (<unit>)"),
        the tau labels and `tail_from_peak` (fit start after the peak) all use it. `tail_from_peak_ns` is the
        old name of `tail_from_peak`."""
        if fit_from == "columns":
            return self._given_fit(file, ytitle, logarithmic=True, time_axis=time_axis)
        cell = self._cell()
        gm, gr = self._new_graph_name() + "M", self._new_graph_name() + "R"
        header, data = read_csv(Path(file))
        t, y, irf = data[0], data[1], data[2]
        xtitle = xtitle or f"Time ({time_unit})"
        if tail_from_peak_ns is not None:
            tail_from_peak = tail_from_peak_ns
        ipk = max(range(len(y)), key=lambda i: y[i])
        t0 = t[ipk] + tail_from_peak
        t_max = t_max or t[-1]
        sel = [i for i, v in enumerate(t) if t0 <= v <= t_max]
        tcol = f"Time ({time_unit})"
        tail = write_csv(self.work_dir / f"{self.name}_{Path(file).stem}_tail.csv", [tcol, "Counts"],
                         [[t[i] - t[ipk] for i in sel], [y[i] for i in sel]])
        shifted = write_csv(self.work_dir / f"{self.name}_{Path(file).stem}_shifted.csv", [tcol, "Decay", "IRF"],
                            [[v - t[ipk] for v in t], y, [max(v, 0.5) for v in irf]])
        b = self._import(shifted)
        fb = self._import(tail)
        self._plot_xy(gm, b, 1, 3, "line", new=True)           # IRF first (behind)
        self._plot_xy(gm, b, 1, 2, "scatter")
        self._no_legend(gm)
        self._line_style(gm, 0, "#9E9E9E", width=0.75)
        self._symbol_style(gm, b, 2, CAT[0], size=1.6)
        span = nice_range(0, t_max - t[ipk], pad=0)[1]
        ax = Axis(-nice_step(span, 25), span)          # a little before the peak: -2 ns on a 50 ns axis
        ay = Axis(1, log_hi(max(y) * 1.5), log=True)
        chars = tick_label_chars(ay)
        axes_mm = self._axes_mm(cell, ylab_chars=chars)
        self._axes(gm, ax, ay, nice_step(ax.hi - ax.lo, 5), None, None, ytitle)

        rbook = f"R{self._book}"
        main_mm = (axes_mm[0], axes_mm[1], axes_mm[2], axes_mm[3] * (1 - 0.27) - 2.5)   # see _layer_rects
        pow10_y = self._auto_pow10(gm, "y", ax, ay, main_mm, ytitle)
        ts = [v - t[ipk] for v in t]
        self._occupy(gm, ax, ay, main_mm, [(ts, [max(v, 0.5) for v in irf])], "line")
        self._occupy(gm, ax, ay, main_mm, [(ts, y)], "scatter")

        def residuals(params, _data, gm=gm, gr=gr, fb=fb, rbook=rbook):
            expr = subst("y0+A1*exp(-x/t1)+A2*exp(-x/t2)" if func == "ExpDec2" else "y0+A1*exp(-x/t1)",
                         params, "rt")
            taus = sorted(v for k, v in params.items() if k.startswith("t"))
            texts = [f"\\g(t)\\-({i + 1}) = {tau:.2f} {time_unit}" for i, tau in enumerate(taus)]
            notes = [self._label_call(gm, tx, x, y_)
                     for tx, (x, y_) in zip(texts, self._key_positions(gm, ax, ay, main_mm, texts, "upper right"))]
            return notes + [
                # cross-book columns must go through range variables inside a column formula
                lt(f'newbook; win -r %H {rbook}; page.longname$="{display_name(Path(file).stem)} 加权残差"; '
                   f"wks.ncols=2; wks.nrows={len(sel)}; "
                   f"range rt=[{fb}]1!1, ry=[{fb}]1!2; col(1)=rt; col(2)=(ry-({expr}))/sqrt(ry+1);", 40),
                lt(f"win -t p origin {gr}; plotxy iy:=[{rbook}]1!(1,2) plot:=200 ogl:=[{gr}]1!;", 40),
            ]
        self._fit(gm, fb, 1, 2, func,
                  # starting lifetimes scale with the axis: 1 and 5 ns on a 50 ns axis, as before
                  {"A1": max(y) / 2, "t1": span / 50, "A2": max(y) / 4, "t2": span / 10} if func == "ExpDec2" else None,
                  None, t0 - t[ipk], t_max - t[ipk], False, on_result=residuals)
        self._line_style(gm, 2, CAT[1], width=SPEC["fit_pt"])
        self.calls += [
            tool("remove_graph_label", label_name="Legend", graph_name=gr, stop=False, maxlen=40),
            tool("set_plot_color", color=FIT_COLOR, plot_index=0, graph_name=gr, maxlen=40),
            tool("set_plot_line_width", width=0.5, plot_index=0, graph_name=gr, maxlen=40),
        ]
        self._axes(gr, ax, Axis(-6, 6), nice_step(ax.hi - ax.lo, 5), 5, xtitle, "Res.")
        self._zero_line(gr, ax)
        self.panels.append(Panel("residual", [gm, gr], cell, {"frac": 0.27, "ylab_chars": chars, "pow10_y": pow10_y}))

    @_preset
    def power_law(self, file: Path, fit_points: int | None = None, xtitle=r"Fluence (\g(m)J cm\+(-2))",
                  ytitle="Signal (a.u.)"):
        """Log-log scatter with error bars and an Allometric1 (a*x^b) fit; slope annotated. The fit takes the
        longest low-fluence run that still follows one power law (reduced chi^2 of a straight line in log-log
        <= 2, at least 5 points); the fitted line is drawn over the whole range, so saturation shows as the
        high-fluence points falling away from it. On the 30 simulated sets the slope is within 1.1 % of the
        true exponent on average (worst 3.8 %)."""
        cell = self._cell()
        g = self._new_graph_name()
        header, data = read_csv(Path(file))
        x, y = data[0], data[1]
        n_fit = fit_points or self._power_regime(x, y, data[2])
        fit_csv = write_csv(self.work_dir / f"{self.name}_{Path(file).stem}_fit.csv", header[:2], [x[:n_fit], y[:n_fit]])
        b = self._import(Path(file))
        fb = self._import(fit_csv)
        self.calls.append(lt(f"win -t p origin {g}; plotxy iy:=[{b}]1!(1,2,3) plot:=201 ogl:=[{g}]1!;", 40))
        self._no_legend(g)
        self._symbol_style(g, b, 2, CAT[0], size=3.2)
        self.calls.append(tool("set_error_bar_style", plot_index=1, line_width=0.5, cap_width=2,
                               color=FIT_COLOR, graph_name=g, stop=False, maxlen=40))
        ax = Axis(*log_range(min(x), max(x)), log=True)
        ay = Axis(*log_range(min(y), max(y)), log=True)
        chars = tick_label_chars(ay)
        self._axes(g, ax, ay, None, None, xtitle, ytitle)
        axes_mm = self._axes_mm(cell, ylab_chars=chars)
        flags = {"pow10_x": self._auto_pow10(g, "x", ax, ay, axes_mm, xtitle),
                 "pow10_y": self._auto_pow10(g, "y", ax, ay, axes_mm, ytitle)}
        self._occupy(g, ax, ay, axes_mm, [(x, y)], "scatter")
        self._occupy(g, ax, ay, axes_mm, [(x, [v + e for v, e in zip(y, data[2])]),
                                          (x, [max(v - e, 1e-300) for v, e in zip(y, data[2])])], "scatter")

        def slope_note(params, data_, g=g, ax=ax, ay=ay):
            b_err = ((data_.get("parameters") or {}).get("b") or {}).get("error")
            text = "slope = " + fmt_pm(params["b"], b_err)
            (x0, y0), = self._key_positions(g, ax, ay, axes_mm, [text], "upper left")
            return [self._label_call(g, text, x0, y0)]
        sl, b0 = lsq([math.log(v) for v in x[:n_fit]], [math.log(v) for v in y[:n_fit]])
        self._occupy(g, ax, ay, axes_mm, [([x[0], x[-1]], [math.exp(b0 + sl * math.log(v)) for v in (x[0], x[-1])])])
        self._fit(g, fb, 1, 2, "Allometric1", {"a": y[0] / x[0], "b": 1.0}, None, x[0], x[-1],
                  True, on_result=slope_note)
        self._line_style(g, 2, FIT_COLOR, width=SPEC["fit_pt"], dash=True)    # 0 scatter, 1 error bars, 2 fit
        if self._sparse(ax, ay, axes_mm, [(x, y)]):
            self.calls.append(self._fits_behind(g, 2, 1))
        self.panels.append(Panel("normal", [g], cell, {"ylab_chars": chars, **flags}))

    @staticmethod
    def _power_regime(x, y, err, start=5, chi2_max=2.0) -> int:
        """Number of leading points that follow one power law (see power_law)."""
        lx, ly = [math.log(v) for v in x], [math.log(v) for v in y]
        best = min(start, len(x))
        for k in range(best, len(x) + 1):
            sl, b0 = lsq(lx[:k], ly[:k])
            chi2 = sum(((ly[i] - b0 - sl * lx[i]) * y[i] / err[i]) ** 2 for i in range(k)) / (k - 2)
            if chi2 <= chi2_max:
                best = k
        return best

    @_preset
    def polar(self, file: Path, spoke_deg=30, label_deg=30, rings=None, labels=None, ring_deg=-15, note=None,
              ring_values=False):
        """Polar plot drawn in a square cartesian layer: outer circle, dashed rings, light spokes,
        angle labels outside the circle, two channels as lines.
        As in Nature's polar SHG figures (e.g. CrI3, Nature 2019, Fig. 2g-i): channel key at the lower right,
        `note` (e.g. the excitation wavelength) centred below the circle, and no radial values (the pattern
        shape is the result; numbers inside the circle cover the data). ring_values=True adds them back
        along `ring_deg` with an "r (unit)" label."""
        cell = self._cell()
        g = self._new_graph_name()
        header, data = read_csv(Path(file))
        th = [math.radians(v) for v in data[0]]
        r_lo, r_hi, r_step = nice_range(0, max(max(data[1]), max(data[2])), rings or 3, pad=0.02)
        r_hi = max(r_hi, r_step)
        nan = float("nan")
        cols = []
        for ch in (data[1], data[2]):
            xs = [r * math.cos(t) for r, t in zip(ch, th)] + [ch[0] * math.cos(th[0])]
            ys = [r * math.sin(t) for r, t in zip(ch, th)] + [ch[0] * math.sin(th[0])]
            cols += [xs, ys]
        n = max(len(c) for c in cols)
        cols = [c + [nan] * (n - len(c)) for c in cols]
        dfile = write_csv(self.work_dir / f"{self.name}_{Path(file).stem}_xy.csv", ["x1", "y1", "x2", "y2"], cols)
        gx, gy, ox, oy, sx, sy = [], [], [], [], [], []
        circle = [2 * math.pi * i / 180 for i in range(181)]
        k = 1
        while k * r_step < r_hi - 1e-9:
            gx += [k * r_step * math.cos(a) for a in circle] + [nan]
            gy += [k * r_step * math.sin(a) for a in circle] + [nan]
            k += 1
        ox += [r_hi * math.cos(a) for a in circle]
        oy += [r_hi * math.sin(a) for a in circle]
        for a in range(0, 180, spoke_deg):
            ra = math.radians(a)
            sx += [r_hi * math.cos(ra), -r_hi * math.cos(ra), nan]
            sy += [r_hi * math.sin(ra), -r_hi * math.sin(ra), nan]
        m = max(len(gx), len(ox), len(sx))
        pad = lambda c: c + [nan] * (m - len(c))
        gfile = write_csv(self.work_dir / f"{self.name}_polargrid.csv", ["gx", "gy", "ox", "oy", "sx", "sy"],
                          [pad(gx), pad(gy), pad(ox), pad(oy), pad(sx), pad(sy)])
        gb, db = self._import(gfile), self._import(dfile)
        self._plot_xy(g, gb, 5, 6, "line", new=True)      # spokes
        self._plot_xy(g, gb, 1, 2, "line")                 # rings
        self._plot_xy(g, gb, 3, 4, "line")                 # outer circle
        self._plot_xy(g, db, 1, 2, "line")
        self._plot_xy(g, db, 3, 4, "line")
        self._line_style(g, 0, "#C8C8C8", width=0.5)
        self._line_style(g, 1, "#B4B4B4", width=0.5, dash=True)
        self._line_style(g, 2, "#000000", width=SPEC["axis_pt"])
        self._line_style(g, 3, CAT[0], width=1.0)
        self._line_style(g, 4, CAT[1], width=1.0)
        lim = r_hi * 1.22
        a = Axis(-lim, lim)
        self._axes(g, a, a, None, None, "", "")
        side = self._polar_side(cell, bool(note))
        mm_per_unit = side / (2 * lim)
        box_h = SPEC["font_pt"] * 0.3528 * 1.15 / mm_per_unit          # text box height, data units
        gap = 0.6 / mm_per_unit
        for deg in range(0, 360, label_deg):
            ra = math.radians(deg)
            w = text_width_mm(f"{deg}o") / mm_per_unit
            rr = r_hi + gap + 0.5 * (abs(w * math.cos(ra)) + abs(box_h * math.sin(ra)))
            cx, cy = rr * math.cos(ra), rr * math.sin(ra)
            self._label(g, f"{deg}\\+(o)", cx - w / 2, cy + box_h / 2)
        rd = math.radians(ring_deg)
        small = SPEC["font_pt"] - 1
        for k in range(1, int(round(r_hi / r_step)) + 1) if ring_values else ():
            text = f"{k * r_step:g}"
            w = text_width_mm(text, small) / mm_per_unit
            rr = k * r_step - 0.5 * w
            self._label(g, text, rr * math.cos(rd) - w / 2, rr * math.sin(rd) - 0.15 * box_h,
                        size=small, rgb="110,110,110")
        # channel key in the lower-right corner of the square
        names = list(labels) if labels else [h.split(" (")[0] for h in header[1:3]]
        line_u = SPEC["key_line_mm"] / mm_per_unit
        key_x = lim - 0.03 * lim - max(text_width_mm(nm) for nm in names) / mm_per_unit
        for j, (nm, c) in enumerate(zip(names, CAT[:2])):
            self._label(g, nm, key_x, -lim + 0.03 * lim + (len(names) - j) * line_u, rgb=hex_rgb(c))
        if note:                                     # condition label centred below the circle
            self._label(g, note, -text_width_mm(note) / mm_per_unit / 2, -lim - 0.5 / mm_per_unit)
        unit = header[1].split("(")[-1].rstrip(")") if "(" in header[1] else ""
        if unit and ring_values:
            t = f"r ({unit})"
            self._label(g, t, lim - text_width_mm(t, small) / mm_per_unit - 0.03 * lim, lim - 0.03 * lim,
                        size=small, rgb="110,110,110")
        self.panels.append(Panel("polar", [g], cell, {"note": bool(note)}))

    @staticmethod
    def _polar_side(cell, note=False) -> float:
        """Side of the square polar layer; a note below the circle needs ~4.5 mm more height."""
        return min(cell[2], cell[3]) - (8.5 if note else 4.0)

    @_preset
    def stacked_offset(self, files: list[Path], labels: list[str], reference: Path | None = None,
                       offset=None, xtitle=r"2\g(q) (deg)", ytitle="Intensity (a.u.)", xlim=None, ref_label="Ref."):
        """Patterns offset vertically (bottom = first file), label at the right end of each trace,
        optional reference card as sticks underneath. Y tick labels hidden (offset data)."""
        cell = self._cell(); axes_mm = self._axes_mm(cell)
        g = self._new_graph_name()
        series = [read_csv(Path(f))[1] for f in files]
        peak = max(max(c[1]) for c in series)
        base = min(min(c[1]) for c in series)
        offset = offset or peak * 0.45
        colors = seq_colors(len(files))
        stick_h = 0.0
        if reference:
            _, ref = read_csv(Path(reference))
            stick_h = offset * 0.8
            xs, ys = [], []
            for tt, rel in zip(ref[0], ref[2]):
                xs += [tt, tt, float("nan")]
                ys += [0.0, rel / 100 * stick_h, float("nan")]
            stick_csv = write_csv(self.work_dir / f"{self.name}_sticks.csv", ["2Theta", "Rel"], [xs, ys])
        lo = stick_h * 1.25 if reference else 0.0
        for k, f in enumerate(files):
            hdr, cols = read_csv(Path(f))
            shifted = write_csv(self.work_dir / f"{self.name}_off_{Path(f).stem}.csv", hdr,
                                [cols[0], [v - base + lo + k * offset for v in cols[1]]])
            b = self._import(shifted)
            self._plot_xy(g, b, 1, 2, "line", new=(k == 0))
        if reference:
            b = self._import(stick_csv)
            self._plot_xy(g, b, 1, 2, "line")
        self._no_legend(g)
        x0 = series[0][0]
        ax = Axis(*(xlim or (min(x0), max(x0))))
        top = lo + (len(files) - 1) * offset + peak - base
        ay = Axis(0, top * 1.05)
        self._axes(g, ax, ay, nice_step(ax.hi - ax.lo, 5), None, xtitle, ytitle, y_values=False)
        for k, c in enumerate(colors):
            self._line_style(g, k, c, width=0.75)
        if reference:
            self._line_style(g, len(files), FIT_COLOR, width=0.75)
        w_frac = 1 - 0.02 - max(text_width_mm(t) for t in labels) / axes_mm[2]
        per_mm = (ay.hi - ay.lo) / axes_mm[3]
        text_h = SPEC["font_pt"] * 0.3528 * 1.1 * per_mm
        tail = [read_csv(Path(f))[1] for f in files]
        for k, (t, c) in enumerate(zip(labels, colors)):
            xs_, ys_ = tail[k][0], tail[k][1]
            x_cut = ax.at(w_frac)
            right = [v for xv, v in zip(xs_, ys_) if xv >= x_cut] or ys_[-20:]
            base_k = max(right) - base + lo + k * offset            # highest point under the label
            self._label(g, t, x_cut, base_k + 0.8 * per_mm + text_h, rgb=hex_rgb(c))
        if reference:
            self._label(g, ref_label, ax.at(w_frac), stick_h * 1.15, rgb="48,48,48")
        self.panels.append(Panel("normal", [g], cell, {"hide_y_labels": True}))

    @_preset
    def dual_y_waveform(self, file: Path, left_col=3, right_col=2, time_scale=1e-3, xtitle=r"Time (\g(m)s)",
                        ltitle=r"\i(V)\-(DS) (V)", rtitle=r"\i(V)\-(GS) (V)", left_band=0.5, right_band=0.36):
        """Two quantities against time with independent left/right axes. The left trace occupies the
        lower part and the right trace the upper part of the box, so they do not overlap; axis titles and
        tick labels are coloured like their traces."""
        cell = self._cell()
        g = self._new_graph_name()
        header, data = read_csv(Path(file))
        t = [v * time_scale for v in data[0]]
        f = write_csv(self.work_dir / f"{self.name}_{Path(file).stem}_us.csv", header, [t] + data[1:])
        b = self._import(f)
        self.calls += [lt(f"win -t p DoubleY {g}; plotxy iy:=[{b}]1!(1,{left_col}) plot:=200 ogl:=[{g}]1!; "
                          f"plotxy iy:=[{b}]1!(1,{right_col}) plot:=200 ogl:=[{g}]2!;", 40)]
        self._no_legend(g)
        self._line_style(g, 0, CAT[0], width=0.75, layer=0)
        self._line_style(g, 0, CAT[1], width=0.75, layer=1)
        yl, yr = data[left_col - 1], data[right_col - 1]
        ax = Axis(*nice_range(min(t), max(t), 7, pad=0)[:2])
        # left trace in the lower `left_band` of the box, right trace in the upper `right_band`
        # grow the range a step at a time until the left trace stays below `left_band` of the height
        # and the right trace stays above 1 - right_band (nice tick steps make a closed form awkward)
        l_step = nice_step((max(yl) - min(yl)) / left_band, 5)
        l_lo = math.floor((min(yl) - 0.03 * (max(yl) - min(yl))) / l_step) * l_step
        l_hi = math.ceil(max(yl) / l_step) * l_step
        while (max(yl) - l_lo) / (l_hi - l_lo) > left_band:
            l_hi += l_step
        r_step = nice_step((max(yr) - min(yr)) / right_band, 5)
        r_hi = math.ceil((max(yr) + 0.04 * (max(yr) - min(yr))) / r_step) * r_step
        r_lo = math.floor(min(yr) / r_step) * r_step
        while (min(yr) - r_lo) / (r_hi - r_lo) < 1 - right_band:
            r_lo -= r_step
        self._axes(g, ax, Axis(l_lo, l_hi), nice_step(ax.hi - ax.lo, 7), l_step, xtitle, ltitle, layer=0)
        self._axes(g, ax, Axis(r_lo, r_hi), None, r_step, None, rtitle, layer=1)
        chars = max(tick_label_chars(Axis(l_lo, l_hi), l_step), 2)
        self.panels.append(Panel("dualy", [g], cell, {"ylab_chars": chars, "rtitle": rtitle}))


    # ================================================================ semiconductor-device presets
    def _linfit(self, fit_book, on_result):
        """Origin linear fit (MCP linear_fit) of column 2 vs column 1 of `fit_book`."""
        def post(data):
            p = data.get("parameters") or {}
            return on_result(p["Slope"]["value"], p["Intercept"]["value"], p["Slope"].get("error"))
        self.calls.append({"tool": "linear_fit", "args": {"x_col": 0, "y_col": 1, "sheet_name": self._sheet(fit_book)},
                           "post": post, "maxlen": 300})

    def _curve(self, graph, name, x_expr_grid, y_expr, n=200, layer=1, color=FIT_COLOR, dash=True,
               width=SPEC["fit_pt"], title="拟合线"):
        """Plot y_expr(col(1)) on a grid as a dashed guide/fit line (returns the calls)."""
        return [lt(f'newbook; win -r %H {name}; page.longname$="{title}"; wks.ncols=2; wks.nrows={n}; '
                   f"col(1)={x_expr_grid}; col(2)={y_expr};", 40),
                lt(f"plotxy iy:=[{name}]1!(1,2) plot:=200 rescale:=0 ogl:=[{graph}]{layer}!;", 40),
                # `set` acts on the active layer: activate the graph first
                lt(f"win -a {graph}; layer -s {layer}; set {name}_B -c color({hex_rgb(color)}); "
                   f"set {name}_B -w {round(width * 500)};" + (f" set {name}_B -d 1;" if dash else ""), 40)]

    def _pow10_labels(self, graph, which: str, ax: "Axis", ay: "Axis", axes_mm, step: int = 1, layer: int = 0,
                      title: str | None = None):
        """Write '10^n' tick labels for a log axis ('x' or 'y'); Origin's own labels and title on that axis are
        hidden in finish() (panel extra 'pow10_x'/'pow10_y'), and `title` is drawn here instead, clear of the
        labels (Origin re-positions its own titles against its hidden labels). Ticks every `step` decades."""
        axis = ax if which == "x" else ay
        d0, d1 = math.ceil(math.log10(axis.lo) - 1e-9), math.floor(math.log10(axis.hi) + 1e-9)   # decades inside the axis
        h_mm = SPEC["font_pt"] * 0.3528 * 1.15
        widest = 0.0
        for d in range(d0, d1 + 1, step):
            text = f"10\\+({d})"
            w_mm = text_width_mm(text)
            widest = max(widest, w_mm)
            if which == "y":
                fx = -(1.2 + w_mm) / axes_mm[2]
                fy = ay.frac(10 ** d) + 0.5 * h_mm / axes_mm[3]
            else:
                fx = ax.frac(10 ** d) - 0.5 * w_mm / axes_mm[2]
                fy = -1.0 / axes_mm[3]
            self._label(graph, text, ax.at(fx), ay.at(fy), layer=layer)
        self.calls.append(lt(f"win -a {graph}; layer -s {layer + 1}; layer.{which}.inc={step};", 20))
        if title:
            tw = text_width_mm(title)
            if which == "y":       # rotated 90 deg, centred on the axis, left of the labels
                fx = -(1.2 + widest + 1.2 + h_mm) / axes_mm[2]
                fy = 0.5 + 0.5 * tw / axes_mm[3]
            else:                  # centred under the labels
                fx = 0.5 - 0.5 * tw / axes_mm[2]
                fy = -(1.0 + h_mm + 0.8) / axes_mm[3]
            call = self._label_call(graph, title, ax.at(fx), ay.at(fy), layer=layer)
            if which == "y":
                base_post = call["post"]

                def post(data, base_post=base_post, graph=graph, layer=layer):
                    n = data.get("label_name", "Text")
                    return base_post(data) + [lt(f"win -a {graph}; layer -s {layer + 1}; {n}.rotate=90;", 20)]
                call["post"] = post
            self.calls.append(call)
        return widest

    def _log_tick_labels(self, graph, ax: "Axis", ay: "Axis", axes_mm, values, layer: int = 0):
        """Ticks and plain labels for a short log x axis (see short_log_ticks). Origin cannot be held to decade
        ticks on such an axis (it ticks every integer), so its x ticks and labels are switched off in
        _style_page (panel extra right_x_labels=False) and all are drawn here: major ticks at the labelled
        values, half-length minor ticks at the other k x 10^n (k = 1..9) inside the axis."""
        major = SPEC["tick_pt"] * 0.3528
        d0, d1 = math.floor(math.log10(ax.lo)), math.floor(math.log10(ax.hi))
        minor = [k * 10.0 ** d for d in range(d0, d1 + 1) for k in range(1, 10)
                 if ax.lo * 1.0001 < k * 10.0 ** d < ax.hi * 0.9999]
        for j, v in enumerate(sorted(set(values) | set(minor))):
            big = any(abs(v / m - 1) < 1e-6 for m in values)
            y1 = ay.at((major if big else major / 2) / axes_mm[3])
            self.calls.append(lt(f"win -a {graph}; layer -s {layer + 1}; draw -n tk{j} -l {{{v},{ay.lo},{v},{y1}}}; "
                                 f"tk{j}.color=color(0,0,0); tk{j}.linewidth={SPEC['axis_pt']};", 30))
        for v in values:
            text = f"{v:g}"
            self._label(graph, text, ax.at(ax.frac(v) - 0.5 * text_width_mm(text) / axes_mm[2]),
                        ay.at(-SPEC["tick_label_top_mm"] / axes_mm[3]), layer=layer)
        if ax.frac(values[-1]) > 0.95:          # last label at the right end: room for its overhang
            self._overhang[graph] = max(self._overhang.get(graph, 0.0),
                                        text_width_mm(f"{values[-1]:g}") / 2 + 0.4)

    def _auto_pow10(self, graph, which: str, ax: "Axis", ay: "Axis", axes_mm, title, layer: int = 0) -> bool:
        """On a log axis whose decade labels would be long (10000, 0.001), draw 10^n labels instead (and the
        axis title, see _pow10_labels). Returns True when it did; the panel then needs pow10_x / pow10_y."""
        axis = ax if which == "x" else ay
        if not axis.log:
            return False
        d0, d1 = math.ceil(math.log10(axis.lo) - 1e-9), math.floor(math.log10(axis.hi) + 1e-9)   # decades inside the axis
        if max(len(f"{10.0 ** d:g}") for d in range(d0, d1 + 1)) <= 4:
            return False
        self._pow10_labels(graph, which, ax, ay, axes_mm, step=2 if d1 - d0 > 6 else 1, layer=layer, title=title)
        return True

    @staticmethod
    def _unit_scale(vmax: float, unit: str) -> tuple[float, str]:
        for f, pre in ((1, ""), (1e3, "m"), (1e6, "\\g(m)"), (1e9, "n"), (1e12, "p")):
            if vmax * f >= 1:
                return f, pre + unit
        return 1e12, "p" + unit

    @_preset
    def transfer_curves(self, file: Path, xtitle=r"\i(V)\-(GS) (V)", ytitle=r"|\i(I)\-(D)| (A)", ss_curve=0,
                        headroom_dec=2):
        """Transfer curves on a log current axis; subthreshold swing from an Origin linear fit of
        log10|I_D| over the steepest decade-and-a-half, drawn as a dashed segment; I_on/I_off from the data."""
        cell = self._cell(); axes_mm = self._axes_mm(cell, ylab_chars=5)
        g = self._new_graph_name()
        header, data = read_csv(Path(file))
        v = data[0]
        b = self._import(Path(file))
        colors = CAT[:len(header) - 1]
        for k in range(2, len(header) + 1):
            self._plot_xy(g, b, 1, k, "line", new=(k == 2))
        self._no_legend(g)
        for k, c in enumerate(colors):
            self._line_style(g, k, c)
        cur = data[1 + ss_curve]
        lg = [math.log10(max(i_, 1e-300)) for i_ in cur]
        floor = sorted(cur)[len(cur) // 10]
        # subthreshold window: 1.5 decades above the noise floor up to 4 decades below the on-current
        # (3 if that leaves < 4 points), rising edge only (first contiguous run) so floor noise cannot
        # steepen the fit. On 20 simulated devices this recovers the true SS to +2.6 % (worst 6 %).
        lo_dec = math.log10(floor) + 1.5
        start = next(j for j, y in enumerate(lg) if y >= lo_dec)
        for hi_off in (4.0, 3.0):
            hi_dec = math.log10(max(cur)) - hi_off
            win = []
            for j in range(start, len(lg)):
                if lg[j] > hi_dec:
                    break
                win.append(j)
            if len(win) >= 4:
                break
        fit = write_csv(self.work_dir / f"{self.name}_{Path(file).stem}_ss.csv", ["V_GS", "log10I"],
                        [[v[j] for j in win], [lg[j] for j in win]])
        fb = self._import(fit)
        ax = Axis(min(v), max(v))
        # empty decades above the on-current leave a free band for the SS and on/off notes
        ay = Axis(10 ** math.floor(math.log10(floor)),
                  10 ** (math.ceil(math.log10(max(max(c) for c in data[1:]))) + headroom_dec), log=True)
        self._axes(g, ax, ay, nice_step(ax.hi - ax.lo, 4), None, xtitle, ytitle)
        decades = round(math.log10(ay.hi / ay.lo))
        lab_w = self._pow10_labels(g, "y", ax, ay, axes_mm, step=2 if decades > 6 else 1, title=ytitle)
        on_off = max(cur) / floor
        span = v[win[-1]] - v[win[0]]
        x0, x1 = v[win[0]] - 0.25 * span, v[win[-1]] + 0.25 * span

        def note(slope, intercept, err, g=g, ax=ax, ay=ay):
            ss = 1000.0 / slope
            ss_err = 1000.0 * err / slope ** 2 if err else None
            grid = f"{x0}+(data(1,50)-1)/49*({x1}-{x0})"
            calls = self._curve(g, f"SS{self._book}", grid, f"10^({intercept:.8g}+({slope:.8g})*col(1))", n=50,
                                title=f"{display_name(Path(file).stem)} 亚阈值拟合")
            text1 = "SS = " + (fmt_pm(ss, ss_err) if ss_err else f"{ss:.0f}") + " mV dec\\+(-1)"
            text2 = f"\\i(I)\\-(on)/\\i(I)\\-(off) = 10\\+({math.log10(on_off):.0f})"
            (xa, ya), (xb, yb) = self._key_positions(g, ax, ay, axes_mm, [text1, text2], "upper left")
            return calls + [self._label_call(g, text1, xa, ya), self._label_call(g, text2, xb, yb)]
        self._linfit(fb, note)
        labels = [h.replace("V_DS", "\\i(V)\\-(DS)") for h in header[1:]]
        self._key(g, ax, ay, axes_mm, list(zip(labels, colors)), "lower right",
                  points=[(v, c) for c in data[1:]])
        self.panels.append(Panel("normal", [g], cell, {"ylab_chars": 5, "pow10_y": lab_w}))

    @_preset
    def output_curves(self, file: Path, xtitle=r"\i(V)\-(DS) (V)", ylabel=r"\i(I)\-(D)"):
        """Output curves (I_D vs V_DS) for a set of gate voltages, ordered colours, current auto-scaled."""
        cell = self._cell(); axes_mm = self._axes_mm(cell)
        g = self._new_graph_name()
        header, data = read_csv(Path(file))
        f, unit = self._unit_scale(max(max(c) for c in data[1:]), "A")
        scaled = write_csv(self.work_dir / f"{self.name}_{Path(file).stem}_scaled.csv", header,
                           [data[0]] + [[x * f for x in c] for c in data[1:]])
        b = self._import(scaled)
        colors = seq_colors(len(header) - 1)
        for k in range(2, len(header) + 1):
            self._plot_xy(g, b, 1, k, "line", new=(k == 2))
        self._no_legend(g)
        for k, c in enumerate(colors):
            self._line_style(g, k, c)
        ys = [x * f for c in data[1:] for x in c]
        ax = Axis(0, max(data[0]))
        ylo, yhi, ystep = nice_range(0, max(ys) * 1.05)
        items = list(zip([h.replace("V_GS", "\\i(V)\\-(GS)") for h in header[1:]], colors))[::-1]
        # the curves climb steeply from the origin, so the key needs room above them in the upper left
        kw, kh = max(text_width_mm(t) for t, _ in items), (len(items) - 1) * SPEC["key_line_mm"] + TEXT_H_MM
        x_key = (0.04 * axes_mm[2] + kw + 1.0) / axes_mm[2] * ax.hi
        top = max(x * f for c in data[1:] for v, x in zip(data[0], c) if v <= x_key)
        while (yhi - top) / yhi * axes_mm[3] < kh + 0.04 * axes_mm[3] + 1.5:
            yhi += ystep
        ay = Axis(0, yhi)
        self._axes(g, ax, ay, nice_step(ax.hi, 5), ystep, xtitle, f"{ylabel} ({unit})")
        self._key(g, ax, ay, axes_mm, items, "upper left", points=[(data[0], [x * f for x in c]) for c in data[1:]])
        self.panels.append(Panel("normal", [g], cell))

    @_preset
    def nyquist(self, files: list[Path], labels: list[str], mark_decades=True):
        """Nyquist plot with a true 1:1 aspect ratio (same ohms per mm on both axes); frequency decades of
        the first spectrum labelled."""
        cell = self._cell(); axes_mm = self._axes_mm(cell)
        g = self._new_graph_name()
        colors = CAT[:len(files)]
        series = [read_csv(Path(f))[1] for f in files]
        for k, f in enumerate(files):
            b = self._import(Path(f))
            self._plot_xy(g, b, 2, 3, "scatter", new=(k == 0))
            self._symbol_style(g, b, 3, colors[k], size=2.4)
        self._no_legend(g)
        xmax = max(max(c[1]) for c in series)
        ymax = max(max(c[2]) for c in series)
        per_mm = max(xmax * 1.05 / axes_mm[2], ymax * 1.25 / axes_mm[3])      # ohm per mm, same on both axes
        step = nice_step(per_mm * axes_mm[2], 5)
        ax, ay = Axis(0, per_mm * axes_mm[2]), Axis(0, per_mm * axes_mm[3])
        self._axes(g, ax, ay, step, step, r"\i(Z)' (\g(W))", r"-\i(Z)'' (\g(W))")
        self._key(g, ax, ay, axes_mm, list(zip(labels, colors)), "auto",
                  points=[(c[1], c[2]) for c in series], kind="scatter")
        if mark_decades:
            f0, z0 = series[0][0], series[0]
            small = SPEC["font_pt"] - 1
            th = small * 0.3528 * 1.15
            for dec in range(-1, 7):
                j = min(range(len(f0)), key=lambda q: abs(math.log10(f0[q]) - dec))
                if abs(math.log10(f0[j]) - dec) < 0.05 and z0[2][j] > 0.08 * ay.hi:
                    txt = {6: "1 MHz", 5: "100 kHz", 4: "10 kHz", 3: "1 kHz", 2: "100 Hz", 1: "10 Hz", 0: "1 Hz",
                           -1: "0.1 Hz"}[dec]
                    tw = text_width_mm(txt, small)
                    px, py = z0[1][j] / per_mm, z0[2][j] / per_mm          # the marked point, frame mm
                    d = 1.2                                                # gap between point and text
                    spots = [(px + d, py + d + th), (px - d - tw, py + d + th), (px - tw / 2, py + d + th),
                             (px + d, py + th / 2), (px - d - tw, py + th / 2),
                             (px + d, py - d), (px - d - tw, py - d), (px - tw / 2, py - d),
                             (px + 2 * d, py + 2 * d + th), (px - 2 * d - tw, py + 2 * d + th)]
                    x0, y0 = self._place(g, tw, th, spots)
                    self._label(g, txt, *self._to_data(g, x0, y0), size=small, rgb="90,90,90")
        self.panels.append(Panel("normal", [g], cell))

    @_preset
    def bode(self, file: Path, xtitle="Frequency (Hz)", ltitle=r"|\i(Z)| (\g(W))", rtitle=r"-Phase (\+(o))"):
        """Bode plot: |Z| (left, log) and -phase (right) against log frequency."""
        cell = self._cell()
        g = self._new_graph_name()
        header, data = read_csv(Path(file))
        f = write_csv(self.work_dir / f"{self.name}_{Path(file).stem}_bode.csv", ["f", "Zmod", "negphase"],
                      [data[0], data[3], [-x for x in data[4]]])
        b = self._import(f)
        self.calls += [lt(f"win -t p DoubleY {g}; plotxy iy:=[{b}]1!(1,2) plot:=200 ogl:=[{g}]1!; "
                          f"plotxy iy:=[{b}]1!(1,3) plot:=200 ogl:=[{g}]2!;", 40)]
        self._no_legend(g)
        self._line_style(g, 0, CAT[0], layer=0)
        self._line_style(g, 0, CAT[1], layer=1)
        ax = Axis(10 ** math.floor(math.log10(min(data[0]))), 10 ** math.ceil(math.log10(max(data[0]))), log=True)
        ayl = Axis(10 ** math.floor(math.log10(min(data[3]))), 10 ** math.ceil(math.log10(max(data[3]))), log=True)
        ph_hi = 15 * math.ceil(max(-x for x in data[4]) / 15 + 0.2)
        self._axes(g, ax, ayl, None, None, xtitle, ltitle, layer=0)
        self._axes(g, ax, Axis(0, ph_hi), None, 15 if ph_hi <= 60 else 30, None, rtitle, layer=1)
        bode_mm = self._layer_rects(Panel("dualy", [g], cell, {"ylab_chars": 4}))[0]
        decades = round(math.log10(ax.hi / ax.lo))
        self._pow10_labels(g, "x", ax, ayl, bode_mm, step=2 if decades > 5 else 1, layer=0, title=xtitle)
        self.panels.append(Panel("dualy", [g], cell, {"ylab_chars": 4, "rtitle": rtitle, "pow10_x": True}))

    @_preset
    def box_points(self, file: Path, ytitle="Value", seed=7):
        """Box (median, quartiles, whiskers to 1.5 IQR) with every device shown as a point (jittered),
        one colour per group; group names under the axis instead of numeric x ticks."""
        cell = self._cell(); axes_mm = self._axes_mm(cell)
        g = self._new_graph_name()
        header, cols = read_csv(Path(file))
        n = len(header)
        colors = CAT[:n]
        nan = float("nan")

        def q(sorted_v, p_):
            k_ = (len(sorted_v) - 1) * p_
            f_, c_ = math.floor(k_), math.ceil(k_)
            return sorted_v[f_] + (sorted_v[c_] - sorted_v[f_]) * (k_ - f_)
        bx, by, px, py = [], [], [], []
        import random
        rnd = random.Random(seed)
        stats = []
        for i, c in enumerate(cols, start=1):
            v = sorted(c)
            q1, med, q3 = q(v, 0.25), q(v, 0.5), q(v, 0.75)
            iqr = q3 - q1
            lo_w = min(x for x in v if x >= q1 - 1.5 * iqr)
            hi_w = max(x for x in v if x <= q3 + 1.5 * iqr)
            h = 0.22
            bx += [i - h, i + h, i + h, i - h, i - h, nan, i - h, i + h, nan,
                   i, i, nan, i, i, nan, i - h / 2, i + h / 2, nan, i - h / 2, i + h / 2, nan]
            by += [q1, q1, q3, q3, q1, nan, med, med, nan, q3, hi_w, nan, q1, lo_w, nan, hi_w, hi_w, nan, lo_w, lo_w, nan]
            stats.append((med, q1, q3))
            xs = [i + rnd.uniform(-0.15, 0.15) for _ in c]
            px.append(xs); py.append(list(c))
        m = max(len(bx), max(len(a) for a in px))
        pad = lambda a: a + [nan] * (m - len(a))
        cols_out = [pad(bx), pad(by)]
        for xs, ys in zip(px, py):
            cols_out += [pad(xs), pad(ys)]
        hdr = ["bx", "by"] + [h for k in range(n) for h in (f"x{k}", f"y{k}")]
        f = write_csv(self.work_dir / f"{self.name}_{Path(file).stem}_box.csv", hdr, cols_out)
        b = self._import(f)
        for k in range(n):                                           # points first, box outlines on top
            self._plot_xy(g, b, 3 + 2 * k, 4 + 2 * k, "scatter", new=(k == 0))
            self._symbol_style(g, b, 4 + 2 * k, colors[k], size=2.4)
        self._plot_xy(g, b, 1, 2, "line")
        self._no_legend(g)
        self._line_style(g, n, "#000000", width=0.75)
        allv = [x for c in cols for x in c]
        ylo, yhi, ystep = nice_range(min(allv), max(allv))
        ax, ay = Axis(0.4, n + 0.6), Axis(ylo, yhi)
        self._axes(g, ax, ay, 1, ystep, "", ytitle)
        per_mm_y = (ay.hi - ay.lo) / axes_mm[3]
        per_mm_x = (ax.hi - ax.lo) / axes_mm[2]
        spacing_mm = 1 / per_mm_x
        wrap = any(text_width_mm(h) > 0.9 * spacing_mm for h in header)
        for i, h in enumerate(header, start=1):
            lines = h.rsplit(" ", 1) if wrap and " " in h else [h]          # "Treated A" -> "Treated" / "A"
            for j, part in enumerate(lines):
                self._label(g, part, i - text_width_mm(part) / 2 * per_mm_x,
                            ay.lo - (1.0 + j * SPEC["key_line_mm"]) * per_mm_y)
        self.panels.append(Panel("normal", [g], cell, {"hide_x_labels": True}))

    @_preset
    def weibull(self, file: Path, xtitle="Time to breakdown (s)", ytitle=r"ln[-ln(1-\i(F))]"):
        """Weibull plot: median ranks F = (i-0.3)/(n+0.4), W = ln(-ln(1-F)) against log time; Origin linear fit
        of W vs ln(t) per condition gives the shape factor beta (slope); 63.2 % line marks the scale parameter."""
        cell = self._cell(); axes_mm = self._axes_mm(cell)
        g = self._new_graph_name()
        header, cols = read_csv(Path(file))
        colors = CAT[:len(header)]
        ws, books, fits = [], [], []
        for k, c in enumerate(cols):
            t = sorted(c)
            n = len(t)
            w = [math.log(-math.log(1 - (i - 0.3) / (n + 0.4))) for i in range(1, n + 1)]
            ws.append((t, w))
            f = write_csv(self.work_dir / f"{self.name}_{Path(file).stem}_w{k}.csv", ["t", "W"], [t, w])
            b = self._import(f)
            books.append(b)
            fits.append(self._import(write_csv(self.work_dir / f"{self.name}_{Path(file).stem}_lnw{k}.csv", ["lnt", "W"],
                                               [[math.log(x) for x in t], w])))
            self._plot_xy(g, b, 1, 2, "scatter", new=(k == 0))
            self._symbol_style(g, b, 2, colors[k], size=2.6)
        self._no_legend(g)
        tmin, tmax = min(min(t) for t, _ in ws), max(max(t) for t, _ in ws)
        ax = Axis(10 ** math.floor(math.log10(tmin)), 10 ** math.ceil(math.log10(tmax)), log=True)
        wmin, wmax = min(min(w) for _, w in ws), max(max(w) for _, w in ws)
        # headroom: raise the top a tick step at a time until the key (one line per condition) fits above the
        # highest fit-line end
        lines = [lsq([math.log(v) for v in t_], w_) for t_, w_ in ws]       # what Origin's fits will give
        top = max([wmax] + [b0 + sl * math.log(max(t_) * 1.1) for (sl, b0), (t_, _) in zip(lines, ws)])
        ylo, yhi, ystep = nice_range(wmin, top)
        names_ = [h.replace("MV cm-1", "MV cm\\+(-1)") for h in header]
        W, H = axes_mm[2], axes_mm[3]

        def register(ay_):
            self._occ.pop(g, None)
            self._occupy(g, ax, ay_, axes_mm, ws, "scatter")
            for (sl, b0), (t_, _) in zip(lines, ws):          # fit lines, drawn over the data +-10 % in t
                ends = [min(t_) / 1.1, max(t_) * 1.1]
                self._occupy(g, ax, ay_, axes_mm, [(ends, [b0 + sl * math.log(v) for v in ends])], "line")
            self._occupy(g, ax, ay_, axes_mm, [([ax.lo, ax.hi], [0, 0])], "guide")

        # direct labels: name and beta of each condition next to its own points, so the axis needs no headroom
        # for a key; if a condition has no free spot within ~2 cm, fall back to a stacked key above the data
        ay = Axis(ylo, yhi)
        register(ay)
        line = SPEC["key_line_mm"]
        lh = line + TEXT_H_MM
        widths = [max(text_width_mm(nm), text_width_mm(r"\g(b) = 0.0")) for nm in names_]
        centres = [(ax.frac(sorted(t_)[len(t_) // 2]) * W, ay.frac(sorted(w_)[len(w_) // 2]) * H) for t_, w_ in ws]
        offsets = [(dx * 1.5, dy * 1.5) for dx in range(-32, 33) for dy in range(-24, 25)]   # whole frame
        o = self._occ[g]
        pts_mm = [[(ax.frac(a) * W, ay.frac(b) * H) for a, b in zip(t_, w_)] for t_, w_ in ws]
        o_data = dict(o, pts=[q for q in o["pts"] if q[2] != 0.3])  # without the 63.2 % guide line
        free = []                    # per condition: free spots (score, left, top), nearer its own points
        for k, ((cx, cy), lw) in enumerate(zip(centres, widths)):
            cand = []
            for dx, dy in offsets:
                x, y = cx + dx - lw / 2, cy + dy + lh / 2
                box = (x, y - lh, x + lw, y)
                c_data = self._box_cost(o_data, box)
                if c_data > 0.5:                                     # never on points or fit lines
                    continue
                c_guide = self._box_cost(o, box) - c_data             # crossing the guide: allowed, avoided
                mx, my = x + lw / 2, y - lh / 2                      # label centre
                near = [min(math.hypot(mx - px, my - py) for px, py in pts) for pts in pts_mm]
                d_own = near[k]
                if any(d < d_own for j, d in enumerate(near) if j != k):
                    continue                                         # would read as another condition's label
                cand.append((d_own + 0.5 * c_guide, x, y))
            free.append(sorted(cand))
        labels: list | None = [None] * len(ws)
        for k in sorted(range(len(ws)), key=lambda j: len(free[j])):  # most constrained condition first
            lw = widths[k]
            o_data["boxes"] = o["boxes"]
            pick = next(((x, y) for _, x, y in free[k]
                         if self._box_cost(o_data, (x, y - lh, x + lw, y)) <= 0.5), None)
            if pick is None:
                labels = None
                break
            x, y = pick
            o["boxes"].append((x - 0.3, y - lh - 0.2, x + lw + 0.3, y + 0.2))     # keep labels apart
            labels[k] = (self._to_data(g, x, y), self._to_data(g, x, y - line))
        key_xy = None

        def end_labels(ay_):
            """Each condition's label above the top end of its fit line, the labels packed side by side (no
            overlap, each as close to its own line as it can be); None when they do not fit in the frame."""
            register(ay_)
            o_ = self._occ[g]
            od = dict(o_, pts=[q for q in o_["pts"] if q[2] != 0.3])
            order = sorted(range(len(ws)), key=lambda j: max(ws[j][0]))
            ends = []
            for k in order:
                sl, b0 = lines[k]
                t_hi = max(ws[k][0]) * 1.1
                ends.append((ax.frac(t_hi) * W, ay_.frac(b0 + sl * math.log(t_hi)) * H))
            gap, lo_lim, hi_lim = 1.0, 0.04 * W, W - 0.03 * W
            lefts, prev = [], lo_lim - gap
            for k, (xm, _) in zip(order, ends):                   # sweep right: no overlaps
                lefts.append(max(xm - widths[k] / 2, prev + gap))
                prev = lefts[-1] + widths[k]
            right = hi_lim
            for n_ in range(len(order) - 1, -1, -1):              # sweep left: stay inside the frame
                lefts[n_] = min(lefts[n_], right - widths[order[n_]])
                right = lefts[n_] - gap
            if lefts and lefts[0] < lo_lim:
                return None
            out = [None] * len(ws)
            for k, x, (_, ym) in zip(order, lefts, ends):
                lw = widths[k]
                y = ym + 1.0 + lh
                while self._box_cost(od, (x, y - lh, x + lw, y)) > 0.5 and y <= 0.97 * H:
                    y += 0.5
                if y > 0.97 * H:
                    return None
                o_["boxes"].append((x - 0.3, y - lh - 0.2, x + lw + 0.3, y + 0.2))
                out[k] = (self._to_data(g, x, y), self._to_data(g, x, y - line))
            return out

        if labels is None:                  # next best: labels on top of the fit lines, a little headroom
            for _ in range(8):
                ay = Axis(ylo, yhi)
                labels = end_labels(ay)
                if labels is not None:
                    break
                yhi += ystep / 2                 # half a tick step at a time: the axis may end between ticks
            else:
                yhi = nice_range(wmin, top)[1]
        if labels is None:                  # last resort: stacked key in headroom above the data
            key_mm = (len(header) - 1) * line + TEXT_H_MM + 0.04 * H + 1.5
            while (yhi - top) / (yhi - ylo) * H < key_mm:
                yhi += ystep
            ay = Axis(ylo, yhi)
            register(ay)
            key_texts = [f"{h}, \\g(b) = 0.0" for h in header]           # width estimate; beta filled later
            key_xy = self._key_positions(g, ax, ay, axes_mm, key_texts, "auto")
        self._axes(g, ax, ay, None, ystep, xtitle, ytitle)
        pow10_x = self._auto_pow10(g, "x", ax, ay, axes_mm, xtitle)
        self.calls.append(lt(f"win -a {g}; layer -s 1; draw -n w63 -l {{{ax.lo},0,{ax.hi},0}}; "
                             f"w63.color=color({SPEC['zero_line_rgb']}); w63.linetype=2; w63.linewidth=0.5;", 30))
        small = SPEC["font_pt"] - 1
        tw, th, y63 = text_width_mm("63.2%", small), small * 0.3528 * 1.15, ay.frac(0) * axes_mm[3]
        x0, y0 = self._place(g, tw, th, [(0.03 * W, y63 + 0.6 + th), (W - 0.03 * W - tw, y63 + 0.6 + th),
                                         (0.03 * W, y63 - 0.6), (W - 0.03 * W - tw, y63 - 0.6),
                                         (0.3 * W, y63 + 0.6 + th), (0.5 * W, y63 + 0.6 + th)])
        self._label(g, "63.2%", *self._to_data(g, x0, y0), size=small, rgb="110,110,110")
        betas: dict[int, float] = {}
        for k, fb in enumerate(fits):
            t, _ = ws[k]

            def on(slope, intercept, _err, k=k, t=t):
                betas[k] = slope
                lo_t, hi_t = min(t) / 1.1, max(t) * 1.1                 # fit line over the data only
                grid = f"10^(log({lo_t})+(data(1,60)-1)/59*(log({hi_t})-log({lo_t})))"
                calls = self._curve(g, f"WF{self._book}{k}", grid, f"{intercept:.8g}+({slope:.8g})*ln(col(1))", n=60,
                                    title=f"{display_name(Path(file).stem)} {header[k]} Weibull拟合",
                                    color=tint(colors[k]))                   # lighter than its points
                if len(betas) == len(fits):                            # all fits done: labels with beta
                    if key_xy is None:                                 # direct labels: name / beta
                        for j, ((x1, y1), (x2, y2)) in enumerate(labels):
                            rgb = hex_rgb(colors[j])
                            calls += [self._label_call(g, names_[j], x1, y1, rgb=rgb),
                                      self._label_call(g, f"\\g(b) = {betas[j]:.1f}", x2, y2, rgb=rgb)]
                    else:
                        items = [(f"{nm}, \\g(b) = {betas[j]:.1f}", colors[j]) for j, nm in enumerate(names_)]
                        calls += [self._label_call(g, it, x, y, rgb=hex_rgb(c))
                                  for (x, y), (it, c) in zip(key_xy, items)]
                    if self._sparse(ax, ay, axes_mm, ws):
                        calls.append(self._fits_behind(g, len(fits), len(fits)))
                return calls
            self._linfit(fb, on)
        self.panels.append(Panel("normal", [g], cell, {"pow10_x": pow10_x}))

    @_preset
    def stability(self, file: Path, ytitle="Normalized performance", xtitle="Time (h)", threshold=0.8, gap_mm=1.6):
        """Long-term stability. If the time data contain a gap (no measurements), the axis is broken there:
        two layers with widths proportional to their spans, break marks on both axes; T80 line and values."""
        cell = self._cell(); axes_mm = self._axes_mm(cell)
        header, data = read_csv(Path(file))
        t = data[0]
        dts = [t[i + 1] - t[i] for i in range(len(t) - 1)]
        jg = max(range(len(dts)), key=lambda i: dts[i])
        broken = dts[jg] > 0.2 * (t[-1] - t[0])
        colors = CAT[:len(header) - 1]
        b = self._import(Path(file))
        segs = [(t[0], t[jg]), (t[jg + 1], t[-1])] if broken else [(t[0], t[-1])]
        self._seg_axes: dict[str, Axis] = {}
        names = [self._new_graph_name() + s_ for s_ in ("L", "R")][:len(segs)]
        allv = [x for c in data[1:] for x in c]
        ylo, yhi, ystep = nice_range(min(min(allv), threshold), max(allv))
        ay = Axis(ylo, max(yhi, 1.0) + 0.02)
        spans = [b_ - a_ for a_, b_ in segs]
        w_total = axes_mm[2] - (gap_mm if broken else 0)
        widths = [w_total * sp / sum(spans) for sp in spans]
        for si, (g, (a_, b_)) in enumerate(zip(names, segs)):
            for k in range(2, len(header) + 1):
                self._plot_xy(g, b, 1, k, "line", new=(k == 2))
            self._no_legend(g)
            for k, c in enumerate(colors):
                self._line_style(g, k, c)
            pad = 0.02 * (b_ - a_)
            ax = Axis(a_ - (pad if si == 0 else 0), b_ + (pad if si == len(segs) - 1 else 0))
            self._seg_axes[g] = ax
            step = nice_step(ax.hi - ax.lo, max(2, round(4 * widths[si] / axes_mm[2])))
            self._axes(g, ax, ay, step, ystep, xtitle if si == len(segs) - 1 else "", ytitle if si == 0 else "")
            self.calls.append(lt(f"win -a {g}; layer -s 1; draw -n th -l {{{ax.lo},{threshold},{ax.hi},{threshold}}}; "
                                 f"th.color=color({SPEC['zero_line_rgb']}); th.linetype=2; th.linewidth=0.5;", 30))
            if broken:                                                   # break marks at the inner edges
                per_x = (ax.hi - ax.lo) / widths[si]
                per_y = (ay.hi - ay.lo) / axes_mm[3]
                xe = ax.hi if si == 0 else ax.lo
                for yb, nm in ((ay.lo, "bk0"), (ay.hi, "bk1")):
                    self.calls.append(lt(
                        f"win -a {g}; layer -s 1; draw -n {nm} -l {{{xe - 0.5 * per_x},{yb - 1.0 * per_y},"
                        f"{xe + 0.5 * per_x},{yb + 1.0 * per_y}}}; {nm}.color=color(0,0,0); {nm}.linewidth=0.5;", 30))

        def t80(col):
            for i in range(1, len(t)):
                if col[i] < threshold <= col[i - 1] and t[i] - t[i - 1] <= 3 * min(dts):
                    return t[i - 1] + (t[i] - t[i - 1]) * (col[i - 1] - threshold) / (col[i - 1] - col[i])
            return None
        items = []
        for h, c, col in zip(header[1:], colors, data[1:]):
            v = t80(col)
            items.append((f"{h}, \\i(T)\\-(80) " + (f"= {v:,.0f} h" if v else f"> {t[-1]:,.0f} h"), c))
        # register each segment, then merge them into one strip (x in mm across the whole frame) so the key
        # can sit anywhere, also across the break; each line is then attached to the segment it starts in
        offsets, strip = [], {"ax": None, "ay": ay, "w": axes_mm[2], "h": axes_mm[3], "pts": [], "boxes": []}
        for si, (g, (a_, b_)) in enumerate(zip(names, segs)):
            x_off = sum(widths[:si]) + (gap_mm if si else 0)
            offsets.append(x_off)
            ax_s = self._seg_axes[g]
            sel = [i for i, tv in enumerate(t) if a_ <= tv <= b_]
            o = self._occupy(g, ax_s, ay, (0, 0, widths[si], axes_mm[3]),
                             [([t[i] for i in sel], [col[i] for i in sel]) for col in data[1:]], "line")
            self._occupy(g, ax_s, ay, (0, 0, widths[si], axes_mm[3]), [([ax_s.lo, ax_s.hi], [threshold] * 2)], "guide")
            strip["pts"] += [(px + x_off, py, w_, r_) for px, py, w_, r_ in o["pts"]]
        key = names[0] + "_key"
        self._occ[key] = strip
        line = SPEC["key_line_mm"]
        kw = max(text_width_mm(tx) for tx, _ in items)
        kh = (len(items) - 1) * line + TEXT_H_MM
        kx, ky = self._place(key, kw, kh, self._spots(strip, kw, kh, "upper right"))
        si = max(j for j in range(len(names)) if offsets[j] <= kx or j == 0)
        ax_s = self._seg_axes[names[si]]
        for k, (tx, c) in enumerate(items):
            self._label(names[si], tx, ax_s.at((kx - offsets[si]) / widths[si]), ay.at((ky - k * line) / axes_mm[3]),
                        rgb=hex_rgb(c))
        self.panels.append(Panel("broken" if broken else "normal", names, cell,
                                 {"widths": widths, "gap_mm": gap_mm, "xtitle": xtitle}))

    # ------------------------------------------------------------ assembly
    def _layer_rects(self, p: Panel) -> list[tuple[float, float, float, float]]:
        if p.kind == "polar":                              # square, fitted into its cell
            note = p.extra.get("note", False)
            side = self._polar_side(p.cell, note)
            cx, cy, cw, ch = p.cell
            top = cy + 1.0 if note else cy + (ch - side) / 2 + 0.5     # leave the bottom for the note
            return [(cx + (cw - side) / 2, top, side, side)]
        if self._grid and p.cell in self._grid["frames"]:
            ax = self._grid["frames"][p.cell]
            if p.kind == "map":            # the colour bar's right edge is the frame's right edge
                x, y, w, h = ax
                cb, gap = SPEC["colorbar_mm"], SPEC["colorbar_gap_mm"]
                return [(x, y, w - gap - cb, h), (x + w - cb, y, cb, h)]
        elif p.kind == "dualy":
            ax = self._axes_mm(p.cell, right_wide=True, ylab_chars=p.extra.get("ylab_chars", 2))
        elif p.kind == "map":
            x, y, w, h = self._axes_mm(p.cell)
            room = p.extra.get("colorbar_room", SPEC["colorbar_room_mm"])     # bar + its labels and title
            x, w = x + SPEC["map_extra_left_mm"], w - SPEC["map_extra_left_mm"] - room
            return [(x, y, w, h), (x + w + SPEC["colorbar_gap_mm"], y, SPEC["colorbar_mm"], h)]
        else:
            ax = self._axes_mm(p.cell, ylab_chars=p.extra.get("ylab_chars", 2))
        x, y, w, h = ax
        if p.kind == "split":
            lw = w * p.extra["left_frac"]
            return [(x, y, lw, h), (x + lw, y, w - lw, h)]
        if p.kind == "broken":
            w0, w1 = p.extra["widths"]
            return [(x, y, w0, h), (x + w0 + p.extra["gap_mm"], y, w1, h)]
        if p.kind in ("residual", "split_residual"):
            rh = h * p.extra["frac"]
            rows = [(x, y, w, h - rh - 2.5), (x, y + h - rh, w, rh)]
            if p.kind == "split_residual":
                lw = w * 0.32
                return [rect for _, top, _, height in rows for rect in
                        ((x, top, lw, height), (x + lw, top, w - lw, height))]
            return rows
        if p.kind == "dualy":
            return [ax, ax]
        return [ax]

    def finish(self, out_base: Path, png_dpi=600):
        """Lay out, merge and style the figure, export PNG + PDF and save the project.

        One panel: the project holds just that styled figure. Several panels: it holds the styled composed
        figure (exported) and, for each panel, the same panel as a styled stand-alone graph (named after the
        figure plus the panel letter, e.g. FigTAa), sized like its cell. Both are merged from the same plotted
        graphs, so every worksheet is imported once; the unstyled source graphs are deleted."""
        self._build(None)                       # pass 1: what each panel needs around its frame
        self._build(self._frame_grid())         # pass 2: frames on the shared grid
        c = self.calls
        # plotting after a legend was removed makes Origin add a new one: sweep them all now
        for p in self.panels:
            for g in p.graphs:
                for li in range(2 if p.kind == "dualy" else 1):     # only dual-y graphs have 2 layers
                    sweep = tool("remove_graph_label", label_name="Legend", graph_name=g, layer_index=li,
                                 stop=False, maxlen=30)
                    sweep["ok_if_not_found"] = True
                    c.append(sweep)
        # @LCP = 1: square line ends for data plots (Origin 2019+ system variable). Origin's default (0, round)
        # turns thick dashes into pills; flat ends (2) leave seams between the short segments of a curve.
        # It is an Origin-wide setting and stays on for the session.
        c.append(lt("@LCP = 1;", 20))
        multi = len(self.panels) > 1
        everything = [(pi, p, self._layer_rects(p), p.cell) for pi, p in enumerate(self.panels)]
        # the composed page first, keeping the sources while the per-panel pages still need them
        title = (f"{self.name} 组图（{len(self.panels)} 个面板）" if multi
                 else self.panels[0].extra.get("title", self.name))
        graphs = [g for p in self.panels for g in p.graphs]
        self._page_names.update(g.casefold() for g in graphs)
        output_page = self._output_page_name(self.name)
        self._merge(graphs, output_page, self.w, self.h, keep=multi, title=title)
        self._style_page(output_page, self.w, self.h, everything, letters=multi)
        for pi, p, rects, (cx, cy, cw, ch) in everything if multi else []:
            # the panel's own cell cut out of the composed layout: same frame size, so labels, 10^n ticks
            # and the 1:1 Nyquist scale stay exact; room on the right for the last x tick label
            pw = cw
            shifted = [(x - cx, y - cy, w, h) for x, y, w, h in rects]
            name = self._output_page_name(f"{self.name}{chr(97 + pi)}")
            self._merge(p.graphs, name, pw, ch, keep=False,
                        title=f"{self.name} ({chr(97 + pi)}) {p.extra.get('title', '')}".strip())
            self._style_page(name, pw, ch, [(pi, p, shifted, (0.0, 0.0, cw, ch))], letters=False)
        out_base = Path(out_base)
        out_base.parent.mkdir(parents=True, exist_ok=True)
        F = output_page
        c += [tool("export_graph", output_path=str(out_base) + ".png", graph_name=F,
                   width=round(self.w / 25.4 * png_dpi), maxlen=60),
              tool("export_graph", output_path=str(out_base) + ".pdf", graph_name=F, maxlen=60),
              tool("save_project", file_path=str(out_base) + ".opju", maxlen=60)]
        return self

    def _output_page_name(self, requested):
        # Origin resolves both short and long workbook names in the same window namespace.
        name = requested
        suffix = 1
        while name.casefold() in self._page_names:
            name = f"NSFig{suffix}"
            suffix += 1
        self._page_names.add(name.casefold())
        return name

    def _merge(self, graphs, name, pw, ph, keep, title=""):
        """Merge the listed graphs (layers in list order) onto a new page `name` of pw x ph mm, long name `title`."""
        lst = "%(LF)".join(graphs)
        self.calls.append(lt(f'merge_graph option:=specified graphs:="{lst}" keep:={int(keep)} arrange:=0 '
                             f"row:=1 col:={len(graphs)} width:={pw:.3f} height:={ph:.3f} unit:=mm "
                             f"scalemode:=fixed fixfactor:=1 labeltext:=none; win -r %H {name}; "
                             f'page.longname$="{title or name}";', 40))

    def _style_page(self, F, pw, ph, panels, letters):
        """Place and style every layer of page F (pw x ph mm): panels is a list of (index, panel, layer
        rects in page mm, cell in page mm); panel letters only when `letters`."""
        c, k = self.calls, 0
        style = (f"layer.x.label.pt={SPEC['font_pt']}; layer.y.label.pt={SPEC['font_pt']}; "
                 "layer.x.label.bold=0; layer.y.label.bold=0; "
                 f"xb.fsize={SPEC['font_pt']}; yl.fsize={SPEC['font_pt']}; "
                 f"xb.font=font({SPEC['font']}); yl.font=font({SPEC['font']}); "
                 f"layer.x.ticklength={SPEC['tick_pt']}; layer.y.ticklength={SPEC['tick_pt']}; "
                 f"layer.x.thickness={SPEC['axis_pt']}; layer.y.thickness={SPEC['axis_pt']}; "
                 f"layer.x2.thickness={SPEC['axis_pt']}; layer.y2.thickness={SPEC['axis_pt']}; ")
        frame = "layer.x.showAxes=3; layer.y.showAxes=3; layer.x2.ticks=0; layer.y2.ticks=0; " \
                "layer.x.showLabels=1; layer.y.showLabels=1; layer.x.ticks=1; layer.y.ticks=1; "
        for pi, p, rects, cell in panels:
            for li, (x, y, w, h) in enumerate(rects):
                k += 1
                pos = (f"win -a {F}; page.active={k}; layer.unit=1; layer.left={100 * x / pw:.3f}; "
                       f"layer.top={100 * y / ph:.3f}; layer.width={100 * w / pw:.3f}; "
                       f"layer.height={100 * h / ph:.3f}; ")
                extra = ""
                if p.kind == "polar":           # custom-drawn polar: hide the cartesian axes entirely
                    c.append(lt(pos + "layer.x.showAxes=0; layer.y.showAxes=0; layer.x.ticks=0; layer.y.ticks=0; "
                                "layer.x2.ticks=0; layer.y2.ticks=0; layer.x.showLabels=0; layer.y.showLabels=0; "
                                "xb.show=0; yl.show=0;", 30))
                    continue
                if p.kind == "split":
                    extra = ("layer.y.showAxes=1; " if li == 0 else
                             "layer.y.showAxes=2; layer.y.showLabels=0; yl.show=0; ")
                    if li == 0:
                        extra += "xb.show=0; "
                    elif not p.extra.get("right_x_labels", True):     # short log segment: labels and title
                        extra += "layer.x.showLabels=0; xb.show=0; "     # drawn by the preset
                elif p.kind == "broken":       # open inner edges; one y axis on the left
                    extra = ("layer.y.showAxes=1; xb.show=0; " if li == 0 else
                             "layer.y.showAxes=2; layer.y.showLabels=0; layer.y.ticks=0; yl.show=0; ")
                elif p.kind == "split_residual":
                    extra = ("layer.y.showAxes=1; xb.show=0; " if li % 2 == 0 else
                             "layer.y.showAxes=2; layer.y.showLabels=0; layer.y.ticks=0; yl.show=0; ")
                    if li < 2:
                        extra += "layer.x.showLabels=0; xb.show=0; "
                elif p.kind == "residual":
                    extra = "layer.x.showLabels=0; xb.show=0; " if li == 0 else ""
                elif p.kind == "dualy":
                    extra = (f"layer.y.showAxes=1; yl.color=color({hex_rgb(CAT[0])}); "
                             f"layer.y.label.color=color({hex_rgb(CAT[0])}); layer.x.color=color(0,0,0); "
                             f"layer.y.color=color(0,0,0); layer.x2.color=color(0,0,0); layer.x.label.color=color(0,0,0); " if li == 0 else
                             "layer.x.showAxes=0; layer.x.showLabels=0; layer.x.ticks=0; layer.x2.ticks=0; xb.show=0; "
                             "layer.y.showAxes=2; layer.y.showLabels=2; layer.y.ticks=1; "
                             f"layer.y2.ticks=1; layer.y2.ticklength={SPEC['tick_pt']}; layer.y.color=color(0,0,0); "
                             f"layer.y2.color=color(0,0,0); yr.text$=\"{p.extra.get('rtitle', '')}\"; "
                             f"yr.fsize={SPEC['font_pt']}; yr.font=font({SPEC['font']}); "
                             f"layer.y2.label.pt={SPEC['font_pt']}; yr.color=color({hex_rgb(CAT[1])}); "
                             f"layer.y.label.color=color({hex_rgb(CAT[1])}); layer.y2.label.color=color({hex_rgb(CAT[1])}); ")
                elif p.kind == "map" and li == 1:     # colour bar: scale + title on the right only
                    extra = ("layer.x.ticks=0; layer.x2.ticks=0; layer.x.showLabels=0; xb.show=0; yl.show=0; "
                             "layer.y.ticks=0; layer.y2.ticks=1; layer.y.showLabels=2; "
                             f"layer.y2.ticklength={SPEC['tick_pt']}; yr.show=1; "
                             f"yr.text$=\"{p.extra['ztitle']}\"; yr.fsize={SPEC['font_pt']}; "
                             f"yr.font=font({SPEC['font']}); layer.y2.label.pt={SPEC['font_pt']}; "
                             f"layer.y2.label.divideby={p.extra.get('zscale', 1.0):g}; ")
                # log axes get inward minor ticks to make values readable: 2..9 in every decade, or, on axes
                # wider than 6 decades (major ticks every 2nd decade), one tick on the decade in between
                lg = (p.graphs[0], li) if p.kind == "dualy" else (p.graphs[min(li, len(p.graphs) - 1)], 0)
                for ax_name, decades in zip(("x", "y"), self._logax.get(lg, (0, 0))):
                    if decades and not (p.kind == "map" and li == 1):
                        extra += (f"layer.{ax_name}.ticks=5; "
                                  f"layer.{ax_name}.minorticks={1 if decades > 6.5 else 8}; ")
                if p.extra.get("pow10_x") and li == 0:        # 10^n labels + title drawn by the preset
                    extra += "layer.x.showLabels=0; xb.show=0; "
                if p.extra.get("pow10_y") and li == 0:
                    extra += "layer.y.showLabels=0; yl.show=0; "
                if p.extra.get("hide_x_labels"):
                    extra += "layer.x.showLabels=0; layer.x.ticks=0; xb.show=0; "
                if p.extra.get("hide_y_labels"):
                    extra += "layer.y.showLabels=0; layer.y.ticks=0; "
                if p.kind == "split" and li == 1 and not p.extra.get("right_x_labels", True):
                    extra += "layer.x.ticks=0; "                # ticks drawn by the preset (_log_tick_labels)
                c.append(lt(pos + style + frame + extra, 30))
            # panel letter at the cell's top-left corner (none on a single-panel figure)
            cx, cy = cell[0], cell[1]
            letter = chr(97 + pi)
            if letters:
                c.append(lt(f"win -a {F}; page.active={k}; label -s -n pl{letter} {letter}; "
                            f"pl{letter}.text$=\"\\b({letter})\"; pl{letter}.fsize={SPEC['letter_pt']}; "
                            f"pl{letter}.font=font({SPEC['font']}); pl{letter}.background=0; "
                            f"pl{letter}.left=page.width*{(cx + 0.3) / pw:.4f}; "
                            f"pl{letter}.top=page.height*{(cy + 0.2) / ph:.4f};", 30))
            if p.kind in ("split", "broken", "split_residual"):
                lx, ly, lw, lh = rects[0]
                rx, _, rw, _ = rects[1]
                # one centred x title across both layers (unless the preset drew it with its own tick labels)
                if p.extra.get("right_x_labels", True):
                    c.append(lt(f"win -a {F}; page.active={k}; xb.text$=\"{p.extra['xtitle']}\"; xb.show=1; "
                                f"xb.left=page.width*{(lx + (lw + rw) / 2) / pw:.4f}-xb.width/2;", 30))
            for j, (text, color) in enumerate(p.extra.get("page_text", [])):
                x, y, w, h = rects[0]
                tx = x + w + 1.0 - text_width_mm(text)
                c.append(lt(f"win -a {F}; page.active={k}; label -s -n pt{pi}{j} {text}; "
                            f"pt{pi}{j}.fsize={SPEC['font_pt']}; pt{pi}{j}.font=font({SPEC['font']}); "
                            f"pt{pi}{j}.color=color({hex_rgb(color)}); pt{pi}{j}.background=0; "
                            f"pt{pi}{j}.left=page.width*{tx / pw:.4f}; "
                            f"pt{pi}{j}.top=page.height*{(cell[1] + 0.5 + j * SPEC['key_line_mm']) / ph:.4f};",
                            30))


def single(preset: str, *args, out: Path | str, name: str | None = None, width_mm: float = 60,
           height_mm: float = 50, work_dir: Path | str | None = None, **kwargs) -> Figure:
    """One preset as a stand-alone figure with the same styling as a panel of a composed figure (fonts, frame,
    ticks, colours, label placement), but no panel letter. Default size is one 60 x 50 mm panel.

        run(single("power_law", "PD_001.csv", out="out/PD_001").calls)
    """
    stem = re.sub(r"[^A-Za-z0-9_]", "", name or Path(out).stem)
    fig = Figure(("F" + stem if not stem[:1].isalpha() else stem)[:20] or "Fig",
                 width_mm, height_mm, work_dir=work_dir)
    getattr(fig, preset)(*[Path(a) if isinstance(a, str) and a.lower().endswith(".csv") else a for a in args],
                         **kwargs)
    return fig.finish(Path(out).resolve())


# --------------------------------------------------------------------------- runner
@asynccontextmanager
async def _mcp_session(command=None, args=(), *, errlog=sys.stderr):
    ClientSession, StdioServerParameters, stdio_client = ensure_mcp()
    server = command or find_mcp_server()
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    parameters = StdioServerParameters(command=server, args=list(args), env=env)
    async with stdio_client(parameters, errlog=errlog) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            yield s


async def _release_origin(session, verbose=False) -> bool:
    try:
        result = await session.call_tool("release_origin", {})
        detail = "".join(getattr(item, "text", "") for item in result.content)
        ok = not result.isError and json.loads(detail).get("ok") is True
    except Exception as exc:
        ok = False
        detail = str(exc)
    if verbose or not ok:
        status = "ok" if ok else "FAIL"
        print(f"[{status}] release_origin: {' '.join(detail.split())[:300]}", flush=True)
    return ok


async def _run(calls: list[dict], verbose: bool) -> int:
    async with _mcp_session() as session:
        try:
            failures = await _run_calls(session, calls, verbose)
        finally:
            release_ok = await _release_origin(session, verbose)
    return failures + int(not release_ok)


async def _run_calls(session, calls: list[dict], verbose: bool) -> int:
    failures = 0
    i = 0
    while i < len(calls):
        c = calls[i]
        i += 1
        res = await session.call_tool(c["tool"], c.get("args", {}))
        txt = "".join(getattr(x, "text", "") for x in res.content)
        ok = not res.isError
        try:
            d = json.loads(txt)
            ok = ok and d.get("success", True) is not False and d.get("ok", True) is not False
            if not ok and c.get("ok_if_not_found") and (d.get("error") or {}).get("type") == "not_found":
                ok = True                          # e.g. no legend to remove: nothing to do
            if ok and "post" in c:
                calls[i:i] = c["post"](d.get("data") or {})
        except json.JSONDecodeError:
            pass
        if verbose or not ok:
            what = c.get("args", {}).get("command") or json.dumps(c.get("args", {}), ensure_ascii=False)
            print(f"[{'ok' if ok else 'FAIL'}] {c['tool']}: {what[:300]}", flush=True)
            if not ok:
                print("    -> " + " ".join(txt.split())[:300], flush=True)
        if not ok:
            failures += 1
            if c.get("stop_on_error", True):
                return failures
    return failures


def run(calls: list[dict], verbose: bool = False) -> int:
    """Execute MCP calls and release control of Origin when the batch ends (release_origin): the Origin
    window stays open for the user, and the next batch reconnects."""
    return asyncio.run(_run(calls, verbose))


async def _check() -> int:
    """Setup self-test for a new computer: MCP server found, Origin reachable, kit features present."""
    ClientSession, StdioServerParameters, stdio_client = ensure_mcp()

    server = find_mcp_server()
    print(f"python      : {sys.executable}")
    print(f"MCP server  : {server}")
    print(f"palette     : {DIVERGING_PAL} ({'ok' if DIVERGING_PAL.exists() else 'MISSING'})")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    with open(os.devnull, "w") as quiet:          # server log lines would bury the report
        async with stdio_client(StdioServerParameters(command=server, args=[], env=env), errlog=quiet) as (r, w):
            return await _check_session(ClientSession, r, w)


async def _check_session(ClientSession, r, w) -> int:
    async with ClientSession(r, w) as s:
        await s.initialize()
        names = {t.name for t in (await s.list_tools()).tools}
        needed = {"execute_labtalk", "linear_fit", "nonlinear_fit", "remove_graph_label", "export_graph"}
        tools_ok = needed <= names
        print(f"MCP tools   : {len(names)} ({'ok' if tools_ok else 'missing ' + ', '.join(sorted(needed - names))})")
        res = await s.call_tool("get_origin_info", {})
        txt = "".join(getattr(x, "text", "") for x in res.content)
        try:
            d = json.loads(txt)
            info = d.get("data") or {}
            origin_ok = not res.isError and d.get("ok", False) and info.get("connected", False)
        except json.JSONDecodeError:
            info, origin_ok = {}, False
        print(f"Origin      : {'connected' if origin_ok else 'NOT connected'}"
              + "".join(f"; {k} = {info[k]}" for k in ("version", "origin_version", "exe_path") if k in info))
        if not origin_ok:
            print("              " + " ".join(txt.split())[:300])
        rel = await s.call_tool("release_origin", {})
        print(f"release     : {'ok' if not rel.isError else 'FAILED'} (Origin stays open)")
        return int(not (tools_ok and origin_ok))


if __name__ == "__main__":
    if "--check" in sys.argv:
        sys.exit(asyncio.run(_check()))
    print(__doc__)
    sys.exit(0)
