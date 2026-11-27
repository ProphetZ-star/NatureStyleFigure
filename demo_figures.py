"""Build one demo figure per preset group from the simulated SimData sets.

    <MCP venv python> demo_figures.py            # all five figures
    <MCP venv python> demo_figures.py ta         # just one (ta | emission | device | fet | reliability)
"""
import os
import sys
from pathlib import Path

from nature_style import Figure, ensure_mcp, run

# simulated data: $NATURESTYLE_SIMDATA, else a SimData folder next to (or inside) this folder
_here = Path(__file__).resolve().parent
SIM = Path(os.environ.get("NATURESTYLE_SIMDATA") or next(
    (p for p in (_here.parent / "SimData", _here / "SimData") if p.is_dir()), _here.parent / "SimData"))
OUT = Path(__file__).resolve().parent / "examples"


def manifest_value(folder: Path, file: str, key: str) -> str:
    """A true simulation parameter from the folder's manifest.csv."""
    import csv
    with open(folder / "manifest.csv", encoding="utf-8") as f:
        return next(r[key] for r in csv.DictReader(f) if r["file"] == file)


def fig_ta() -> Figure:
    """Ultrafast: 2D map, global-analysis components, kinetics on a split linear-log axis."""
    fig = Figure("FigTA", width_mm=180, height_mm=50, ncols=3)
    fig.ta_map(SIM / "ta" / "TA_001.csv")
    fig.component_spectra(SIM / "das" / "DAS_001.csv")
    fig.linlog_kinetics(SIM / "kinetics" / "KIN_001.csv")
    return fig.finish(OUT / "Fig_TA")


def fig_emission() -> Figure:
    """Emission / nonlinear optics: decay with residuals, power law, polar plot."""
    fig = Figure("FigEm", width_mm=180, height_mm=50, ncols=3)
    fig.decay_residuals(SIM / "tcspc" / "TCSPC_001.csv")
    fig.power_law(SIM / "fluence" / "PD_001.csv")
    exc = manifest_value(SIM / "polar", "SHG_003.csv", "excitation_nm")
    fig.polar(SIM / "polar" / "SHG_003.csv", labels=("Par.", "Perp."), note=f"{exc} nm")
    return fig.finish(OUT / "Fig_Emission")


def fig_device() -> Figure:
    """Spectra, kinetics fit, stacked XRD series with reference card, double-pulse waveform."""
    fig = Figure("FigDev", width_mm=120, height_mm=100, ncols=2, nrows=2)
    fig.spectra_lines([SIM / "spectra" / f"PL_{i:03d}.csv" for i in (1, 2, 3)],
                      ["PL 1", "PL 2", "PL 3"], ytitle="PL intensity (norm.)", normalize=True)
    fig.kinetics_fit(SIM / "kinetics" / "KIN_002.csv", t_min=2.0)
    fig.stacked_offset([SIM / "xrd" / f"XRD_{i:03d}.csv" for i in (1, 3, 5, 7, 10)],
                       ["100 \\+(o)C", "200 \\+(o)C", "300 \\+(o)C", "400 \\+(o)C", "550 \\+(o)C"],
                       reference=SIM / "xrd" / "reference_card.csv", xlim=(10, 60))
    fig.dual_y_waveform(SIM / "voltage" / "DPT_001.csv")
    return fig.finish(OUT / "Fig_Device")


def fig_fet() -> Figure:
    """Transistor and impedance: transfer, output, Nyquist, Bode."""
    fig = Figure("FigFET", width_mm=120, height_mm=100, ncols=2, nrows=2)
    fig.transfer_curves(SIM / "fet" / "FET_001_transfer.csv")
    fig.output_curves(SIM / "fet" / "FET_001_output.csv")
    fig.nyquist([SIM / "eis" / f"EIS_{i:03d}.csv" for i in (20, 6, 5)], ["Sample 1", "Sample 2", "Sample 3"])
    fig.bode(SIM / "eis" / "EIS_002.csv")
    return fig.finish(OUT / "Fig_FET_EIS")


def fig_reliability() -> Figure:
    """Device statistics, dielectric breakdown (Weibull), long-term stability with a broken time axis."""
    fig = Figure("FigRel", width_mm=180, height_mm=50, ncols=3)
    fig.box_points(SIM / "stats" / "STAT_001.csv", ytitle=r"\g(m) (cm\+(2) V\+(-1) s\+(-1))")
    fig.weibull(SIM / "weibull" / "TBD_001.csv")
    fig.stability(SIM / "stability" / "STAB_001.csv")
    return fig.finish(OUT / "Fig_Reliability")


FIGS = {"ta": fig_ta, "emission": fig_emission, "device": fig_device, "fet": fig_fet,
        "reliability": fig_reliability}

if __name__ == "__main__":
    if not SIM.is_dir():
        sys.exit(f"SimData not found at {SIM}; copy it next to NatureStyle or set NATURESTYLE_SIMDATA.")
    names = [a for a in sys.argv[1:] if not a.startswith("-")] or list(FIGS)
    ensure_mcp()          # switches to the bundled originlab-mcp Python first if this one lacks `mcp`
    for n in names:
        print(f"== {n}")
        failures = run(FIGS[n]().calls, verbose="-v" in sys.argv)
        print(f"   {'OK' if failures == 0 else f'{failures} failed call(s)'}")
