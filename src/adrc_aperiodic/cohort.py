"""Join the ADRC participant table to the aperiodic results.

The participant characteristics come from the **adrceeg R package**, which merges the
raw ADRC exports (amyloid PET, FDG, tau, MRI, demographics, APOE, CDR, brain-age-gap,
PACC cognition) into one longitudinal table — ``ADRC_eeg.csv``, one row per *imaging
visit*. That stays in R: it is your mentor's pipeline, it changes rarely, and there is
no reason for this repo to have a second opinion about it.

This module does the three things that R table cannot do on its own:

1. **Link** each EEG recording to an ADRC participant (see ``linkage.py`` — the mapping
   is a configurable strategy, because it is not yet known).
2. **Choose which imaging visit** goes with each sleep night. The ADRC table is
   longitudinal and the sleep study happened on one particular date, so the two have to
   be matched in time. The default takes the imaging visit nearest the recording date,
   within a window, and records the gap — the same logic the R pipeline already uses to
   attach CDR and PACC to an MRI.
3. **Emit the analysis table**: one row per (night × sleep stage) with the exponent and
   every participant variable beside it, ready for the trajectory analyses.

Because the sleep date comes from the **EDF header**, no extra file is needed to do the
date matching — the recording knows when it happened.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from .config import Config
from .linkage import LinkResult, resolve_linkage
from .logging_utils import banner, info, warn

# Columns the ADRC table carries that are identifiers or bookkeeping, not variables.
_NON_VARIABLE = {"ID", "mapid", "mri_date", "visit", "visit_num", "max_visit", "count",
                 "dates", "year", "datediff", "cdr_date", "BIRTH"}


def _parse_dates(series: pd.Series, formats: Sequence[str]) -> pd.Series:
    """Parse a date column that may be in any of several formats.

    ADRC exports mix ISO, US M/D/YYYY and 2-digit-year dates, and a plain
    ``to_datetime`` silently produces NaT for the ones it doesn't like — which would
    then quietly drop those visits from every date match.
    """
    s = series.astype(str).str.strip()
    out = pd.to_datetime(s, errors="coerce", format="ISO8601")
    for fmt in formats:
        missing = out.isna() & s.ne("") & s.str.lower().ne("nan")
        if not missing.any():
            break
        out.loc[missing] = pd.to_datetime(s[missing], errors="coerce", format=fmt)
    missing = out.isna() & s.ne("") & s.str.lower().ne("nan")
    if missing.any():
        out.loc[missing] = pd.to_datetime(s[missing], errors="coerce")
    return out


def load_adrc_table(cfg: Config) -> Optional[pd.DataFrame]:
    """Read the participant table, from EITHER source, without being told which.

    ``cohort.adrc_table_csv`` may point at:

    * the combined ``ADRC_eeg.csv`` that the adrceeg R package writes, or
    * a **folder** of the raw ADRC exports (pib.csv, b4_cdr.csv, demographics.csv, …),
      in which case the merge is done here in Python and missing exports degrade the
      table rather than failing it.

    Accepting both matters because the R package is the mentor's workflow and the source
    of truth for the science, but requiring R to be installed and run before every
    pipeline run would make the GUI useless to anyone who just wants to press Run.
    """
    path = cfg.get("cohort", "adrc_table_csv")
    if not path:
        return None
    p = cfg.resolve_path(str(path))
    if not p.exists():
        warn(f"cohort.adrc_table_csv points at {p}, which does not exist. The biomarker "
             "join will be skipped.")
        return None

    if p.is_dir():
        from .adrc_raw import build_adrc_from_raw, looks_like_raw_folder
        if not looks_like_raw_folder(str(p)):
            warn(f"{p} is a folder, but none of the expected ADRC exports "
                 "(pib.csv, b4_cdr.csv, demographics.csv, …) are in it. The participant "
                 "join will be skipped.")
            return None
        df, _rep = build_adrc_from_raw(str(p))
        if df.empty:
            return None
        # the raw builder already emits the R package's column names
        df = df.astype(object).where(df.notna(), None)
        df = pd.DataFrame(df)
        df["mapid"] = df["ID"].astype(str).str.strip()
        df["visit_date"] = pd.to_datetime(df.get("mri_date"), errors="coerce")
        for c in df.columns:
            if c in _NON_VARIABLE or c in {"mapid", "visit_date"}:
                continue
            conv = pd.to_numeric(df[c], errors="coerce")
            if conv.notna().sum() >= 0.6 * df[c].astype(str).str.strip().ne("").sum():
                df[c] = conv
        info(f"  ADRC cohort table: {len(df)} imaging visit row(s) for "
             f"{df['mapid'].nunique()} participant(s), built from the raw exports in "
             f"{p.name}/")
        return df

    df = pd.read_csv(p, dtype=str, encoding="utf-8-sig", low_memory=False)
    df.columns = [str(c).strip().lstrip("﻿") for c in df.columns]

    id_col = str(cfg.get("cohort", "id_column", "ID"))
    if id_col not in df.columns:
        raise ValueError(f"{p.name} has no {id_col!r} column (found: {list(df.columns)[:12]} ...). "
                         "Set cohort.id_column to the ADRC participant id column.")
    df["mapid"] = df[id_col].astype(str).str.strip()

    date_col = str(cfg.get("cohort", "visit_date_column", "mri_date"))
    if date_col in df.columns:
        df["visit_date"] = _parse_dates(df[date_col],
                                        cfg.get("cohort", "date_formats", []) or [])
    else:
        df["visit_date"] = pd.NaT
        warn(f"{p.name} has no {date_col!r} column, so imaging visits cannot be "
             "date-matched to the sleep nights; falling back to the baseline visit.")

    # Everything that isn't an id or bookkeeping is a candidate participant variable.
    for c in df.columns:
        if c in _NON_VARIABLE or c in {"mapid", "visit_date"}:
            continue
        converted = pd.to_numeric(df[c], errors="coerce")
        if converted.notna().sum() >= 0.6 * df[c].astype(str).str.strip().ne("").sum():
            df[c] = converted

    info(f"  ADRC cohort table: {len(df)} imaging visit row(s) for "
         f"{df['mapid'].nunique()} participant(s) from {p.name}")
    return df


def _sleep_dates(master: pd.DataFrame) -> pd.Series:
    """The recording date of each night, taken from the EDF header."""
    if "recording_start_date" in master.columns:
        return pd.to_datetime(master["recording_start_date"], errors="coerce")
    return pd.Series(pd.NaT, index=master.index)


def match_visits(master: pd.DataFrame, adrc: pd.DataFrame, link: LinkResult,
                 cfg: Config) -> pd.DataFrame:
    """Attach ONE imaging visit to each sleep night.

    ``cohort.match``:
      * ``nearest``          - the imaging visit closest in time to the sleep night
        (the default, and the only one that respects that both are dated events);
      * ``baseline``         - the participant's earliest visit;
      * ``first_available``  - the earliest visit that has any biomarker at all.

    Returns one row per night with the participant variables attached, plus
    ``visit_gap_years`` so a reader can see how far apart the two actually were.
    """
    match_mode = str(cfg.get("cohort", "match", "nearest"))
    window = float(cfg.get("cohort", "match_window_years", 2.0))
    require_window = bool(cfg.get("cohort", "require_within_window", True))

    sleep_date = _sleep_dates(master)
    rows: List[Dict[str, Any]] = []
    n_no_link = n_no_visit = n_outside = 0

    for i, rec in master.iterrows():
        code = str(rec.get("participant", "")).strip()
        mapid = link.mapping.get(code)
        base = dict(subject_id=rec.get("subject_id", ""), participant=code,
                    night=rec.get("night", ""), mapid=mapid or "",
                    sleep_id=link.sleep_id.get(code, ""))
        if not mapid:
            n_no_link += 1
            continue
        visits = adrc[adrc["mapid"] == mapid]
        if visits.empty:
            n_no_visit += 1
            continue

        sd = sleep_date.iloc[i] if i < len(sleep_date) else pd.NaT
        chosen = None
        gap = np.nan
        if match_mode == "nearest" and pd.notna(sd) and visits["visit_date"].notna().any():
            v = visits[visits["visit_date"].notna()].copy()
            v["gap"] = (v["visit_date"] - sd).abs().dt.total_seconds() / (365.25 * 24 * 3600)
            v = v.sort_values("gap")
            chosen = v.iloc[0]
            gap = float(chosen["gap"])
        elif match_mode == "first_available":
            v = visits.copy()
            v["_n"] = v.notna().sum(axis=1)
            chosen = v.sort_values(["_n", "visit_date"], ascending=[False, True]).iloc[0]
        else:
            v = visits.sort_values("visit_date", na_position="last")
            chosen = v.iloc[0]
        if pd.notna(chosen.get("visit_date")) and pd.notna(sd) and np.isnan(gap):
            gap = abs((chosen["visit_date"] - sd).total_seconds()) / (365.25 * 24 * 3600)

        if require_window and match_mode == "nearest" and not np.isnan(gap) and gap > window:
            n_outside += 1
            continue

        row = dict(base)
        row["visit_gap_years"] = round(gap, 3) if not np.isnan(gap) else ""
        row["sleep_date"] = sd.date().isoformat() if pd.notna(sd) else ""
        row["visit_date"] = (chosen["visit_date"].date().isoformat()
                             if pd.notna(chosen.get("visit_date")) else "")
        for c, val in chosen.items():
            if c in {"mapid", "visit_date", "gap", "_n"}:
                continue
            row[c] = val
        rows.append(row)

    out = pd.DataFrame(rows)
    info(f"  Matched {len(out)}/{len(master)} night(s) to an imaging visit "
         f"(mode: {match_mode}).")
    if n_no_link:
        info(f"    {n_no_link} night(s) had no ADRC id (see the linkage report).")
    if n_no_visit:
        info(f"    {n_no_visit} night(s) linked to an ADRC id with no row in the cohort "
             "table - that participant has no imaging visit that passed the R pipeline's "
             "CDR-window filter.")
    if n_outside:
        warn(f"{n_outside} night(s) had no imaging visit within {window:g} years and were "
             "dropped. Raise cohort.match_window_years, or set "
             "cohort.require_within_window to false to keep them with the gap recorded.")
    if len(out) and "visit_gap_years" in out:
        gaps = pd.to_numeric(out["visit_gap_years"], errors="coerce").dropna()
        if len(gaps):
            info(f"    Sleep-to-imaging gap: median {gaps.median():.2f} y, "
                 f"max {gaps.max():.2f} y")
    return out


def build_analysis_table(master: pd.DataFrame, long_stage: pd.DataFrame,
                         cfg: Config) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """The analysis-ready table: one row per (night × sleep stage) with everything.

    ``long_stage`` is the tidy exponent table from ``reporting.stats.long_stage_table``
    (one row per night × stage). This attaches the linked participant variables to it.
    """
    banner("PARTICIPANT CHARACTERISTICS & BIOMARKER LINKAGE")
    meta: Dict[str, Any] = dict(linked=False, note="")

    adrc = load_adrc_table(cfg)
    if adrc is None:
        meta["note"] = ("no ADRC cohort table configured - set cohort.adrc_table_csv to "
                        "the ADRC_eeg.csv written by the adrceeg R package")
        info(f"  Skipped: {meta['note']}.")
        return pd.DataFrame(), meta

    codes = sorted({str(c).strip() for c in master.get("participant", []) if str(c).strip()})
    link = resolve_linkage(codes, cfg)
    meta["strategy"] = link.strategy
    meta["match_rate"] = round(link.match_rate, 1)
    meta["unmatched_codes"] = link.unmatched
    meta["linkage_note"] = link.note
    if not link:
        meta["note"] = ("no EEG participant code could be linked to an ADRC id - run "
                        "`adrc-pipeline link` to find the right linkage.strategy")
        warn(meta["note"])
        return pd.DataFrame(), meta

    per_night = match_visits(master, adrc, link, cfg)
    if per_night.empty:
        meta["note"] = "no night could be matched to an imaging visit"
        warn(meta["note"])
        return pd.DataFrame(), meta

    if long_stage is None or long_stage.empty:
        meta["note"] = "no per-stage exponents to attach"
        return pd.DataFrame(), meta

    joined = long_stage.merge(per_night, on="subject_id", how="inner",
                              suffixes=("", "_adrc"))
    meta["linked"] = True
    meta["n_rows"] = int(len(joined))
    meta["n_participants"] = int(joined["mapid"].nunique()) if "mapid" in joined else 0
    meta["n_nights"] = int(joined["subject_id"].nunique())
    info(f"  Analysis table: {len(joined)} row(s) = "
         f"{meta['n_nights']} night(s) x sleep stage, {meta['n_participants']} participant(s).")
    return joined, meta


def participant_variables(df: pd.DataFrame, exclude: Sequence[str] = ()) -> List[str]:
    """Numeric participant variables available for analysis, in a stable order."""
    skip = set(_NON_VARIABLE) | set(exclude) | {
        "exponent", "offset", "r_squared", "alt_exponent", "clean_minutes",
        "pct_epochs_kept", "drift_per_hour", "drift_p", "early_exponent",
        "middle_exponent", "late_exponent", "visit_gap_years", "sleep_id"}
    out = []
    for c in df.columns:
        if c in skip or not pd.api.types.is_numeric_dtype(df[c]):
            continue
        if df[c].notna().sum() >= 3 and df[c].nunique(dropna=True) > 1:
            out.append(c)
    return out
