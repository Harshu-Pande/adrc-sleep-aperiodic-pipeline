"""Link an EEG recording to an ADRC participant.

**The mapping between the EEG filenames and the ADRC ids is not yet known.** That is
not a reason to wait: it is a reason to make the mapping a *setting* rather than an
assumption. Everything in this module is driven by ``linkage.strategy`` in the config,
so when the answer arrives it is a one-line edit and a re-run — no code changes, no
re-analysis of what the pipeline "meant" by an id.

The chain, at its longest, is three links:

    EEG filename          e.g. "SP001_N1.edf"
      -> eeg_code         the participant part parsed from the filename ("SP001")
      -> sleep id         the sleep-study id used in sleep_IDs.csv (dem_sid, 1-432)
      -> mapid            the 5-digit ADRC id every clinical/imaging table is keyed on

``sleep_IDs.csv`` is the bridge for the second link and holds ``dem_sid``,
``redcap_event_name`` and ``mapid``, one row per sleep VISIT. In the export we have it
is a clean 1:1 crosswalk: no dem_sid maps to two mapids and no mapid to two dem_sids.

Strategies, all of which the explorer (``adrc-pipeline link``) can test against your
real filenames so you can *see* which one is right instead of assuming:

``direct_mapid``   the code already IS the ADRC mapid (e.g. "95136")
``sleep_id``       strip non-digits and read the remainder as dem_sid ("SP001" -> 1)
``sleep_id_padded``  same, but compare as zero-padded text (handles "001" vs 1)
``strip_prefix``   remove a configured prefix, then use the rest as the mapid
``crosswalk``      a user-supplied CSV mapping eeg_code -> mapid directly
``none``           no linkage; the biomarker join is skipped

None of them is the default *guess*: the default is ``auto``, which tries each in turn
and uses the first that matches a decent share of your recordings — and says so, loudly,
every run.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd

from .config import Config
from .logging_utils import info, warn

STRATEGIES = ("auto", "direct_mapid", "sleep_id", "sleep_id_padded", "strip_prefix",
              "crosswalk", "none")


@dataclass
class LinkResult:
    """The outcome of linking one cohort of recordings to ADRC ids."""
    strategy: str = "none"
    mapping: Dict[str, str] = field(default_factory=dict)      # eeg_code -> mapid
    sleep_id: Dict[str, str] = field(default_factory=dict)     # eeg_code -> dem_sid
    matched: List[str] = field(default_factory=list)
    unmatched: List[str] = field(default_factory=list)
    note: str = ""
    warnings: List[str] = field(default_factory=list)

    @property
    def match_rate(self) -> float:
        total = len(self.matched) + len(self.unmatched)
        return 100.0 * len(self.matched) / total if total else 0.0

    def __bool__(self) -> bool:
        return len(self.matched) > 0


# ---------------------------------------------------------------------------
# reading the crosswalk
# ---------------------------------------------------------------------------
def load_sleep_ids(path: str | Path, cfg: Optional[Config] = None) -> pd.DataFrame:
    """Read sleep_IDs.csv into ``dem_sid | event | mapid`` (all as trimmed strings).

    The ADRC exports carry a UTF-8 byte-order mark, which turns the first header into
    ``\\ufeffdem_sid`` and silently breaks a column lookup - hence ``utf-8-sig``.
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Sleep-ID crosswalk not found: {path}")
    df = pd.read_csv(path, dtype=str, encoding="utf-8-sig").fillna("")
    df.columns = [str(c).strip().lstrip("﻿") for c in df.columns]

    cols = (cfg.section("linkage").get("sleep_id_columns") if cfg else None) or {}
    sid_col = cols.get("sleep_id", "dem_sid")
    map_col = cols.get("mapid", "mapid")
    ev_col = cols.get("event", "redcap_event_name")
    missing = [c for c in (sid_col, map_col) if c not in df.columns]
    if missing:
        raise ValueError(
            f"{path.name} has no column(s) {missing}. Found: {list(df.columns)}.\n"
            "Set linkage.sleep_id_columns in config.yaml to the right names.")

    out = pd.DataFrame({
        "sleep_id": df[sid_col].astype(str).str.strip(),
        "mapid": df[map_col].astype(str).str.strip(),
        "event": (df[ev_col].astype(str).str.strip() if ev_col in df.columns else ""),
    })
    return out[(out["sleep_id"] != "") & (out["mapid"] != "")].reset_index(drop=True)


