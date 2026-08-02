"""Sleep-stage scoring: find it, read it, align it to the EEG, attach it.

This is the module that makes this a SLEEP pipeline rather than a generic EEG one,
and it is the one most likely to need attention on new data, so it is deliberately
loud: every decision it makes is logged and returned in a :class:`StageInfo` record
that lands in the QC report and the master CSV.

Two sources of stages:
  * **embedded** - the .edf's own annotations already carry stage labels;
  * **sidecar**  - a separate scoring file (the usual ADRC case) with one row per
    scored 30-second epoch: an epoch number, a stage label, and the CLOCK TIME of
    that epoch's start.

Alignment is the part that goes wrong silently. The scoring file speaks in clock
time ("22:41:30"), the EEG speaks in seconds since the recording began. We convert
using the EDF header's start time, unwrap the midnight crossing, and then *check
our work*: consecutive scored rows must land one epoch apart, and the scoring must
cover a sensible share of the recording. If either check fails you get a warning in
the log, in the QC report, and in an ``alignment_ok`` column - not a silently
mis-staged night.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import mne
import numpy as np
import pandas as pd

from .config import Config, NON_SLEEP_STAGES
from .io_edf import measurement_start_seconds, format_clock
from .logging_utils import step, info, warn

DAY_SEC = 24 * 3600.0


@dataclass
class StageInfo:
    """Everything we can say about how a night got its sleep stages."""
    source: str = "none"                 # "embedded" | "sidecar" | "none"
    path: str = ""                       # scoring file used, if any
    n_rows_read: int = 0
    n_epochs_attached: int = 0
    n_rows_outside_recording: int = 0
    n_rows_unparsed: int = 0
    median_step_sec: Optional[float] = None
    alignment_ok: bool = True
    coverage_pct: float = 0.0            # % of the recording covered by scored epochs
    first_epoch_clock: str = ""
    last_epoch_clock: str = ""
    stage_counts: Dict[str, int] = field(default_factory=dict)
    stage_minutes: Dict[str, float] = field(default_factory=dict)
    unknown_labels: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def flat_record(self) -> Dict[str, Any]:
        """Flatten to master-CSV columns (one row per recording)."""
        rec = {
            "hypnogram_source": self.source,
            "hypnogram_file": Path(self.path).name if self.path else "",
            "hypnogram_rows_read": self.n_rows_read,
            "hypnogram_epochs_attached": self.n_epochs_attached,
            "hypnogram_rows_outside_recording": self.n_rows_outside_recording,
            "hypnogram_rows_unparsed": self.n_rows_unparsed,
            "hypnogram_median_step_sec": self.median_step_sec if self.median_step_sec is not None else "",
            "hypnogram_alignment_ok": self.alignment_ok,
            "hypnogram_coverage_pct": round(self.coverage_pct, 2),
            "hypnogram_first_epoch_clock": self.first_epoch_clock,
            "hypnogram_last_epoch_clock": self.last_epoch_clock,
            "hypnogram_unknown_labels": ";".join(self.unknown_labels),
            "hypnogram_warnings": " | ".join(self.warnings),
        }
        for stage, minutes in sorted(self.stage_minutes.items()):
            rec[f"scored_minutes_{stage}"] = round(float(minutes), 2)
        return rec


# ---------------------------------------------------------------------------
# finding the scoring file
#
# This is where a hundreds-of-files run goes wrong quietly. Handing SP001_N2's scoring
# to SP001_N1 produces a completely plausible-looking result that is completely wrong,
# so the matcher below is deliberately paranoid: it indexes the candidate files once,
# assigns each candidate to the recording that OWNS it, and refuses to guess when two
# candidates are equally good.
# ---------------------------------------------------------------------------
SCORING_EXTS = {".xlsx", ".xls", ".csv", ".tsv", ".txt"}


def _norm(name: str) -> str:
    """Lower-case and strip ALL whitespace.

    Real epoch-report filenames sometimes carry a stray leading space before
    "EpochReport" (``SP064_V1_N1_ EpochReport.xlsx``). Normalising both the candidate
    and the pattern the same way means that file matches instead of silently going
    unpaired.
    """
    return re.sub(r"\s+", "", str(name)).lower()

# One index per set of search roots, shared across every recording in a batch. Without
# this, N recordings x M patterns x a recursive walk is minutes of pure directory I/O.
_INDEX_CACHE: Dict[tuple, List[Path]] = {}


@dataclass
class PairResult:
    """The outcome of looking for one recording's scoring file."""
    path: Optional[Path] = None
    note: str = ""
    candidates: List[Path] = field(default_factory=list)
    ambiguous: bool = False
    # True when the pairing rests on an assumption (e.g. the recording never said which
    # night it is, and only one scoring file existed). Paired, but worth a human's eye.
    assumed: bool = False

    def __bool__(self) -> bool:
        return self.path is not None


