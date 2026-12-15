"""Batch plotting with the NatureStyle presets: one styled stand-alone figure per data file.

    python plot_batch.py <preset> <files or globs ...> --out <folder> [--set key=value ...] [--overlay]
    python plot_batch.py --jobs <jobs.csv> --out <folder> [--workers 3]

  <preset>     a preset of nature_style.Figure, e.g. power_law, kinetics_fit, ta_map, transfer_curves
  --set        preset option, value as a Python literal: --set t_min=2.0 --set "xlim=(10, 60)"
               (text needs no quotes: --set "ytitle=PL intensity (counts)")
  --overlay    presets that take several files (spectra_lines, nyquist, stacked_offset): all files in one figure
  --jobs       CSV with columns preset, file, name (optional), options (optional, "key=value; key=value")
  --workers    use this many independent Origin instances, each keeping its MCP session for the batch

Each figure is written as PNG, PDF and OPJU. If the output folder already exists, a fresh run folder is
created inside it. Failed figures are retried in a separate path. batch_log.csv records each result.

From Python:
    from plot_batch import Job, batch
    batch([Job("power_law", "PD_001.csv"), Job("kinetics_fit", "KIN_002.csv", {"t_min": 2.0})], "out")
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import csv
import glob
import inspect
import json
import os
import re
import subprocess
import sys
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import mkdtemp

from nature_style import Figure, _mcp_session, _release_origin, _run_calls, ensure_mcp, find_mcp_server, single


@dataclass
class Job:
    preset: str
    files: list | str | Path              # one file, or several for an overlay
    options: dict = field(default_factory=dict)
    name: str | None = None                # output name; default: the (first) file's stem


def _preset_args(preset: str, files: list[Path]) -> tuple[list, dict]:
    """Positional arguments for a preset: a list for presets taking `files` (plus default labels = stems)."""
    if not hasattr(Figure, preset):
        raise SystemExit(f"unknown preset '{preset}'; presets: {', '.join(presets())}")
    params = list(inspect.signature(getattr(Figure, preset)).parameters)[1:]      # without self
    if params and params[0] == "files":
        extra = {"labels": [f.stem for f in files]} if "labels" in params[1:2] else {}
        return [files], extra
    if len(files) != 1:
        raise SystemExit(f"preset '{preset}' takes one file per figure")
    return [files[0]], {}


def presets() -> list[str]:
    return sorted(n for n, f in vars(Figure).items() if callable(f) and hasattr(f, "__wrapped__"))


def _prepare_jobs(jobs):
    prepared, names = [], set()
    for job in jobs:
        files = [Path(f).resolve() for f in (job.files if isinstance(job.files, (list, tuple)) else [job.files])]
        if not files or any(not file.is_file() for file in files):
            raise ValueError(f"Missing data file for {job.preset}: {files}")
        args, defaults = _preset_args(job.preset, files)
        stem = job.name or files[0].stem
        if re.search(r'[<>:"/\\|?*\x00-\x1f]', stem) or stem.endswith((" ", ".")) or re.fullmatch(
            r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", stem.split(".")[0]
        ):
            raise ValueError(f"Invalid output name: {stem}")
        name = stem
        i = 2
        while name.casefold() in names:
            name = f"{stem}_{i}"
            i += 1
        names.add(name.casefold())
        prepared.append((job, files, args, {**defaults, **job.options}, name))
    return prepared


def _new_run_folder(out_dir):
    try:
        out_dir.mkdir(parents=True)
    except FileExistsError:
        if not out_dir.is_dir():
            raise NotADirectoryError(out_dir) from None
        return Path(mkdtemp(prefix="run-", dir=out_dir))
    return out_dir


def _private_worker_command():
    if os.name != "nt":
        raise ValueError("Independent Origin workers need Windows.")
    server_python = Path(find_mcp_server()).resolve().with_name("python.exe")
    python = server_python if server_python.is_file() else Path(sys.executable)
    check = subprocess.run(
        [str(python), "-B", "-c",
         "import importlib.util as u, sys; sys.exit(any(u.find_spec(n) is None for n in "
         "('originlab_mcp', 'originpro', 'OriginExt')))"],
        capture_output=True,
    )
    if check.returncode != 0:
        raise RuntimeError(f"Use the originlab-mcp virtual environment for --workers. Checked {python}.")
    return str(python), ("-B", str(Path(__file__).with_name("origin_worker.py").resolve()))


def _origin_pids():
    output = subprocess.run(["tasklist.exe", "/fo", "csv", "/nh"], check=True, capture_output=True,
                            encoding="mbcs").stdout
    return {int(row[1]) for row in csv.reader(output.splitlines())
            if len(row) > 1 and row[0].lower() in {"origin.exe", "origin64.exe"}}


async def _origin_data(session, tool_name, arguments=None):
    result = await session.call_tool(tool_name, arguments or {})
    payload = json.loads("".join(getattr(item, "text", "") for item in result.content))
    if result.isError or payload.get("ok") is not True:
        raise RuntimeError(f"{tool_name}: {payload.get('message', payload)}")
    return payload.get("data") or {}


async def _close_origin(session) -> bool:
    try:
        await _origin_data(session, "close_origin")
        return True
    except Exception as exc:
        print(f"[FAIL] close_origin: {exc}", flush=True)
        return False


async def _draw_jobs(queue, prepared, records, session, worker, pid, run_dir, work_dir, retries, t_start):
    while not queue.empty():
        index = queue.get_nowait()
        job, files, args, options, name = prepared[index]
        t0, status, detail = time.perf_counter(), "failed", ""
        for attempt in range(1 + retries):
            base = run_dir / name if attempt == 0 else run_dir / "retries" / name / f"attempt-{attempt + 1}" / name
            try:
                figure_options = {"name": name, **options, "work_dir": work_dir / name / f"attempt-{attempt + 1}"}
                figure = single(job.preset, *args, out=base, **figure_options)
                failures = await _run_calls(session, figure.calls, verbose=False)
                if failures:
                    raise RuntimeError(f"{failures} failed Origin tool call(s)")
                exports = [base.parent / f"{base.name}.{ext}" for ext in ("png", "pdf", "opju")]
                if any(not path.is_file() or not path.stat().st_size for path in exports):
                    raise RuntimeError("A PNG, PDF or OPJU export is missing.")
                status = "ok" if attempt == 0 else f"ok (retry {attempt})"
                break
            except Exception as exc:
                detail = f"{type(exc).__name__}: {exc}"
                print(f"[worker {worker}] {name} attempt {attempt + 1}: {detail}", flush=True)
        records[index] = {
            "name": name, "preset": job.preset, "files": "; ".join(map(str, files)),
            "options": repr(job.options) if job.options else "", "status": status,
            "seconds": round(time.perf_counter() - t0, 1), "worker": worker, "origin_pid": pid,
            "output_base": base.relative_to(run_dir).as_posix(), "error": detail if status == "failed" else "",
        }
        print(f"[{time.perf_counter() - t_start:6.1f} s] {name:28s} {job.preset:18s} {status}", flush=True)


async def _batch(prepared, records, run_dir, retries, workers):
    command, args = _private_worker_command() if workers is not None else (None, ())
    queue = asyncio.Queue()
    for index in range(len(prepared)):
        queue.put_nowait(index)
    sessions = []
    t_start = time.perf_counter()
    async with AsyncExitStack() as stack:
        try:
            for worker in range(1, min(workers or 1, len(prepared)) + 1):
                work_dir = run_dir / "_work" / f"worker-{worker}"
                work_dir.mkdir(parents=True)
                errlog = stack.enter_context((work_dir / "mcp.log").open("w", encoding="utf-8"))
                before = _origin_pids() if workers is not None else set()
                session = await stack.enter_async_context(_mcp_session(command, args, errlog=errlog))
                sessions.append((session, worker, "", work_dir))
                if workers is not None:
                    state = await _origin_data(session, "read_origin_session")
                    new = _origin_pids() - before
                    if len(new) != 1 or any(state.get("counts", {}).values()):
                        raise RuntimeError(f"Worker {worker} could not be verified as a new, empty Origin instance.")
                    pid = new.pop()
                    sessions[-1] = (session, worker, pid, work_dir)
                    print(f"Origin worker {worker}: PID {pid}", flush=True)
            if workers is not None:
                for session, worker, _, _ in sessions:
                    await _origin_data(session, "execute_labtalk", {"command": f"nsBatchWorker={worker};"})
                for session, worker, _, _ in sessions:
                    marker = await _origin_data(session, "get_labtalk_variable", {"name": "nsBatchWorker"})
                    if marker.get("value") != worker:
                        raise RuntimeError("Origin workers do not have independent project state.")
            await asyncio.gather(*(
                _draw_jobs(queue, prepared, records, session, worker, pid, run_dir, work_dir, retries, t_start)
                for session, worker, pid, work_dir in sessions
            ))
        finally:
            # A private worker's Origin is closed: only released, it would stay running hidden with the last
            # figure's project open, and Windows keeps that .opju locked (it cannot be moved or deleted).
            end = _close_origin if workers is not None else _release_origin
            released = [await end(session) for session, _, _, _ in sessions]
    if not all(released):
        raise RuntimeError("At least one Origin instance did not confirm release.")


def batch(jobs: list[Job], out_dir: Path | str, retries: int = 1, *, workers: int | None = None) -> list[str]:
    """Draw jobs with one MCP session per worker; return the names that failed after all attempts."""
    if not isinstance(retries, int) or retries < 0 or workers is not None and (
        not isinstance(workers, int) or workers < 1
    ):
        raise ValueError("Retries must be nonnegative and the number of workers must be positive.")
    prepared = _prepare_jobs(jobs)
    if prepared:
        ensure_mcp()
    run_dir = _new_run_folder(Path(out_dir).resolve())
    print(f"Outputs: {run_dir}", flush=True)
    records = [None] * len(prepared)
    try:
        if prepared:
            asyncio.run(_batch(prepared, records, run_dir, retries, workers))
    finally:
        log = [row for row in records if row is not None]
        with (run_dir / "batch_log.csv").open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=list(log[0]) if log else ["name"])
            writer.writeheader()
            writer.writerows(log)
    failed = [row["name"] for row in log if row["status"] == "failed"]
    print(f"Failed: {failed}" if failed else f"All {len(log)} plots complete.", flush=True)
    return failed


def _value(text: str):
    try:
        return ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return text


def _options(pairs) -> dict:
    out = {}
    for p in pairs:
        if p.strip():
            k, v = p.split("=", 1)
            out[k.strip()] = _value(v.strip())
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("preset", nargs="?", help="preset name (" + ", ".join(presets()) + ")")
    ap.add_argument("files", nargs="*", help="data files or glob patterns")
    ap.add_argument("--out", required=True, help="output folder")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="preset option")
    ap.add_argument("--overlay", action="store_true", help="all files in one figure (multi-file presets)")
    ap.add_argument("--name", help="output name for --overlay")
    ap.add_argument("--jobs", help="CSV job list instead of preset + files")
    ap.add_argument("--workers", type=int, help="number of independent Origin instances")
    a = ap.parse_args()
    if a.jobs:
        with open(a.jobs, encoding="utf-8-sig") as f:
            jobs = [Job(r["preset"].strip(), r["file"].strip(), _options((r.get("options") or "").split(";")),
                        (r.get("name") or "").strip() or None) for r in csv.DictReader(f)]
    else:
        if not a.preset or not a.files:
            ap.error("give a preset and files, or --jobs")
        files = sorted({Path(p) for pat in a.files for p in (glob.glob(pat) or [pat])})
        missing = [str(f) for f in files if not f.exists()]
        if missing:
            ap.error("no such file: " + ", ".join(missing))
        opts = _options(a.set)
        jobs = ([Job(a.preset, files, opts, a.name)] if a.overlay
                else [Job(a.preset, f, opts) for f in files])
    return 1 if batch(jobs, a.out, workers=a.workers) else 0


if __name__ == "__main__":
    sys.exit(main())
