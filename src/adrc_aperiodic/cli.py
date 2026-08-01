"""Command-line interface:  adrc-pipeline <command>

Commands
  run       Process a folder (or one night) end-to-end. This is the usual command.
  preflight Check a whole folder BEFORE running it: did every recording find its scoring
            file, do the two line up in time, are the stage labels recognised.
  link      Work out how the EEG filenames map onto the ADRC participant ids.
  inspect   Show a recording's channels, duration, start time and any embedded stages.
  stages    Read a sleep-scoring file and show what the pipeline would make of it.
  gui       Launch the offline desktop GUI.
  webgui    Launch the Streamlit web GUI (alternative).
  export    Re-make the share formats (PDF / standalone HTML / zip) for a finished run.
  config    Print the resolved configuration (after defaults + overrides).

Everything is driven by config/config.yaml; --set lets you override any single key from
the command line without editing the file, e.g.
    adrc-pipeline run --set fooof.freq_range=[1,45] --set analysis.dose_stage=N3
"""
from __future__ import annotations

import argparse
import ast
import os
import sys
from pathlib import Path
from typing import Any, List, Optional

from .config import Config, load_config
from .logging_utils import info, setup_logging


def _coerce(value: str) -> Any:
    """Turn a CLI string into a Python value (int/float/bool/list/None/str)."""
    low = value.strip().lower()
    if low in {"none", "null", "~"}:
        return None
    if low in {"true", "yes"}:
        return True
    if low in {"false", "no"}:
        return False
    try:
        return ast.literal_eval(value)
    except Exception:
        return value


def _apply_overrides(cfg: Config, sets: Optional[List[str]]) -> Config:
    for item in sets or []:
        if "=" not in item:
            raise SystemExit(f"--set expects section.key=value, got {item!r}")
        dotted, raw = item.split("=", 1)
        keys = dotted.strip().split(".")
        node = cfg.data
        for k in keys[:-1]:
            node = node.setdefault(k, {})
        node[keys[-1]] = _coerce(raw)
    cfg.validate()
    return cfg


def _load(args) -> Config:
    cfg = load_config(getattr(args, "config", None))
    _apply_overrides(cfg, getattr(args, "set", None))
    if getattr(args, "input_dir", None):
        cfg.data.setdefault("io", {})["input_dir"] = args.input_dir
    if getattr(args, "output", None):
        cfg.data.setdefault("io", {})["output_dir"] = args.output
    if getattr(args, "pattern", None):
        cfg.data.setdefault("io", {})["file_glob"] = args.pattern
    if getattr(args, "recursive", None) is not None:
        cfg.data.setdefault("io", {})["recursive"] = args.recursive
    if getattr(args, "participants", None):
        cfg.data.setdefault("stats", {})["participants_csv"] = args.participants
    return cfg


def _resolve_output_conflict(cfg: Config, mode: str) -> None:
    """Handle an output folder that already has results: overwrite / copy / ask."""
    from .batch import output_has_results, timestamped_sibling
    if not output_has_results(cfg.output_dir):
        return
    if mode == "ask":
        ans = input(f"\n'{cfg.output_dir}' already has results.\n"
                    "  [o] overwrite   [c] save a new copy   [a] abort  ? ").strip().lower()
        mode = {"o": "overwrite", "c": "copy", "a": "abort"}.get(ans[:1], "overwrite")
    if mode == "copy":
        new = timestamped_sibling(cfg.output_dir)
        cfg.data["io"]["output_dir"] = str(new)
        print(f"Saving this run to a new copy: {new}")
    elif mode == "abort":
        raise SystemExit("Aborted - no changes made.")


def cmd_run(args) -> int:
    import pandas as pd
    from .batch import order_master_columns, run_batch
    from .pipeline import run_pipeline

    cfg = _load(args)
    _resolve_output_conflict(cfg, getattr(args, "if_exists", "overwrite"))
    setup_logging(cfg.output_dir)

    if args.input:                       # a single night
        cfg.output_dir.mkdir(parents=True, exist_ok=True)
        result = run_pipeline(args.input, cfg=cfg)
        master = order_master_columns(pd.DataFrame([result.master_record]))
        master.to_csv(cfg.output_dir / "master_everything.csv", index=False)
        if not args.no_stats and cfg.get("stats", "enabled", True):
            from . import reporting
            reporting.build_cohort_outputs(cfg, master, [result], cfg.output_dir)
        info(f"\nDone. Outputs in: {cfg.output_dir}")
        info(f"Open the QC report: {result.output_paths.get('qc_report')}")
        return 0

    outputs = run_batch(cfg=cfg, run_stats=not args.no_stats)
    info(f"\nDone. Outputs in: {cfg.output_dir}")
    if "cohort_report" in outputs:
        info(f"Open the cohort report: {outputs['cohort_report']}")
    return 0