def _search_roots(edf_path: Path, cfg: Config) -> List[Path]:
    hyp = cfg.section("hypnogram")
    roots: List[Path] = [edf_path.parent]
    for d in (hyp.get("search_dirs") or []):
        roots.append(cfg.resolve_path(str(d)))
    if bool(hyp.get("search_input_root", True)):
        try:
            roots.append(cfg.input_dir)
        except Exception:
            pass
    seen, out = set(), []
    for r in roots:
        key = str(r)
        if key not in seen and r.exists():
            seen.add(key)
            out.append(r)
    return out


def _scoring_index(roots: Sequence[Path]) -> List[Path]:
    """Every plausible scoring file under the search roots, indexed once per batch."""
    key = tuple(sorted(str(r) for r in roots))
    cached = _INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    found: Dict[str, Path] = {}
    for root in roots:
        for p in root.rglob("*"):
            if (p.is_file() and not p.name.startswith(("~$", "."))
                    and p.suffix.lower() in SCORING_EXTS):
                found[str(p.resolve())] = p
    index = sorted(found.values(), key=lambda p: (len(p.parts), str(p)))
    _INDEX_CACHE[key] = index
    return index


def _recording_stems(roots: Sequence[Path], file_glob: str = "*.edf") -> List[str]:
    """Stems of every recording under the search roots, used for the ownership rule."""
    stems: set = set()
    for root in roots:
        for p in root.rglob(file_glob):
            if p.is_file() and p.suffix.lower() not in SCORING_EXTS:
                stems.add(p.stem)
    return sorted(stems, key=len, reverse=True)


def _owner_stem(candidate: Path, stems: Sequence[str]) -> Optional[str]:
    """Which recording does this scoring file belong to?

    The owner is the recording stem that is the LONGEST prefix of the candidate's name.
    ``SP001_N1_EpochReport.xlsx`` is owned by ``SP001_N1``, never by ``SP001`` or
    ``SP001_N2`` - which is exactly the confusion that would otherwise pair the wrong
    night's sleep scoring to a recording and produce silently wrong results.
    """
    name = candidate.stem.lower()
    for s in stems:                      # already sorted longest-first
        if name.startswith(s.lower()):
            return s
    return None


