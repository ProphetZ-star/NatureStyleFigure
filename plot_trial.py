"""Regression trial of the NatureStyle presets: 3 random files from every SimData category (fixed seed, so the
same 54 figures every time), each drawn as a stand-alone styled figure through plot_batch.py. Run it after
changing a preset or the shared styling, look at the figures, and compare PNGs with an earlier run.

Output: _trial/ (or _trial/run-*/ when _trial already exists), one <category>_<file>.png/.pdf/.opju per
figure plus batch_log.csv; _trial/ is not tracked by git and can be deleted at any time.

    python plot_trial.py                  # everything, one Origin instance
    python plot_trial.py --workers 3      # everything, three independent Origin instances
    python plot_trial.py ta fet           # only some categories
"""
import csv
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from demo_figures import SIM  # noqa: E402  (same SimData lookup as the demo figures)
from plot_batch import Job, batch  # noqa: E402

rng = random.Random(20261127)               # fixed seed: the same picks on every run


def pick(folder: str, prefix: str = "", k: int = 3) -> list[Path]:
    files = sorted(p for p in (SIM / folder).glob(f"{prefix}*.csv")
                   if p.name not in ("manifest.csv", "reference_card.csv"))
    return sorted(rng.sample(files, k))


def manifest(folder: str, file: str) -> dict:
    with open(SIM / folder / "manifest.csv", encoding="utf-8") as f:
        return next(r for r in csv.DictReader(f) if r["file"] == file)


jobs = []   # (category, output stem, preset, files, options)
for prefix, xt, yt in (("UVVis", "Wavelength (nm)", "Absorbance"),
                       ("PL", "Wavelength (nm)", "PL intensity (counts)"),
                       ("Raman", r"Raman shift (cm\+(-1))", "Intensity (counts)")):
    for f in pick("spectra", prefix):
        jobs.append((prefix, f.stem, "spectra_lines", f, {"xtitle": xt, "ytitle": yt}))
for f in pick("ta"):
    jobs.append(("ta", f.stem, "ta_map", f, {}))
for f in pick("voltage"):
    jobs.append(("voltage", f.stem, "dual_y_waveform", f, {}))
for f in pick("kinetics"):
    jobs.append(("kinetics", f.stem, "kinetics_fit", f, {"t_min": 2.0}))
for f in pick("das"):
    jobs.append(("das", f.stem, "component_spectra", f, {}))
for f in pick("tcspc"):
    jobs.append(("tcspc", f.stem, "decay_residuals", f, {}))
for f in pick("fluence"):
    jobs.append(("fluence", f.stem, "power_law", f, {}))
for f in pick("polar"):
    exc = manifest("polar", f.name)["excitation_nm"]
    jobs.append(("polar", f.stem, "polar", f, {"labels": ("Par.", "Perp."), "note": f"{exc} nm"}))
for f in pick("xrd", "XRD"):
    temp = manifest("xrd", f.name)["anneal_C"]
    jobs.append(("xrd", f.stem, "stacked_offset", f, {"labels": [f"{temp} \\+(o)C"],
                 "reference": SIM / "xrd" / "reference_card.csv", "xlim": (10, 60)}))
devices = sorted(rng.sample(sorted({p.name[:7] for p in (SIM / "fet").glob("FET_*.csv")}), 3))
for dev in devices:
    jobs.append(("fet", f"{dev}_transfer", "transfer_curves", SIM / "fet" / f"{dev}_transfer.csv", {}))
    jobs.append(("fet", f"{dev}_output", "output_curves", SIM / "fet" / f"{dev}_output.csv", {}))
for f in pick("eis"):
    jobs.append(("eis", f"{f.stem}_nyquist", "nyquist", f, {}))
    jobs.append(("eis", f"{f.stem}_bode", "bode", f, {}))
for f in pick("stats"):
    jobs.append(("stats", f.stem, "box_points", f, {"ytitle": r"\g(m) (cm\+(2) V\+(-1) s\+(-1))"}))
for f in pick("weibull"):
    jobs.append(("weibull", f.stem, "weibull", f, {}))
for f in pick("stability"):
    jobs.append(("stability", f.stem, "stability", f, {}))

fit_fixture = HERE / "tests" / "supplied_fit.csv"
jobs.append(("fit_columns", "signed_fit", "kinetics_fit", fit_fixture, {"fit_from": "columns"}))

if __name__ == "__main__":
    args = sys.argv[1:]
    workers = int(args.pop(args.index("--workers") + 1)) if "--workers" in args else None
    args = [a for a in args if a != "--workers"]
    # flat names (plot_batch does not take sub-folders); every run gets its own folder under runs/
    batch([Job(preset, files, opts, f"{cat}_{stem}") for cat, stem, preset, files, opts in jobs
           if not args or cat in args], HERE / "_trial", workers=workers)