def read_crosswalk(path: str | Path) -> pd.DataFrame:
    """Read the EEG-to-participant crosswalk, as a CSV **or** an Excel workbook.

    Whoever produces this file is a researcher with a spreadsheet, not a programmer with
    a CSV writer, so .xlsx is the likely format and refusing it would mean a manual
    export step every time the mapping is revised. Column names are lower-cased and
    stripped here so the caller can match on them case-insensitively.
    """
    path = Path(path)
    if path.suffix.lower() in {".xlsx", ".xlsm", ".xls"}:
        cw = pd.read_excel(path, dtype=str).fillna("")
    else:
        cw = pd.read_csv(path, dtype=str, encoding="utf-8-sig").fillna("")
    cw.columns = [str(c).strip().lstrip("\ufeff").strip().lower().replace(" ", "_")
                  for c in cw.columns]
    return cw


def _pick(df: pd.DataFrame, names: Sequence[str]) -> Optional[str]:
    """First column in ``names`` that the crosswalk actually has."""
    return next((n for n in names if n in df.columns), None)


def _cw_key(value: str) -> str:
    """Normalise one side of the crosswalk so the two sides can meet.

    The column may hold a bare code ("SP064"), a filename ("SP064_V1_N1.edf"), or a path.
    All of them should find the participant, so this reduces each to the participant-ish
    part: basename, no extension, upper case, and if it starts with an SP### code that
    code alone. Without this, a mentor's file listing full filenames would match nothing
    and the failure would look like "your ids are wrong" rather than "wrong shape".
    """
    v = str(value).strip().replace("\\", "/").split("/")[-1]
    v = re.sub(r"\.(edf|xlsx|xls|csv)$", "", v, flags=re.I).strip().upper()
    m = re.match(r"^(SP[0-9]{3,4})", v)
    return m.group(1) if m else v


def crosswalk_maps(sleep: pd.DataFrame) -> Tuple[Dict[str, str], Dict[str, str], List[str]]:
    """``(sleep_id -> mapid, mapid -> sleep_id, warnings)`` with 1:1 verified.

    A one-to-many crosswalk is not a nuisance, it is a data problem: it means a sleep
    study could be attributed to the wrong person. It is reported rather than resolved.
    """
    warnings: List[str] = []
    s2m: Dict[str, set] = {}
    m2s: Dict[str, set] = {}
    for _, r in sleep.iterrows():
        s2m.setdefault(r["sleep_id"], set()).add(r["mapid"])
        m2s.setdefault(r["mapid"], set()).add(r["sleep_id"])
    bad_s = {k: v for k, v in s2m.items() if len(v) > 1}
    bad_m = {k: v for k, v in m2s.items() if len(v) > 1}
    if bad_s:
        warnings.append(f"{len(bad_s)} sleep id(s) map to more than one ADRC id - the "
                        "crosswalk is not 1:1, so those recordings cannot be attributed "
                        "to a participant with confidence.")
    if bad_m:
        warnings.append(f"{len(bad_m)} ADRC id(s) map to more than one sleep id.")
    return ({k: sorted(v)[0] for k, v in s2m.items()},
            {k: sorted(v)[0] for k, v in m2s.items()}, warnings)


# ---------------------------------------------------------------------------
# the strategies
# ---------------------------------------------------------------------------
def _digits(code: str) -> str:
    return re.sub(r"\D", "", str(code))


