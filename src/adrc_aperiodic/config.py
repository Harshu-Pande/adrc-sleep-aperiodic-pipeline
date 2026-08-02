"""Configuration: load the single config.yaml into a typed, validated object.

Every setting the pipeline uses lives in ``config/config.yaml`` and is loaded here
into a :class:`Config` dataclass. Nothing in the codebase reads a global constant;
functions receive ``cfg`` (or the specific values they need) explicitly. That is
what makes the pipeline portable and easy to reason about: one file to edit, one
object threaded through the code.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml


# ---------------------------------------------------------------------------
# Defaults live here as well as in config.yaml, so the pipeline still runs with
# a partial (or missing) config file - any key you omit falls back to these.
# ---------------------------------------------------------------------------
DEFAULTS: Dict[str, Any] = {
    "io": {
        "input_dir": "data",
        "recursive": True,
        "file_glob": "*.edf",
        "output_dir": "outputs",
    },
    "metadata": {
        "patterns": {
            # SP### is 100% reliable per the dataset's extraction guide. Searched in
            # the filename first, then the enclosing path (raw Persyst exports carry
            # no id in their own name).
            "participant": r"\b(SP[0-9]{3})\b|([A-Za-z]{2,6}[0-9]{2,6})",
            # N1..N6, case-insensitive, with or without a separator (SP###N3.edf).
            "night": r"[_\- ]?N(?:IGHT)?[_\- ]?([0-9]+)",
            # V# in the filename is ground truth for the visit.
            "visit": r"[_\- ]V(?:ISIT)?[_\- ]?([0-9]+)",
            # ...else the enclosing SP###_A#/SP###_V# folder.
            "visit_folder": r"SP[0-9]{3}[_\- ]?[AV]([0-9]+)",
        },
        "participant_upper": True,
        "participant_prefix": "",
        "participant_zero_pad": 0,
        "default_night": "1",
        "default_visit": "1",
        "manifest": None,
    },
    "edf": {
        "channel": None,
        "channel_preference": ["C3", "C4", "C3-A2", "C4-A1", "F3", "F4", "O1", "O2",
                               "EEG", "FZ", "CZ", "PZ"],
        "non_eeg_keywords": ["ECG", "EKG", "EOG", "EMG", "CHIN", "LEG", "SNORE", "FLOW",
                             "THOR", "ABDO", "SPO2", "SAO2", "PULSE", "POS", "POSITION",
                             "LIGHT", "PLETH", "PRES", "CPAP", "THERM", "CANNULA", "SUM",
                             "RATE", "STAT", "MARKER"],
        "unit_rescale": None,
    },
    "hypnogram": {
        "source": "auto",
        # Every spelling observed in the real folder. Matching is case-insensitive and
        # whitespace is normalised first, so a leading space in "_ EpochReport.xlsx"
        # and variants like _Epoch_Report / _EpochReports / _EPOCHREPORTS all hit.
        "file_patterns": ["{stem}_EpochReport.xlsx", "{stem}_EpochReport.xls",
                          "{stem}_EpochReports.xlsx", "{stem}_Epoch_Report.xlsx",
                          "{stem}_Epoch_Reports.xlsx", "{stem}_EpochReport*.xls*",
                          "{stem}.xlsx", "{stem}.csv",
                          "{stem}_excel.xlsx", "{stem}_stages.xlsx",
                          "{stem}_hypnogram.csv",
                          "{stem}*.xlsx", "{stem}*.xls", "{stem}*.csv",
                          # participant+night without the visit token - the documented
                          # fallback when the strict triple misses (~9 of 242 files)
                          "{participant}*N{night}*.xls*",
                          "{participant}*N{night}*.csv"],
        "search_dirs": [],
        "search_input_root": True,
        "strict_pairing": True,
        "epoch_sec": 30.0,
        "columns": {"stage": 1, "time": 2, "epoch_number": 0},
        "has_header": "auto",
        "stage_aliases": {
            "w": "W", "wake": "W", "0": "W",
            "n1": "N1", "s1": "N1", "1": "N1",
            "n2": "N2", "s2": "N2", "2": "N2",
            "n3": "N3", "s3": "N3", "s4": "N3", "sws": "N3", "3": "N3", "4": "N3",
            "r": "R", "rem": "R", "5": "R",
            "unscored": "UNSCORED", "?": "UNSCORED", "": "UNSCORED",
            "movement": "MOVEMENT", "m": "MOVEMENT", "mt": "MOVEMENT",
            "l": "LIGHTS", "lights": "LIGHTS", "lighton": "LIGHTS",
            "lightson": "LIGHTS", "lightsoff": "LIGHTS", "lo": "LIGHTS",
        },
        "stages_to_analyze": ["W", "N1", "N2", "N3", "R"],
        "min_clean_epochs": 10,
        "alignment_tolerance_sec": 1.0,
    },
    "crop": {"start_sec": None, "stop_sec": None, "expected_duration_min": None},
    "filter": {"high_pass_hz": 0.3, "notch_freq_hz": 60.0, "low_pass_hz": None},
    "epoch": {"length_sec": 30.0, "overlap_sec": 0.0},
    "artifacts": {
        "amplitude_threshold_uv": 200.0,
        "gradient_threshold_uv_per_ms": 10.0,
        "flat_threshold_uv": 1.0,
        "variance_zscore_threshold": 3.0,
        "muscle_zscore_threshold": 3.0,
        "muscle_hf_hz": 30.0,
        "zscore_within_stage": True,
    },
    "raw_annotation": {
        "enabled": True,
        "window_sec": 2.0,
        "step_sec": 1.0,
        "amplitude_threshold_uv": None,
        "flat_threshold_uv": None,
        "muscle_zscore_threshold": 3.0,
        "muscle_hf_hz": 30.0,
        "muscle_max_hz": 50.0,
        "pad_sec": 0.25,
        "max_bad_fraction": 0.5,
    },
    "fooof": {
        "freq_range": [1, 40],
        "secondary_freq_range": [15, 50],
        "aperiodic_mode": "fixed",
        "peak_width_limits": [1.0, 12.0],
        "max_n_peaks": 6,
        "min_peak_height": 0.0,
        "peak_threshold": 2.0,
        "welch_window_sec": 4.0,
        "min_r_squared": 0.90,
    },
    "analysis": {
        "all_stages": True,
        "night_sweep": True,
        "sweep_block_min": 15.0,
        "sweep_min_blocks": 2,
        "thirds_of_night": True,
        "dose_test": True,
        "dose_minutes": [5, 10, 15, 30, 60],
        "dose_sampling": "both",
        "reliability_analysis": True,
        "reliability_step_min": 2.0,
        "reliability_max_points": 25,
        "stabilization_tolerance": 0.02,
        "dose_stage": "N2",
    },
    "performance": {"n_jobs": "auto", "max_workers": 3, "resample_hz": 128.0},
    "linkage": {
        "strategy": "auto",
        "sleep_ids_csv": None,
        "sleep_id_columns": {"sleep_id": "dem_sid", "mapid": "mapid",
                             "event": "redcap_event_name"},
        "sleep_id_zero_pad": 3,
        "prefix": "SP",
        "crosswalk_csv": None,
        "auto_min_match_pct": 60.0,
    },
    "cohort": {
        "adrc_table_csv": None,
        "id_column": "ID",
        "visit_date_column": "mri_date",
        "match": "nearest",
        "match_window_years": 2.0,
        "require_within_window": True,
        "date_formats": ["%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%m/%d/%y"],
    },
    "preflight": {
        # Recordings shorter than this are flagged. Set to 0 when rehearsing on a
        # deliberately short synthetic dump, so the report shows real problems only.
        "min_expected_hours": 1.0,
    },
    "trajectory": {
        "enabled": True,
        # PRIMARY: the directional predictions from Ranasinghe et al. 2025, expressed
        # in THIS pipeline's units. expect_exponent "-" means the exponent should go
        # DOWN as the marker goes up (flatter slope = more excitable).
        "markers": [
            {"column": "z_pib", "label": "Amyloid (PiB)", "expect_exponent": "-"},
            {"column": "z_tau", "label": "Tau (flortaucipir)", "expect_exponent": "-"},
            {"column": "FDG", "label": "FDG metabolism (lower = more hypometabolic)",
             "expect_exponent": "+"},
            {"column": "MMSE", "label": "MMSE (lower = worse)", "expect_exponent": "+"},
            {"column": "PACC", "label": "PACC cognition (lower = worse)",
             "expect_exponent": "+"},
            {"column": "cdrglob", "label": "CDR global (higher = worse)",
             "expect_exponent": "-"},
        ],
        "group_comparison": {"enabled": True, "column": "cdr_bin"},
        "cognition_quartiles": {"enabled": True, "column": "MMSE"},
        # EXPLORATORY: the biphasic question, on the ordered disease-STAGE axis.
        "biphasic": {"enabled": True},
        "clinical_stage": {
            "enabled": True,
            "amyloid_column": "z_pib",
            "amyloid_positive_z": 1.0,
            "cdr_column": "cdrglob",
            "labels": ["CN amyloid-", "Preclinical (CN amyloid+)", "MCI (CDR 0.5)",
                       "Dementia (CDR 1+)"],
        },
        "covariates": ["visitage", "SEX", "EDUC"],
        "min_n": 20,
        "bootstrap_n": 1000,
        "correction": "holm",
    },
    "stats": {
        "enabled": True,
        "primary_stage": "N2",
        "stage_order": ["W", "N1", "N2", "N3", "R"],
        "compare_stages": ["N2", "N3", "R"],
        "min_clean_minutes": 5.0,
        "participants_csv": None,
        "participant_id_column": "participant",
        "biomarker_columns": None,
        "group_columns": None,
        "multiple_comparison_correction": "holm",
        "reliability_split_half_target": 0.90,
        "reliability_icc_target": 0.75,
        "reliability_min_n": 5,
    },
}

# Stages that are never analysed even if they appear in the scoring file.
#
# LIGHTS is here because ADRC Epoch Report exports mark epochs that fall OUTSIDE the
# lights-off to lights-on window with "L" - i.e. before the participant went to bed and
# after they got up. Those epochs are deliberately NOT SCORED by the technician, so they
# carry no stage information at all, and they bracket the recording at both ends. They are
# counted and shown in the stage table but never fitted. If "L" means something else in
# your lab, remap it in hypnogram.stage_aliases.
NON_SLEEP_STAGES = {"UNSCORED", "MOVEMENT", "LIGHTS", "ARTIFACT", "NOTSCORED", "NAN", ""}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge ``override`` onto a copy of ``base`` (override wins)."""
    out = copy.deepcopy(base)
    for key, val in (override or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = val
    return out


@dataclass
class Config:
    """Typed view over the merged configuration.

    Sub-sections are kept as plain dicts (``io``, ``artifacts`` ...) so new keys in
    config.yaml never break loading, while convenience accessors expose the values
    the pipeline uses most. Access anything with
    ``cfg.get("artifacts", "amplitude_threshold_uv")``.
    """

    data: Dict[str, Any] = field(default_factory=lambda: copy.deepcopy(DEFAULTS))
    config_path: Optional[str] = None
    project_root: Optional[str] = None

    # -- construction --------------------------------------------------------
    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]], config_path: Optional[str] = None,
                  project_root: Optional[str] = None) -> "Config":
        merged = _deep_merge(DEFAULTS, raw or {})
        cfg = cls(data=merged, config_path=config_path, project_root=project_root)
        cfg.validate()
        return cfg

    @classmethod
    def from_yaml(cls, path: str | Path) -> "Config":
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"Config file not found: {path}")
        with open(path, "r") as fh:
            raw = yaml.safe_load(fh) or {}
        # project_root = the folder that contains config/ (so relative io paths
        # resolve the same no matter which directory you launch from).
        root = path.parent.parent if path.parent.name == "config" else path.parent
        return cls.from_dict(raw, config_path=str(path), project_root=str(root))

    # -- access helpers ------------------------------------------------------
    def get(self, section: str, key: str, default: Any = None) -> Any:
        sec = self.data.get(section, {})
        return sec.get(key, default) if isinstance(sec, dict) else default

    def section(self, name: str) -> Dict[str, Any]:
        return self.data.get(name, {})

    def resolve_path(self, path_str: str) -> Path:
        """Resolve a possibly-relative path against the project root."""
        p = Path(str(path_str)).expanduser()
        if p.is_absolute():
            return p
        base = Path(self.project_root) if self.project_root else Path.cwd()
        return (base / p).resolve()

    @property
    def input_dir(self) -> Path:
        return self.resolve_path(self.get("io", "input_dir", "data"))

    @property
    def output_dir(self) -> Path:
        return self.resolve_path(self.get("io", "output_dir", "outputs"))

    @property
    def fooof_settings(self) -> Dict[str, Any]:
        f = self.section("fooof")
        return dict(
            peak_width_limits=tuple(f.get("peak_width_limits", [1.0, 12.0])),
            max_n_peaks=int(f.get("max_n_peaks", 6)),
            min_peak_height=float(f.get("min_peak_height", 0.0)),
            peak_threshold=float(f.get("peak_threshold", 2.0)),
            aperiodic_mode=str(f.get("aperiodic_mode", "fixed")),
        )

    @property
    def stages_to_analyze(self) -> Optional[List[str]]:
        s = self.get("hypnogram", "stages_to_analyze", None)
        if s is None:
            return None
        return [str(x).strip().upper() for x in s]

    @property
    def stage_aliases(self) -> Dict[str, str]:
        raw = self.section("hypnogram").get("stage_aliases") or {}
        return {str(k).strip().lower().replace(" ", ""): str(v).strip().upper()
                for k, v in raw.items()}

    def canonical_stage(self, label: Any) -> str:
        """Map a raw scorer label onto the canonical stage name (W/N1/N2/N3/R/...).

        An unrecognised label is NOT thrown away - it is returned upper-cased with
        spaces removed, so it shows up in the stage table and in the "unrecognised
        labels" warning as exactly the key you would add to ``stage_aliases``.
        """
        key = str(label).strip().lower().replace(" ", "")
        if key in {"", "nan", "none"}:
            return "UNSCORED"
        return self.stage_aliases.get(key, key.upper())

    # -- validation ----------------------------------------------------------
    def validate(self) -> None:
        h = self.section("hypnogram")
        if str(h.get("source")) not in {"auto", "sidecar", "embedded", "none"}:
            raise ValueError("hypnogram.source must be auto/sidecar/embedded/none.")
        if float(h.get("epoch_sec", 30.0)) <= 0:
            raise ValueError("hypnogram.epoch_sec must be > 0.")
        f = self.section("fooof")
        fr = f.get("freq_range", [1, 40])
        if not (isinstance(fr, (list, tuple)) and len(fr) == 2 and fr[0] < fr[1]):
            raise ValueError("fooof.freq_range must be [low, high] with low < high.")
        sr = f.get("secondary_freq_range")
        if sr is not None and not (isinstance(sr, (list, tuple)) and len(sr) == 2 and sr[0] < sr[1]):
            raise ValueError("fooof.secondary_freq_range must be null or [low, high].")
        if str(f.get("aperiodic_mode")) not in {"fixed", "knee"}:
            raise ValueError("fooof.aperiodic_mode must be 'fixed' or 'knee'.")
        if float(self.get("epoch", "overlap_sec", 0.0)) >= float(self.get("epoch", "length_sec", 30.0)):
            raise ValueError("epoch.overlap_sec must be smaller than epoch.length_sec.")
        an = self.section("analysis")
        if str(an.get("dose_sampling")) not in {"first", "spread", "both"}:
            raise ValueError("analysis.dose_sampling must be 'first', 'spread', or 'both'.")
        if float(an.get("sweep_block_min", 15.0)) <= 0:
            raise ValueError("analysis.sweep_block_min must be > 0.")
        corr = self.get("stats", "multiple_comparison_correction", "holm")
        if corr is not None and str(corr).lower() not in {"holm", "fdr", "none"}:
            raise ValueError("stats.multiple_comparison_correction must be holm/fdr/null.")
        from_strategies = ("auto", "direct_mapid", "sleep_id", "sleep_id_padded",
                           "strip_prefix", "crosswalk", "none")
        if str(self.get("linkage", "strategy", "auto")).lower() not in from_strategies:
            raise ValueError(f"linkage.strategy must be one of {from_strategies}.")
        if str(self.get("cohort", "match", "nearest")) not in {"nearest", "baseline",
                                                               "first_available"}:
            raise ValueError("cohort.match must be nearest/baseline/first_available.")
        rs = self.get("performance", "resample_hz", None)
        if rs is not None and float(rs) <= 2 * float(fr[1]):
            raise ValueError(
                f"performance.resample_hz ({rs}) must be more than twice the top of "
                f"fooof.freq_range ({fr[1]} Hz), or the fit band is above Nyquist.")

    def as_dict(self) -> Dict[str, Any]:
        return copy.deepcopy(self.data)


def default_config_path() -> Path:
    """Path to the config.yaml shipped in the repo (config/config.yaml)."""
    return Path(__file__).resolve().parent.parent.parent / "config" / "config.yaml"


def load_config(path: Optional[str | Path] = None) -> Config:
    """Load config from ``path``, or the repo's default config/config.yaml."""
    if path is None:
        p = default_config_path()
        if p.exists():
            return Config.from_yaml(p)
        return Config.from_dict({}, project_root=str(Path.cwd()))
    return Config.from_yaml(path)