def find_hypnogram_file(edf_path: str | Path, participant: str, cfg: Config,
                        explicit: Optional[str] = None, night: str = "",
                        visit: str = "", night_known: bool = True) -> PairResult:
    """Locate the scoring file for one recording.

    Order of preference: an explicit path (from the manifest) wins; then each pattern in
    ``hypnogram.file_patterns``, tried against an index of every candidate file under the
    recording's own folder, ``hypnogram.search_dirs`` and the input root. Patterns may use
    ``{stem}`` and ``{participant}`` and may contain glob wildcards.

    Two guards make this safe on a folder of hundreds of nights:

    * **ownership** - a candidate whose name begins with a *different* recording's stem is
      rejected outright, so ``SP001_N2_EpochReport.xlsx`` can never be handed to
      ``SP001_N1``;
    * **ambiguity** - if a pattern matches two files that both plausibly belong to this
      recording, that is reported rather than resolved by sort order.
    """
    edf_path = Path(edf_path)
    stem = edf_path.stem

    if explicit:
        p = Path(str(explicit)).expanduser()
        if not p.is_absolute():
            p = cfg.resolve_path(str(explicit))
        if p.exists():
            return PairResult(path=p, note="from the manifest")
        return PairResult(note=f"manifest points at {p}, which does not exist")

    hyp = cfg.section("hypnogram")
    roots = _search_roots(edf_path, cfg)
    if not roots:
        return PairResult(note="no existing folder to search")
    index = _scoring_index(roots)
    stems = _recording_stems(roots, str(cfg.get("io", "file_glob", "*.edf") or "*.edf"))
    if stem not in stems:
        stems = sorted(set(stems) | {stem}, key=len, reverse=True)

    # Reject anything that demonstrably belongs to a different recording.
    owned = [p for p in index if (_owner_stem(p, stems) or stem) == stem]

    patterns = list(hyp.get("file_patterns") or [])
    if not night_known:
        # The night number is a GUESS (a Persyst export is named for its timestamp), so
        # any pattern containing {night} is searching for a night we invented. Left in,
        # it will happily match SP180_N1_EpochReport.xlsx for a recording that might be
        # night 2 - and produce a completely plausible, completely wrong result. Drop
        # those patterns and fall through to the explicit "only file for this
        # participant" rule below, which at least announces its assumption.
        patterns = [q for q in patterns if "{night}" not in str(q)]

    for pattern in patterns:
        filled = str(pattern).format(stem=stem, participant=participant or stem,
                                     night=night or "*", visit=visit or "*")
        matches = [p for p in owned if fnmatch(_norm(p.name), _norm(filled))]
        if not matches:
            continue
        if len(matches) == 1:
            return PairResult(path=matches[0], note=f"matched {pattern!r}")
        # Several candidates own by this recording. Prefer the shortest name (the least
        # decorated), but say so - a tie here is a naming problem worth knowing about.
        matches = sorted(matches, key=lambda p: (len(p.name), str(p)))
        return PairResult(path=matches[0], candidates=matches, ambiguous=True,
                          note=(f"{len(matches)} files matched {pattern!r}; used "
                                f"{matches[0].name}. Others: "
                                f"{', '.join(m.name for m in matches[1:4])}"))

    # ---- last resort: the recording never said which night it is ----------------
    # A raw Persyst export is named for its timestamp (20181129_091350_0001_Export.edf),
    # so the night can only be guessed - and every {night}-bearing pattern above will
    # have looked for the WRONG night. If this participant's folder contains exactly one
    # scoring file, pairing with it is the only sane reading, and far better than
    # dropping the recording. Two or more and we refuse to guess, because handing a
    # recording the wrong night's scoring is the single worst failure this module has.
    if (not night or not night_known) and participant:
        near = [p for p in owned
                if _norm(p.name).startswith(_norm(participant))
                and p.suffix.lower() in {".xlsx", ".xls", ".csv"}]
        if len(near) == 1:
            return PairResult(path=near[0], assumed=True,
                              note=(f"the recording filename carries no night, and "
                                    f"{near[0].name} is the ONLY scoring file for "
                                    f"{participant} - paired on that basis. Check it."))
        if len(near) > 1:
            return PairResult(candidates=near, ambiguous=True,
                              note=(f"the recording filename carries no night, and "
                                    f"{participant} has {len(near)} scoring files "
                                    f"({', '.join(p.name for p in near[:4])}). Refusing "
                                    "to guess which night this recording is - name the "
                                    "file, or pair it in a manifest CSV."))

    n_seen = len(index)
    n_owned = len(owned)
    return PairResult(note=(
        f"searched {len(roots)} folder tree(s) ({', '.join(str(r) for r in roots)}) and "
        f"found {n_seen} candidate file(s), {n_owned} of which could belong to "
        f"{stem!r}; none matched any of {hyp.get('file_patterns')}"))


def clear_pairing_cache() -> None:
    """Drop the cached scoring-file index (used by the tests and between batches)."""
    _INDEX_CACHE.clear()


# ---------------------------------------------------------------------------
# reading the scoring table
# ---------------------------------------------------------------------------
def _read_table(path: Path, header: Any) -> pd.DataFrame:
    hdr = 0 if header is True else None
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xls"}:
        return pd.read_excel(path, header=hdr)
    if suffix == ".tsv":
        return pd.read_csv(path, header=hdr, sep="\t")
    return pd.read_csv(path, header=hdr, sep=None, engine="python")