def cmd_preflight(args) -> int:
    """Check a whole folder of nights before committing hours to processing it."""
    from .preflight import log_report, preflight
    cfg = _load(args)
    setup_logging(None)
    df = preflight(cfg, read_scoring=not args.quick)
    counts = log_report(df)
    out = Path(args.out) if args.out else (cfg.output_dir / "preflight.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    print(f"\nFull per-recording report: {out}")
    if counts["fail"]:
        print(f"\n{counts['fail']} recording(s) would fail. Fix those before running the "
              "batch - see the 'problems' column.")
        return 1
    if counts["warn"]:
        print(f"\n{counts['warn']} recording(s) have warnings but would still run.")
    else:
        print("\nEverything checks out. You can run the batch.")
    return 0


def cmd_link(args) -> int:
    """Work out how the EEG filenames map onto the ADRC participant ids.

    Use this when nobody has told you the mapping yet: it tries every strategy against
    your real filenames and the sleep-ID crosswalk and shows which one actually fits,
    so the answer is measured rather than assumed.
    """
    from .batch import find_recordings
    from .linkage import explore_linkage, load_sleep_ids
    from .metadata import MetadataResolver
    setup_logging(None)
    cfg = _load(args)
    if args.sleep_ids:
        cfg.data.setdefault("linkage", {})["sleep_ids_csv"] = args.sleep_ids

    if args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    else:
        files = find_recordings(cfg.input_dir,
                                pattern=cfg.get("io", "file_glob", "*.edf"),
                                recursive=bool(cfg.get("io", "recursive", True)))
        resolver = MetadataResolver(cfg)
        codes = sorted({resolver.resolve(f).participant for f in files})
    print(f"\nEEG participant codes found: {len(codes)}")
    print("  " + ", ".join(codes[:15]) + (" ..." if len(codes) > 15 else ""))

    sleep_csv = cfg.get("linkage", "sleep_ids_csv")
    if sleep_csv:
        p = cfg.resolve_path(str(sleep_csv))
        if p.exists():
            sleep = load_sleep_ids(p, cfg)
            print(f"\nCrosswalk {p.name}: {len(sleep)} sleep visit(s), "
                  f"{sleep['sleep_id'].nunique()} sleep id(s), "
                  f"{sleep['mapid'].nunique()} ADRC id(s)")
        else:
            print(f"\n!! linkage.sleep_ids_csv not found: {p}")
    else:
        print("\n!! No linkage.sleep_ids_csv configured — only the strategies that don't "
              "need the crosswalk can be tested. Pass --sleep-ids /path/to/sleep_IDs.csv.")

    df = explore_linkage(codes, cfg)
    print("\nHow well each strategy fits your filenames:\n")
    print(df.to_string(index=False))

    best = df.iloc[0] if len(df) else None
    print()
    if best is None or best["matched"] == 0:
        print("None of the strategies matched anything. Either the crosswalk is missing, "
              "or the EEG codes relate to the ADRC ids in a way not covered here — in "
              "which case build a two-column CSV (eeg_code, mapid) and set "
              "linkage.strategy: crosswalk with linkage.crosswalk_csv.")
        return 1
    print(f"Best fit: '{best['strategy']}' matched {best['matched']}/{best['total']} "
          f"({best['match_pct']}%).")
    if best["collisions"]:
        print(f"!! {best['collisions']} code(s) collided onto the same ADRC id — that "
              "strategy is losing information; do not use it.")
    print(f"\nTo lock it in, set this in config/config.yaml:\n"
          f"  linkage:\n    strategy: \"{best['strategy']}\"")
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(args.out, index=False)
        print(f"\nSaved the comparison to {args.out}")
        print("   NOTE: that file contains real participant ids. Keep it out of the repo "
              "(.gitignore already blocks every .csv) and off shared drives.")
    return 0


def cmd_inspect(args) -> int:
    """Show what is inside a recording without running anything."""
    from .io_edf import describe_edf
    setup_logging(None)
    d = describe_edf(args.file)
    print(f"\nFile           : {d['path']}")
    print(f"Sampling rate  : {d['sfreq']:.1f} Hz")
    print(f"Duration       : {d['duration_sec'] / 3600:.2f} h")
    print(f"Recording start: {d['start_clock']}")
    print(f"Channels ({d['n_channels']}):")
    for ch in d["channels"]:
        print(f"   - {ch}")
    if d["annotation_labels"]:
        print("\nAnnotations embedded in the EDF:")
        for lab, n in sorted(d["annotation_labels"].items(), key=lambda kv: -kv[1]):
            print(f"   {lab!r:<24} x{n}")
        print("\nIf these look like sleep stages, hypnogram.source='auto' will use them.")
    else:
        print("\nNo annotations embedded in the EDF - stages must come from a scoring file "
              "(see the `stages` command to check yours).")
    return 0


def cmd_stages(args) -> int:
    """Read a scoring file and report what the pipeline would make of it."""
    from pathlib import Path as _P

    from .config import NON_SLEEP_STAGES
    from .hypnogram import read_scoring_table
    setup_logging(None)
    cfg = _load(args)
    path = _P(args.file)
    stages, times, n = read_scoring_table(path, cfg)
    canon = [cfg.canonical_stage(s) for s in stages]
    counts: dict = {}
    for c in canon:
        counts[c] = counts.get(c, 0) + 1
    epoch_sec = float(cfg.get("hypnogram", "epoch_sec", 30.0))
    wanted = set(cfg.stages_to_analyze or [])
    min_epochs = int(cfg.get("hypnogram", "min_clean_epochs", 10))

    print(f"\nScoring file : {path}")
    print(f"Rows         : {n}")
    print(f"First 5 times: {list(times[:5])}")
    print("\nStage labels after mapping through hypnogram.stage_aliases:")
    print(f"   {'stage':<12} {'epochs':>7} {'minutes':>10}   analysed?")
    for k, v in sorted(counts.items(), key=lambda kv: -kv[1]):
        if k in NON_SLEEP_STAGES:
            verdict = "no - not a sleep stage (counted, never fitted)"
        elif wanted and k not in wanted:
            verdict = "no - not in hypnogram.stages_to_analyze"
        elif v < min_epochs:
            verdict = f"no - fewer than hypnogram.min_clean_epochs ({min_epochs})"
        else:
            verdict = "yes"
        print(f"   {k:<12} {v:>7} {v * epoch_sec / 60.0:>9.1f}   {verdict}")

    known = set(cfg.stage_aliases.values()) | NON_SLEEP_STAGES
    unknown = sorted({c for c in counts if c not in known})
    if unknown:
        print(f"\n!! Unrecognised labels: {unknown}")
        print("   They are kept as-is and will NOT be analysed. Add them to "
              "hypnogram.stage_aliases in config.yaml so they map onto W / N1 / N2 / N3 / R "
              "(or onto LIGHTS / MOVEMENT / UNSCORED if they are not sleep stages).")
    else:
        print("\nEvery label mapped onto a canonical stage.")
    total = sum(v for k, v in counts.items() if k not in NON_SLEEP_STAGES
                and (not wanted or k in wanted))
    print(f"\nAnalysable: {total} epoch(s) = {total * epoch_sec / 60.0:.1f} minutes.")
    return 0


def cmd_gui(args) -> int:
    try:
        from . import gui
    except Exception as exc:
        print(f"Could not start the desktop GUI ({exc}).\n"
              "If Tkinter is unavailable, try the web GUI:  adrc-pipeline webgui",
              file=sys.stderr)
        return 1
    return gui.main(config_path=args.config)


def _silence_streamlit_prompt() -> None:
    cred = Path.home() / ".streamlit" / "credentials.toml"
    if not cred.exists():
        cred.parent.mkdir(parents=True, exist_ok=True)
        cred.write_text('[general]\nemail = ""\n')


def cmd_webgui(args) -> int:
    try:
        import streamlit  # noqa: F401
    except ImportError:
        print("The web GUI needs streamlit:\n  pip install streamlit\n"
              "then re-run:  adrc-pipeline webgui\n"
              "(Or just use the desktop GUI: adrc-pipeline gui)", file=sys.stderr)
        return 1
    import subprocess
    _silence_streamlit_prompt()
    env = dict(os.environ)
    env["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
    gui_path = Path(__file__).resolve().parent / "gui_web.py"
    cmd = [sys.executable, "-m", "streamlit", "run", str(gui_path),
           "--browser.gatherUsageStats", "false", "--server.headless", "false"]
    if args.config:
        cmd += ["--", "--config", args.config]
    return subprocess.call(cmd, env=env)


def cmd_export(args) -> int:
    from .reporting import export as EX
    out = Path(args.output) if args.output else load_config(args.config).output_dir
    if not out.exists():
        print(f"Output folder not found: {out}", file=sys.stderr)
        return 2
    paths = EX.export_all(out)
    if not paths:
        print(f"Nothing to export in {out} (run the pipeline first).", file=sys.stderr)
        return 1
    print("Exported:")
    for k, v in paths.items():
        print(f"  {k}: {v}")
    return 0


def cmd_config(args) -> int:
    import yaml
    cfg = _load(args)
    print(yaml.safe_dump(cfg.as_dict(), sort_keys=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="adrc-pipeline",
        description="Knight ADRC overnight .edf sleep EEG -> aperiodic exponent per sleep stage.")
    p.add_argument("--config", default=None,
                   help="Path to config.yaml (default: repo config/config.yaml)")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", help="Process a folder of nights (or a single night).")
    r.add_argument("--input", default=None, help="A single .edf file to process.")
    r.add_argument("--input-dir", default=None, help="Folder of .edf files (overrides config).")
    r.add_argument("--output", default=None, help="Output folder (overrides config).")
    r.add_argument("--pattern", default=None, help="Glob for batch mode (e.g. '*' or '*.edf').")
    r.add_argument("--participants", default=None,
                   help="Participant biomarker/cognition CSV (sets stats.participants_csv).")
    r.add_argument("--recursive", dest="recursive", action="store_true", default=None,
                   help="Search sub-folders.")
    r.add_argument("--no-recursive", dest="recursive", action="store_false",
                   help="Do not search sub-folders.")
    r.add_argument("--no-stats", action="store_true", help="Skip cohort statistics/report.")
    r.add_argument("--if-exists", choices=["overwrite", "copy", "ask"], default="overwrite",
                   help="If the output folder already has results (default: overwrite).")
    r.add_argument("--set", action="append", metavar="section.key=value",
                   help="Override any config key (repeatable).")
    r.set_defaults(func=cmd_run)

    pf = sub.add_parser("preflight",
                        help="Check a whole folder before running: pairing, channels, "
                             "durations, stage labels and time alignment.")
    pf.add_argument("--input-dir", default=None, help="Folder of .edf files.")
    pf.add_argument("--output", default=None, help="Output folder (for the default CSV path).")
    pf.add_argument("--pattern", default=None, help="Glob for the recordings (e.g. '*.edf').")
    pf.add_argument("--out", default=None, help="Where to write the report CSV.")
    pf.add_argument("--quick", action="store_true",
                    help="Only check pairing; don't open the scoring files.")
    pf.add_argument("--recursive", dest="recursive", action="store_true", default=None)
    pf.add_argument("--no-recursive", dest="recursive", action="store_false")
    pf.add_argument("--set", action="append", metavar="section.key=value")
    pf.set_defaults(func=cmd_preflight)

    lk = sub.add_parser("link",
                        help="Work out how the EEG filenames map onto the ADRC "
                             "participant ids (try every strategy, report which fits).")
    lk.add_argument("--input-dir", default=None, help="Folder of .edf files.")
    lk.add_argument("--pattern", default=None, help="Glob for the recordings.")
    lk.add_argument("--sleep-ids", default=None,
                    help="Path to sleep_IDs.csv (sets linkage.sleep_ids_csv).")
    lk.add_argument("--codes", default=None,
                    help="Comma-separated EEG codes to test instead of scanning a folder.")
    lk.add_argument("--out", default=None, help="Write the comparison table to this CSV.")
    lk.add_argument("--recursive", dest="recursive", action="store_true", default=None)
    lk.add_argument("--no-recursive", dest="recursive", action="store_false")
    lk.add_argument("--set", action="append", metavar="section.key=value")
    lk.set_defaults(func=cmd_link)

    i = sub.add_parser("inspect", help="Show a recording's channels, length and annotations.")
    i.add_argument("file", help="Path to an .edf file.")
    i.set_defaults(func=cmd_inspect)

    s = sub.add_parser("stages", help="Check a sleep-scoring file before running.")
    s.add_argument("file", help="Path to a scoring file (.xlsx / .csv).")
    s.add_argument("--set", action="append", metavar="section.key=value")
    s.set_defaults(func=cmd_stages)

    g = sub.add_parser("gui", help="Launch the native desktop GUI.")
    g.set_defaults(func=cmd_gui)

    w = sub.add_parser("webgui", help="Launch the Streamlit web GUI (alternative).")
    w.set_defaults(func=cmd_webgui)

    e = sub.add_parser("export", help="Make share-ready formats (PDF, standalone HTML, ZIP).")
    e.add_argument("--output", default=None, help="The run's output folder.")
    e.set_defaults(func=cmd_export)

    c = sub.add_parser("config", help="Print the resolved configuration and exit.")
    c.add_argument("--set", action="append", metavar="section.key=value")
    c.set_defaults(func=cmd_config)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (FileNotFoundError, NotADirectoryError, ValueError) as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