def _apply_strategy(codes: Sequence[str], strategy: str, sleep: Optional[pd.DataFrame],
                    cfg: Config) -> LinkResult:
    lk = cfg.section("linkage")
    res = LinkResult(strategy=strategy)
    codes = [str(c).strip() for c in codes if str(c).strip()]

    if strategy == "none":
        res.unmatched = list(codes)
        res.note = "linkage disabled (linkage.strategy = none)"
        return res

    if strategy == "crosswalk":
        path = lk.get("crosswalk_csv")
        if not path:
            res.unmatched = list(codes)
            res.note = "no linkage.crosswalk_csv configured"
            return res
        p = cfg.resolve_path(str(path))
        if not p.exists():
            res.unmatched = list(codes)
            res.note = f"crosswalk file not found: {p}"
            return res
        try:
            cw = read_crosswalk(p)
        except Exception as exc:
            res.unmatched = list(codes)
            res.note = f"could not read {p.name}: {exc}"
            return res

        code_col = _pick(cw, ("eeg_code", "participant", "eeg_id", "code", "subject",
                              "sp", "sp_id", "spid", "eeg", "filename", "file",
                              "edf", "edf_file", "recording"))
        map_col = _pick(cw, ("mapid", "map_id", "adrc_id", "adrcid", "id"))
        sid_col = _pick(cw, ("sleep_id", "dem_sid", "demsid", "sleepid", "sid"))
        if not code_col or not (map_col or sid_col):
            res.unmatched = list(codes)
            res.note = (
                f"{p.name} needs one column naming the EEG (eeg_code / participant / "
                f"filename) and one naming the participant (mapid, or sleep_id / "
                f"dem_sid). Found: {list(cw.columns)}")
            return res

        # A sleep_id column is chained through sleep_IDs.csv to reach the ADRC mapid,
        # because "SP064 is sleep study 64" is the natural thing for a sleep researcher
        # to write down, and it is one hop short of what the biomarker tables are keyed on.
        s2m: Dict[str, str] = {}
        if sid_col and not map_col:
            if sleep is None:
                res.unmatched = list(codes)
                res.note = (f"{p.name} gives sleep ids, which need sleep_IDs.csv to reach "
                            "the ADRC ids. Point linkage.sleep_ids_csv (or the ADRC "
                            "folder) at it.")
                return res
            s2m, _, warns = crosswalk_maps(sleep)
            res.warnings.extend(warns)

        table: Dict[str, str] = {}
        sid_of: Dict[str, str] = {}
        unresolved_sids: List[str] = []
        for _, r in cw.iterrows():
            key = _cw_key(str(r[code_col]))
            if not key:
                continue
            sid = str(r[sid_col]).strip() if sid_col else ""
            mapid = str(r[map_col]).strip() if map_col else ""
            if not mapid and sid:
                mapid = s2m.get(sid, s2m.get(sid.lstrip("0"), ""))
                if not mapid:
                    unresolved_sids.append(sid)
            if mapid:
                table[key] = mapid
                if sid:
                    sid_of[key] = sid
        if unresolved_sids:
            res.warnings.append(
                f"{len(unresolved_sids)} sleep id(s) in {p.name} are not in "
                f"sleep_IDs.csv (e.g. {', '.join(sorted(set(unresolved_sids))[:5])})")

        for c in codes:
            m = table.get(_cw_key(c))
            (res.matched if m else res.unmatched).append(c)
            if m:
                res.mapping[c] = m
                if _cw_key(c) in sid_of:
                    res.sleep_id[c] = sid_of[_cw_key(c)]
        res.note = (f"explicit crosswalk from {p.name} "
                    f"({code_col} -> {sid_col or map_col})")
        return res

    if strategy == "direct_mapid":
        known = set(sleep["mapid"]) if sleep is not None else set()
        for c in codes:
            cand = _digits(c) or c
            if not known or cand in known:
                res.matched.append(c)
                res.mapping[c] = cand
            else:
                res.unmatched.append(c)
        res.note = "the EEG code is itself the ADRC mapid"
        return res

    if strategy == "strip_prefix":
        prefix = str(lk.get("prefix", "") or "")
        known = set(sleep["mapid"]) if sleep is not None else set()
        for c in codes:
            cand = c[len(prefix):] if prefix and c.upper().startswith(prefix.upper()) else c
            cand = cand.strip()
            if not known or cand in known:
                res.matched.append(c)
                res.mapping[c] = cand
            else:
                res.unmatched.append(c)
        res.note = f"strip the prefix {prefix!r}, then treat the rest as the mapid"
        return res

    if strategy in {"sleep_id", "sleep_id_padded"}:
        if sleep is None:
            res.unmatched = list(codes)
            res.note = "needs sleep_IDs.csv (set linkage.sleep_ids_csv)"
            return res
        s2m, _, warns = crosswalk_maps(sleep)
        res.warnings.extend(warns)
        if strategy == "sleep_id":
            # compare numerically, so "SP001" -> 1 matches dem_sid "1"
            lookup = {}
            for k, v in s2m.items():
                d = _digits(k)
                if d:
                    lookup[str(int(d))] = v
            for c in codes:
                d = _digits(c)
                m = lookup.get(str(int(d))) if d else None
                (res.matched if m else res.unmatched).append(c)
                if m:
                    res.mapping[c] = m
                    res.sleep_id[c] = str(int(d))
            res.note = "digits of the EEG code = dem_sid in sleep_IDs.csv (compared as numbers)"
        else:
            width = int(lk.get("sleep_id_zero_pad", 3) or 3)
            lookup = {}
            for k, v in s2m.items():
                d = _digits(k)
                if d:
                    lookup[d.zfill(width)] = v
            for c in codes:
                d = _digits(c)
                m = lookup.get(d.zfill(width)) if d else None
                (res.matched if m else res.unmatched).append(c)
                if m:
                    res.mapping[c] = m
                    res.sleep_id[c] = d.zfill(width)
            res.note = (f"digits of the EEG code = dem_sid, compared as text zero-padded "
                        f"to {width}")
        return res

    res.unmatched = list(codes)
    res.note = f"unknown strategy {strategy!r}"
    return res