def _looks_like_header(df: pd.DataFrame, stage_col: int, time_col: int) -> bool:
    """True if row 0 looks like column NAMES rather than data."""
    if df.empty:
        return False
    row = df.iloc[0]
    stage_val = str(row.iloc[stage_col]).strip().lower() if stage_col < len(row) else ""
    time_val = str(row.iloc[time_col]).strip().lower() if time_col < len(row) else ""
    header_words = {"stage", "sleep stage", "sleepstage", "sleep_stage", "event",
                    "time", "clock", "clock time", "start time", "epoch", "epoch #"}
    if stage_val in header_words or time_val in header_words:
        return True
    # a header row's "time" cell won't parse as a time
    return (_time_of_day_seconds(row.iloc[time_col]) is None
            if time_col < len(row) else False) and not str(stage_val).isdigit()


def _time_of_day_seconds(value: Any) -> Optional[float]:
    """Parse a clock time into seconds since midnight.

    Accepts "HH:MM:SS", "H:MM", a datetime / time / pandas Timestamp, or an Excel
    time serial (a float in [0, 1) = fraction of a day, which is how Excel stores a
    bare time). Returns None if it cannot be parsed.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = float(value)
        if np.isnan(v):
            return None
        if 0.0 <= v < 1.0:                  # Excel time serial
            return v * DAY_SEC
        if 0.0 <= v < DAY_SEC:              # already seconds since midnight
            return v
        # Excel datetime serial (days since 1899-12-30): keep the time-of-day part
        if 1.0 <= v < 1e6:
            return (v - np.floor(v)) * DAY_SEC
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "nat", "none"}:
        return None
    ts = pd.to_datetime(text, errors="coerce")
    if pd.isna(ts):
        return None
    return ts.hour * 3600 + ts.minute * 60 + ts.second + ts.microsecond / 1e6


def _unwrap_clock(seconds: np.ndarray) -> np.ndarray:
    """Make a chronological series of times-of-day monotonically increasing.

    A night's scoring runs e.g. 21:58 -> 06:31, so the raw numbers fall off a cliff
    at midnight. Adding a day each time the series steps backwards turns it into a
    continuous timeline, which is what the alignment arithmetic needs.
    """
    out = np.array(seconds, dtype=float)
    finite = np.isfinite(out)
    last = None
    add = 0.0
    for i in range(len(out)):
        if not finite[i]:
            continue
        v = out[i] + add
        if last is not None and v < last - 1.0:
            add += DAY_SEC
            v = out[i] + add
        out[i] = v
        last = v
    return out


def read_scoring_table(path: Path, cfg: Config) -> Tuple[pd.Series, pd.Series, int]:
    """Return ``(stage_labels, clock_seconds, n_rows)`` from a scoring file."""
    hyp = cfg.section("hypnogram")
    cols = hyp.get("columns") or {}
    stage_col = int(cols.get("stage", 1))
    time_col = int(cols.get("time", 2))
    has_header = hyp.get("has_header", "auto")

    if has_header == "auto":
        probe = _read_table(path, header=False)
        if probe.shape[1] <= max(stage_col, time_col):
            raise ValueError(
                f"The scoring file {path.name} has {probe.shape[1]} column(s) but "
                f"hypnogram.columns expects at least {max(stage_col, time_col) + 1}. "
                "Set hypnogram.columns.stage / .time to the right 0-based indices.")
        header = _looks_like_header(probe, stage_col, time_col)
        df = probe.iloc[1:].reset_index(drop=True) if header else probe
        if header:
            info("  Detected a header row in the scoring file; skipping it.")
    else:
        df = _read_table(path, header=bool(has_header))

    if df.shape[1] <= max(stage_col, time_col):
        raise ValueError(
            f"The scoring file {path.name} has {df.shape[1]} column(s) but "
            f"hypnogram.columns expects at least {max(stage_col, time_col) + 1}.")

    # If the file DID have named columns, prefer a name match - it is more robust
    # than a position when a lab adds a column to the export.
    if not all(isinstance(c, int) for c in df.columns):
        lower = {str(c).strip().lower(): c for c in df.columns}
        for key in ("stage", "sleep stage", "sleepstage", "sleep_stage", "event"):
            if key in lower:
                stage_col = list(df.columns).index(lower[key])
                break
        for key in ("time", "clock", "clock time", "clocktime", "start time", "starttime"):
            if key in lower:
                time_col = list(df.columns).index(lower[key])
                break

    stages = df.iloc[:, stage_col]
    times = df.iloc[:, time_col]
    return stages, times, len(df)


# ---------------------------------------------------------------------------
# attaching stages to the recording
# ---------------------------------------------------------------------------
def _canonical_series(cfg: Config, labels) -> Tuple[List[str], List[str]]:
    """Map raw labels to canonical stages; also report labels we didn't recognise."""
    canon = [cfg.canonical_stage(v) for v in labels]
    known = set(cfg.stage_aliases.values()) | NON_SLEEP_STAGES
    unknown = sorted({c for c in canon if c not in known})
    return canon, unknown


