"""Pre-flight check: verify a whole folder of nights BEFORE running anything.

Processing hundreds of overnight recordings takes hours. Discovering three hours in
that half of them never found their scoring file - or, far worse, discovering nothing
because they quietly found the *wrong* one - is the failure this module exists to
prevent.

For every recording it answers, in seconds and without loading any signal data:

* which participant and night was parsed from the filename (the biomarker join key);
* which channel would be analysed;
* how long the recording is and what clock time it starts at;
* **which scoring file it paired with, and why**;
* whether the scoring and the recording actually overlap in time;
* what stage labels the scoring contains, and whether any are unrecognised.

Run it with ``adrc-pipeline preflight --input-dir /path/to/nights``. The batch layer
runs the pairing half of it automatically and refuses to start if recordings are
unpaired (``hypnogram.strict_pairing``).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

from .config import Config, NON_SLEEP_STAGES
from .hypnogram import (DAY_SEC, _time_of_day_seconds, _unwrap_clock,
                        clear_pairing_cache, find_hypnogram_file, read_scoring_table)
from .io_edf import format_clock
from .logging_utils import banner, info, warn
from .metadata import FileMetadata, MetadataResolver

OK, WARN, FAIL = "OK", "WARN", "FAIL"


def _edf_header(path: Path) -> Dict[str, Any]:
    """Header-only facts about a recording. Never preloads the signal."""
    import mne
    raw = mne.io.read_raw_edf(str(path), preload=False, verbose=False)
    from .io_edf import measurement_start_seconds, resolve_channel
    out = dict(
        sfreq=float(raw.info["sfreq"]),
        n_channels=len(raw.ch_names),
        channels=list(raw.ch_names),
        duration_h=float(raw.times[-1]) / 3600.0 if len(raw.times) else 0.0,
        start_sec=measurement_start_seconds(raw),
        embedded_labels=sorted({str(d) for d in raw.annotations.description}),
    )
    try:
        out["analysis_channel"] = resolve_channel(raw, None, None)
    except Exception:
        out["analysis_channel"] = ""
    return out


def _scoring_facts(path: Path, cfg: Config) -> Dict[str, Any]:
    """Read a scoring file and describe it, without touching the EEG."""
    stages, times, n_rows = read_scoring_table(path, cfg)
    canon = [cfg.canonical_stage(s) for s in stages]
    counts: Dict[str, int] = {}
    for c in canon:
        counts[c] = counts.get(c, 0) + 1
    known = set(cfg.stage_aliases.values()) | NON_SLEEP_STAGES
    unknown = sorted({c for c in counts if c not in known})

    parsed = [_time_of_day_seconds(t) for t in times]
    tod = np.array([np.nan if v is None else float(v) for v in parsed], dtype=float)
    n_unparsed = int(np.sum(~np.isfinite(tod)))
    first = last = None
    median_step = None
    if np.isfinite(tod).any():
        unwrapped = _unwrap_clock(tod)
        good = unwrapped[np.isfinite(unwrapped)]
        first, last = float(good[0]), float(good[-1])
        if len(good) > 2:
            d = np.diff(good)
            d = d[np.isfinite(d) & (d > 0)]
            if len(d):
                median_step = float(np.median(d))
    return dict(n_rows=n_rows, stage_counts=counts, unknown_labels=unknown,
                n_unparsed_times=n_unparsed, first_sec=first, last_sec=last,
                median_step_sec=median_step)


def _check_overlap(rec_start: Optional[float], rec_len_h: float,
                   first: Optional[float], last: Optional[float],
                   epoch_sec: float) -> Tuple[Optional[float], Optional[float], str]:
    """Return ``(offset of first scored epoch in minutes, coverage %, note)``."""
    if rec_start is None:
        return None, None, "the EDF header has no start time; alignment falls back to t=0"
    if first is None or last is None:
        return None, None, "no clock time in the scoring file could be parsed"
    offset = first - rec_start
    if offset < -0.5 * DAY_SEC:
        offset += DAY_SEC
    scored_span = (last - first) + epoch_sec
    rec_len = rec_len_h * 3600.0
    if rec_len <= 0:
        return offset / 60.0, None, "the recording has no duration"
    overlap = max(0.0, min(offset + scored_span, rec_len) - max(offset, 0.0))
    coverage = 100.0 * overlap / rec_len
    note = ""
    if coverage <= 0:
        note = ("the scoring does not overlap the recording at all - almost certainly a "
                "different night, or the wrong time column")
    elif coverage < 50:
        note = f"the scoring covers only {coverage:.0f}% of the recording"
    elif offset < -epoch_sec:
        note = f"scoring starts {abs(offset) / 60.0:.0f} min before the recording does"
    return offset / 60.0, coverage, note


def preflight(cfg: Config, input_files: Optional[Iterable[Path]] = None,
              read_scoring: bool = True) -> pd.DataFrame:
    """Check every recording in the input folder. Returns one row per recording."""
    from .batch import find_recordings
    if input_files is None:
        input_files = find_recordings(cfg.input_dir,
                                      pattern=cfg.get("io", "file_glob", "*.edf"),
                                      recursive=bool(cfg.get("io", "recursive", True)))
    files = [Path(f) for f in input_files]
    # Rebuild the scoring index from scratch: in a GUI session the user may have added
    # or renamed files since the last run, and a stale index would pair against them.
    clear_pairing_cache()
    resolver = MetadataResolver(cfg)
    epoch_sec = float(cfg.get("hypnogram", "epoch_sec", 30.0))
    source = str(cfg.get("hypnogram", "source", "auto")).lower()
    wanted = set(cfg.stages_to_analyze or [])

    rows: List[Dict[str, Any]] = []
    for path in files:
        meta: FileMetadata = resolver.resolve(path)
        row: Dict[str, Any] = dict(
            recording=path.name, folder=str(path.parent), subject_id=meta.subject_id,
            participant=meta.participant, visit=meta.visit, night=meta.night,
            identity_flags=";".join(meta.flags))
        problems: List[str] = []
        status = OK
        # Identity flags are never fatal - the guide's rule is "flag, never silently
        # drop". But only the ones that could put data on the WRONG participant or night
        # are worth a warning; a missing visit token in an otherwise clean filename is
        # recorded in identity_flags and left alone.
        for f in meta.flags:
            if f.startswith(("night_ambiguous", "night_missing", "participant_unparsed",
                             "duplicate_identity")):
                problems.append(f"identity: {f}")
                status = WARN

        try:
            hdr = _edf_header(path)
            row.update(analysis_channel=hdr["analysis_channel"],
                       n_channels=hdr["n_channels"],
                       sfreq_hz=round(hdr["sfreq"], 1),
                       duration_h=round(hdr["duration_h"], 2),
                       start_clock=format_clock(hdr["start_sec"]))
        except Exception as exc:
            row.update(scoring_file="", status=FAIL,
                       problems=f"could not read the EDF header: {exc}")
            rows.append(row)
            continue

        # A short recording is worth flagging on real data, but on a deliberately short
        # test dump it would mark every single row WARN and bury the pairing problems
        # this report exists to surface. Hence a setting rather than a constant.
        min_h = float(cfg.get("preflight", "min_expected_hours", 1.0) or 0)
        if min_h and hdr["duration_h"] < min_h:
            problems.append(f"only {hdr['duration_h']:.2f} h long - is this a full night? "
                            f"(expected at least {min_h:g} h; set "
                            "preflight.min_expected_hours to 0 for a short test run)")
            status = WARN

        # -- pairing --
        pair = find_hypnogram_file(path, meta.participant, cfg,
                                   explicit=meta.hypnogram_path or None,
                                   night=meta.night, visit=meta.visit,
                                   night_known=("night_missing" not in meta.flags))
        embedded = len(hdr["embedded_labels"]) > 0 and source in {"auto", "embedded"}
        row["scoring_file"] = pair.path.name if pair.path else ""
        row["scoring_folder"] = str(pair.path.parent) if pair.path else ""
        row["pairing_note"] = pair.note
        row["pairing_ambiguous"] = bool(pair.ambiguous)
        row["pairing_assumed"] = bool(getattr(pair, "assumed", False))
        if pair.ambiguous:
            problems.append(f"ambiguous scoring match ({pair.note})")
            status = WARN
        elif getattr(pair, "assumed", False):
            # Paired, but on an assumption rather than on the filename. Never silent:
            # a wrongly-assumed night produces a result that looks entirely plausible.
            problems.append(f"scoring paired by assumption ({pair.note})")
            status = WARN
        if not pair and not embedded and source != "none":
            problems.append(f"no scoring file found ({pair.note})")
            rows.append({**row, "status": FAIL, "problems": "; ".join(problems)})
            continue

        # -- scoring contents --
        if pair and read_scoring:
            try:
                facts = _scoring_facts(pair.path, cfg)
            except Exception as exc:
                problems.append(f"could not read the scoring file: {exc}")
                rows.append({**row, "status": FAIL, "problems": "; ".join(problems)})
                continue
            row.update(scored_rows=facts["n_rows"],
                       scoring_first_clock=format_clock(facts["first_sec"]),
                       scoring_last_clock=format_clock(facts["last_sec"]),
                       median_step_sec=(round(facts["median_step_sec"], 2)
                                        if facts["median_step_sec"] else ""),
                       unknown_labels=";".join(facts["unknown_labels"]))
            for stage, n in sorted(facts["stage_counts"].items()):
                row[f"scored_{stage}"] = n

            if facts["n_unparsed_times"]:
                problems.append(f"{facts['n_unparsed_times']} time cell(s) could not be parsed")
                status = WARN
            if facts["median_step_sec"] and abs(facts["median_step_sec"] - epoch_sec) > 1.0:
                problems.append(f"scored epochs are {facts['median_step_sec']:.1f} s apart, "
                                f"not {epoch_sec:.0f} s")
                status = FAIL
            if facts["unknown_labels"]:
                problems.append(f"unrecognised stage label(s): {facts['unknown_labels']} - "
                                "add them to hypnogram.stage_aliases")
                status = WARN
            analysable = sum(n for s, n in facts["stage_counts"].items()
                             if s not in NON_SLEEP_STAGES and (not wanted or s in wanted))
            row["scored_analysable_epochs"] = analysable
            if analysable == 0:
                problems.append("no analysable sleep stages in the scoring")
                status = FAIL

            offset_min, coverage, note = _check_overlap(
                hdr["start_sec"], hdr["duration_h"], facts["first_sec"], facts["last_sec"],
                epoch_sec)
            row["scoring_offset_min"] = round(offset_min, 1) if offset_min is not None else ""
            row["scoring_covers_pct"] = round(coverage, 1) if coverage is not None else ""
            if note:
                problems.append(note)
                status = FAIL if (coverage is not None and coverage <= 0) else WARN

        row["status"] = status
        row["problems"] = "; ".join(problems)
        rows.append(row)

    df = pd.DataFrame(rows)
    lead = ["status", "recording", "participant", "visit", "night", "identity_flags",
            "analysis_channel", "duration_h",
            "start_clock", "scoring_file", "scored_rows", "scoring_first_clock",
            "median_step_sec", "scoring_offset_min", "scoring_covers_pct",
            "scored_analysable_epochs", "unknown_labels", "problems"]
    cols = [c for c in lead if c in df.columns] + [c for c in df.columns if c not in lead]
    return df[cols] if not df.empty else df


def summarise(df: pd.DataFrame) -> Dict[str, Any]:
    if df is None or df.empty:
        return dict(n=0, ok=0, warn=0, fail=0)
    s = df["status"].astype(str)
    return dict(n=int(len(df)), ok=int((s == OK).sum()),
                warn=int((s == WARN).sum()), fail=int((s == FAIL).sum()))


def log_report(df: pd.DataFrame, max_rows: int = 40) -> Dict[str, Any]:
    """Print a readable pre-flight report and return the summary counts."""
    counts = summarise(df)
    banner(f"PRE-FLIGHT: {counts['n']} recording(s)  |  "
           f"{counts['ok']} ok, {counts['warn']} warning(s), {counts['fail']} failing")
    if df is None or df.empty:
        return counts

    def _cell(row, key: str, width: int, right: bool = False, suffix: str = "") -> str:
        v = row.get(key, "")
        text = "" if v is None or (isinstance(v, float) and np.isnan(v)) else f"{v}{suffix}"
        text = text[:width]
        return f"{text:>{width}}" if right else f"{text:<{width}}"

    info(f"{'':2} {'recording':<34} {'particip.':<10} {'ch':<10} {'dur':>5}  "
         f"{'start':<9} {'scoring file':<34} {'rows':>5} {'cover':>6}")
    for _, r in df.head(max_rows).iterrows():
        mark = {OK: "  ", WARN: "! ", FAIL: "X "}.get(str(r.get("status")), "  ")
        info(mark
             + _cell(r, "recording", 33) + " "
             + _cell(r, "participant", 9) + " "
             + _cell(r, "analysis_channel", 9) + " "
             + _cell(r, "duration_h", 5, right=True) + "  "
             + _cell(r, "start_clock", 9) + " "
             + _cell(r, "scoring_file", 33) + " "
             + _cell(r, "scored_rows", 5, right=True) + " "
             + _cell(r, "scoring_covers_pct", 6, right=True, suffix="%"))
    if len(df) > max_rows:
        info(f"  ... and {len(df) - max_rows} more (see the CSV)")

    bad = df[df["status"].astype(str) != OK]
    if not bad.empty:
        info("")
        for _, r in bad.iterrows():
            tag = "FAILING" if str(r.get("status")) == FAIL else "warning"
            warn(f"{r.get('recording')} [{tag}]: {r.get('problems')}")
    return counts


def gate_batch(cfg: Config, input_files: Optional[Iterable[Path]] = None) -> pd.DataFrame:
    """Pairing check run automatically before a batch.

    Fast by design - it does NOT read the scoring contents, only confirms that every
    recording found exactly one scoring file it can own. With
    ``hypnogram.strict_pairing`` (default true) an unpaired recording aborts the batch
    before hours of processing rather than after.
    """
    source = str(cfg.get("hypnogram", "source", "auto")).lower()
    if source == "none":
        return pd.DataFrame()
    df = preflight(cfg, input_files, read_scoring=False)
    if df.empty:
        return df
    unpaired = df[(df["scoring_file"].astype(str) == "") & (df["status"].astype(str) == FAIL)]
    ambiguous = df[df.get("pairing_ambiguous", False) == True]  # noqa: E712

    if len(unpaired):
        names = ", ".join(unpaired["recording"].astype(str).head(8))
        msg = (f"{len(unpaired)} of {len(df)} recording(s) have no sleep-scoring file: "
               f"{names}{' ...' if len(unpaired) > 8 else ''}")
        if bool(cfg.get("hypnogram", "strict_pairing", True)):
            raise FileNotFoundError(
                msg + "\n\nRefusing to start a batch that would silently analyse them "
                      "unstaged. Options:\n"
                      "  * put the scoring files where the recordings are, or add their "
                      "folder to hypnogram.search_dirs;\n"
                      "  * add a `hypnogram` column to a manifest CSV;\n"
                      "  * set hypnogram.strict_pairing to false to process the paired "
                      "ones and skip the rest;\n"
                      "  * run `adrc-pipeline preflight` for the full per-file report.")
        warn(msg + " They will be analysed unstaged (strict_pairing is off).")
    if len(ambiguous):
        warn(f"{len(ambiguous)} recording(s) matched more than one possible scoring file. "
             "The most likely one was used - check the preflight report.")
    info(f"Scoring pairing: {len(df) - len(unpaired)}/{len(df)} recording(s) paired.")
    info("  (This gate checks pairing only, so it stays fast on a large folder. To also "
         "verify that each scoring file lines up in TIME with its recording, run "
         "`adrc-pipeline preflight` first.)")
    return df