# ---------------------------------------------------------------------------
# the public entry points
# ---------------------------------------------------------------------------
def _find_sleep_ids(cfg: Config):
    """Locate sleep_IDs.csv, accepting a file, a folder, or nothing at all.

    Three places are tried, in order, so the user does not have to configure the same
    file twice: ``linkage.sleep_ids_csv`` as a file; that path as a folder containing
    sleep_IDs.csv; and finally the ADRC participant folder, since the crosswalk ships
    inside the same export as the rest of the participant data.
    """
    from pathlib import Path

    candidates = []
    raw = cfg.section("linkage").get("sleep_ids_csv")
    if raw:
        candidates.append(cfg.resolve_path(str(raw)))
    adrc = cfg.get("cohort", "adrc_table_csv")
    if adrc:
        candidates.append(cfg.resolve_path(str(adrc)))

    for c in candidates:
        if c.is_file():
            return c
        folder = c if c.is_dir() else c.parent
        if folder.is_dir():
            for entry in sorted(folder.iterdir()):
                if entry.is_file() and entry.name.lower() == "sleep_ids.csv":
                    return entry
    return None


def resolve_linkage(codes: Sequence[str], cfg: Config,
                    quiet: bool = False) -> LinkResult:
    """Map EEG participant codes to ADRC mapids using the configured strategy.

    With ``linkage.strategy: auto`` every strategy is tried and the best match rate
    wins - but the choice is always reported, because a linkage the pipeline *guessed*
    is exactly the kind of thing that should never be silent.
    """
    lk = cfg.section("linkage")
    strategy = str(lk.get("strategy", "auto")).lower()
    if strategy not in STRATEGIES:
        raise ValueError(f"linkage.strategy must be one of {STRATEGIES}, got {strategy!r}")

    sleep = None
    p = _find_sleep_ids(cfg)
    if p is not None:
        sleep = load_sleep_ids(p, cfg)
    elif not quiet and lk.get("sleep_ids_csv"):
        warn(f"linkage.sleep_ids_csv points at {lk['sleep_ids_csv']}, which does not "
             "exist (or holds no sleep_IDs.csv).")

    if strategy != "auto":
        res = _apply_strategy(codes, strategy, sleep, cfg)
    else:
        candidates = [s for s in ("crosswalk", "sleep_id", "sleep_id_padded",
                                  "direct_mapid", "strip_prefix")]
        tried = [_apply_strategy(codes, s, sleep, cfg) for s in candidates]
        tried.sort(key=lambda r: (-len(r.matched), r.strategy))
        res = tried[0]
        min_rate = float(lk.get("auto_min_match_pct", 60.0))
        if res.match_rate < min_rate:
            best = ", ".join(f"{t.strategy} {t.match_rate:.0f}%" for t in tried[:4])
            res.warnings.append(
                f"No linkage strategy matched at least {min_rate:.0f}% of recordings "
                f"(best: {best}). The biomarker join will cover only the matched ones.")
        res.note = f"auto-selected: {res.note}"

    if not quiet:
        _log(res, len(codes))
    return res


def _log(res: LinkResult, n_codes: int) -> None:
    info(f"\nParticipant linkage: strategy '{res.strategy}' - {res.note}")
    info(f"  Matched {len(res.matched)}/{n_codes} EEG participant code(s) to an ADRC id "
         f"({res.match_rate:.0f}%).")
    for w in res.warnings:
        warn(w)
    if res.unmatched:
        show = ", ".join(res.unmatched[:10])
        warn(f"{len(res.unmatched)} code(s) did not link and will be dropped from the "
             f"biomarker analyses: {show}{' ...' if len(res.unmatched) > 10 else ''}. "
             "Run `adrc-pipeline link` to see which strategy fits your filenames.")


def explore_linkage(codes: Sequence[str], cfg: Config) -> pd.DataFrame:
    """Try EVERY strategy and report how well each one fits. Returns a table.

    This is the tool for the situation where nobody has yet told you how the EEG files
    map onto the ADRC ids: point it at your recordings and the crosswalk, and it shows
    you which scheme actually works rather than asking you to guess.
    """
    lk = cfg.section("linkage")
    p = _find_sleep_ids(cfg)
    sleep = load_sleep_ids(p, cfg) if p is not None else None
    rows = []
    for strategy in ("crosswalk", "sleep_id", "sleep_id_padded", "direct_mapid",
                     "strip_prefix"):
        res = _apply_strategy(codes, strategy, sleep, cfg)
        rows.append(dict(
            strategy=strategy,
            matched=len(res.matched),
            total=len(codes),
            match_pct=round(res.match_rate, 1),
            distinct_mapids=len(set(res.mapping.values())),
            collisions=len(res.mapping) - len(set(res.mapping.values())),
            example=("; ".join(f"{k} -> {v}" for k, v in list(res.mapping.items())[:2])
                     or "-"),
            note=res.note,
        ))
    df = pd.DataFrame(rows).sort_values("matched", ascending=False).reset_index(drop=True)
    return df