def _summarise(canon: List[str], epoch_sec: float) -> Tuple[Dict[str, int], Dict[str, float]]:
    counts: Dict[str, int] = {}
    for c in canon:
        counts[c] = counts.get(c, 0) + 1
    minutes = {k: v * epoch_sec / 60.0 for k, v in counts.items()}
    return counts, minutes


def embedded_stages_present(raw: mne.io.BaseRaw, cfg: Config) -> bool:
    """True if the EDF's own annotations already look like sleep-stage scoring."""
    if not len(raw.annotations):
        return False
    canon = {cfg.canonical_stage(d) for d in raw.annotations.description}
    sleepish = canon & {"W", "N1", "N2", "N3", "R"}
    return len(sleepish) >= 2


def attach_stages(raw: mne.io.BaseRaw, cfg: Config, edf_path: str | Path,
                  participant: str = "", explicit_path: Optional[str] = None,
                  night: str = "", visit: str = "", night_known: bool = True
                  ) -> Tuple[mne.io.BaseRaw, StageInfo]:
    """Attach canonical sleep stages to ``raw`` as MNE annotations.

    Returns ``(raw, StageInfo)``. ``StageInfo.source == "none"`` means the recording
    will be analysed as one unstaged block of fixed-length windows.

    ``night_known=False`` says the night number was *assumed* rather than read from the
    filename - true for raw Persyst exports, which are named for their timestamp. In
    that case every ``{night}``-bearing search pattern is looking for a night we made
    up, so the matcher is allowed to fall back to "this participant's only scoring
    file" and flags the pairing as assumed.
    """
    step("STEP 1b: Attach sleep stages")
    hyp = cfg.section("hypnogram")
    source = str(hyp.get("source", "auto")).lower()
    epoch_sec = float(hyp.get("epoch_sec", 30.0))
    st = StageInfo()

    if source == "none":
        info("  hypnogram.source = none -> the whole night will be analysed unstaged.")
        return raw, st

    # ---------------- embedded ----------------
    if source in {"embedded", "auto"} and embedded_stages_present(raw, cfg):
        canon, unknown = _canonical_series(cfg, raw.annotations.description)
        durations = np.asarray(raw.annotations.duration, dtype=float)
        if not np.any(durations > 0):
            durations = np.full(len(canon), epoch_sec)
        onsets = np.asarray(raw.annotations.onset, dtype=float)
        raw.set_annotations(mne.Annotations(onset=onsets, duration=durations,
                                            description=canon,
                                            orig_time=raw.annotations.orig_time),
                            verbose=False)
        counts, minutes = _summarise(canon, epoch_sec)
        rec_len = float(raw.times[-1]) if len(raw.times) else 0.0
        st = StageInfo(source="embedded", path=str(edf_path), n_rows_read=len(canon),
                       n_epochs_attached=len(canon), stage_counts=counts,
                       stage_minutes=minutes, unknown_labels=unknown,
                       coverage_pct=(100.0 * float(durations.sum()) / rec_len) if rec_len else 0.0)
        info(f"  Using stage labels embedded in the EDF ({len(canon)} scored epochs).")
        _log_stage_table(st)
        return raw, st

    if source == "embedded":
        st.warnings.append("hypnogram.source=embedded but the EDF has no stage labels.")
        warn(st.warnings[-1] + " Analysing the night unstaged.")
        return raw, st

    # ---------------- sidecar ----------------
    pair = find_hypnogram_file(edf_path, participant, cfg, explicit=explicit_path,
                               night=night, visit=visit, night_known=night_known)
    if not pair:
        msg = (f"No sleep-scoring file found for {Path(edf_path).name} ({pair.note}).")
        if source == "sidecar":
            raise FileNotFoundError(
                msg + "\nEither put the scoring file beside the recording, add its folder "
                      "to hypnogram.search_dirs, add a `hypnogram` column to your manifest, "
                      "or set hypnogram.source to 'none' to analyse the night unstaged.\n"
                      "Run `adrc-pipeline preflight --input-dir ...` to see the pairing for "
                      "every recording at once.")
        st.warnings.append(msg)
        warn(msg + " Analysing the night unstaged.")
        return raw, st
    path = pair.path
    if pair.ambiguous:
        st.warnings.append(f"Ambiguous scoring match: {pair.note}")
        warn(f"More than one scoring file could belong to {Path(edf_path).name}: "
             f"{pair.note}. Rename them or use a manifest so the pairing is unambiguous.")

    info(f"  Scoring file: {path}  ({pair.note})")
    stages_raw, times_raw, n_rows = read_scoring_table(path, cfg)
    st.source, st.path, st.n_rows_read = "sidecar", str(path), n_rows
    info(f"  Rows (scored epochs): {n_rows}")

    canon, unknown = _canonical_series(cfg, stages_raw)
    st.unknown_labels = unknown
    if unknown:
        st.warnings.append(f"Unrecognised stage label(s): {unknown}")
        warn(f"Unrecognised stage label(s) {unknown} - they are kept as-is. Add them to "
             "hypnogram.stage_aliases so they map onto W/N1/N2/N3/R.")

    # -- clock time -> seconds from the start of the recording --
    parsed = [_time_of_day_seconds(t) for t in times_raw]
    tod = np.array([np.nan if v is None else float(v) for v in parsed], dtype=float)
    st.n_rows_unparsed = int(np.sum(~np.isfinite(tod)))
    rec_start = measurement_start_seconds(raw)
    rec_len = float(raw.times[-1]) if len(raw.times) else 0.0

    if np.all(~np.isfinite(tod)) or rec_start is None:
        reason = ("no clock times could be parsed from the scoring file"
                  if np.all(~np.isfinite(tod)) else
                  "the EDF header has no recording start time")
        st.warnings.append(f"Fell back to contiguous alignment because {reason}.")
        warn(f"{reason.capitalize()} - assuming the scoring starts at t=0 and its rows are "
             "contiguous. VERIFY this before trusting the stage assignments.")
        onsets = np.arange(n_rows, dtype=float) * epoch_sec
    else:
        unwrapped = _unwrap_clock(tod)
        onsets = unwrapped - float(rec_start)
        # a whole-night offset of -1 day happens when scoring starts before midnight
        # and the recording clock was read as the following day (or vice versa)
        finite = np.isfinite(onsets)
        if finite.any() and np.nanmedian(onsets[finite]) < -0.5 * DAY_SEC:
            onsets = onsets + DAY_SEC
        elif finite.any() and onsets[np.argmax(finite)] < -epoch_sec:
            onsets = onsets + DAY_SEC
        info(f"  Recording start (clock): {format_clock(rec_start)}")
        info(f"  First scored epoch     : {format_clock(tod[np.argmax(np.isfinite(tod))])} "
             f"-> {onsets[np.argmax(np.isfinite(tod))] / 60.0:+.1f} min into the recording")

    # -- alignment sanity checks --
    good = np.isfinite(onsets)
    if good.sum() > 2:
        steps = np.diff(np.sort(onsets[good]))
        steps = steps[np.isfinite(steps) & (steps > 0)]
        if len(steps):
            st.median_step_sec = round(float(np.median(steps)), 3)
            tol = float(hyp.get("alignment_tolerance_sec", 1.0))
            if abs(st.median_step_sec - epoch_sec) > tol:
                st.alignment_ok = False
                st.warnings.append(
                    f"Scored epochs are {st.median_step_sec:.1f} s apart, not the expected "
                    f"{epoch_sec:.0f} s.")
                warn(st.warnings[-1] + " Check the time column and hypnogram.epoch_sec - "
                     "the whole night's staging depends on this.")

    inside = good & (onsets >= -epoch_sec / 2.0) & (onsets < rec_len)
    st.n_rows_outside_recording = int(np.sum(good & ~inside))
    if st.n_rows_outside_recording:
        info(f"  {st.n_rows_outside_recording} scored row(s) fall outside the recording "
             "and were skipped (normal when scoring starts before the EEG does).")
    if inside.sum() == 0:
        st.alignment_ok = False
        st.warnings.append("No scored epoch landed inside the recording.")
        raise ValueError(
            f"None of the {n_rows} scored epochs in {path.name} line up with this "
            f"recording ({rec_len / 3600:.1f} h starting {format_clock(rec_start)}).\n"
            "Most likely: the scoring file belongs to a different night, the time column "
            "is not column index "
            f"{cfg.section('hypnogram').get('columns', {}).get('time', 2)}, or "
            "hypnogram.epoch_sec is wrong.")

    onsets_in = np.clip(onsets[inside], 0.0, max(rec_len - 1e-3, 0.0))
    canon_in = [c for c, keep in zip(canon, inside) if keep]
    durations = np.minimum(epoch_sec, rec_len - onsets_in)

    stage_ann = mne.Annotations(onset=onsets_in, duration=durations,
                                description=canon_in,
                                orig_time=raw.annotations.orig_time)
    raw.set_annotations(stage_ann, verbose=False)

    st.n_epochs_attached = len(canon_in)
    st.stage_counts, st.stage_minutes = _summarise(canon_in, epoch_sec)
    st.coverage_pct = 100.0 * float(durations.sum()) / rec_len if rec_len else 0.0
    if rec_start is not None and np.isfinite(tod).any():
        st.first_epoch_clock = format_clock(rec_start + float(onsets_in[0]))
        st.last_epoch_clock = format_clock(rec_start + float(onsets_in[-1]))
    if st.coverage_pct < 50.0:
        st.alignment_ok = False
        st.warnings.append(f"Scoring covers only {st.coverage_pct:.0f}% of the recording.")
        warn(st.warnings[-1] + " Expect a full night's scoring to cover most of it.")

    _log_stage_table(st)
    return raw, st


def _log_stage_table(st: StageInfo) -> None:
    if not st.stage_counts:
        return
    info(f"\n  Scored stages attached ({st.n_epochs_attached} epochs, "
         f"{st.coverage_pct:.0f}% of the recording):")
    order = ["W", "N1", "N2", "N3", "R"]
    keys = [k for k in order if k in st.stage_counts] + \
           [k for k in sorted(st.stage_counts) if k not in order]
    for k in keys:
        info(f"    {k:<10} {st.stage_counts[k]:>5} epochs   "
             f"{st.stage_minutes[k]:>7.1f} min")


def stages_available(raw: mne.io.BaseRaw, cfg: Config, min_epochs: int = 1) -> List[str]:
    """Canonical stages present in ``raw`` that we are configured to analyse.

    Returned in the configured display order so every figure and table across the
    whole cohort lists stages the same way.
    """
    if not len(raw.annotations):
        return []
    counts: Dict[str, int] = {}
    for d in raw.annotations.description:
        s = str(d).upper()
        if s.startswith("BAD"):
            continue
        counts[s] = counts.get(s, 0) + 1
    wanted = cfg.stages_to_analyze
    present = [s for s, n in counts.items()
               if n >= min_epochs and s not in NON_SLEEP_STAGES
               and (wanted is None or s in wanted)]
    order = [str(s).upper() for s in (cfg.get("stats", "stage_order", []) or [])]
    return sorted(present, key=lambda s: (order.index(s) if s in order else 99, s))
