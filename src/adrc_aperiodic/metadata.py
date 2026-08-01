"""Figure out each recording's identity: participant, visit and night.

**Identity is a TRIPLE, not a pair.** The Knight ADRC sleep dataset nests four levels
deep — participant / visit / night / recording — and a few participants came back for a
second visit (SP064 A1+A2, SP180 A3+A4, SP262 A1+A2). Keying on
``(participant, night)`` alone would silently merge two different studies of the same
person, so every recording is identified by ``(participant, visit, night)``.

The naming in the raw folder is inconsistent — different technicians over several years —
so nothing is matched by exact string. The tokens carry the meaning:

===============  ================================  ==========================================
Token            Pattern                           Notes
===============  ================================  ==========================================
participant      ``SP\\d{3}`` anywhere in the PATH  100% reliable. Searched in the whole path,
                                                   not just the filename, because raw Persyst
                                                   exports carry no id in the filename.
night            ``N(\\d+)`` in the filename        ~97%; some lowercase ``n``, some run
                                                   together as ``SP###N3.edf``.
visit            ``V(\\d)`` in the filename,        The folder uses ``A#`` and the files use
                 else ``A#``/``V#`` from the        ``V#`` for the *same* visit; the filename
                 enclosing ``SP###_[AV]#`` folder   is treated as ground truth.
===============  ================================  ==========================================

Anything that cannot be parsed to a confident triple is **flagged, never dropped and
never guessed** — it lands in the preflight report with its full path so a human can
look at it.

The participant id is also the join key to the ADRC biomarker table
(``stats.participants_csv`` / ``cohort.adrc_table_csv``) via the sleep-ID crosswalk, so
getting it right matters twice.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from .config import Config
from .logging_utils import info, warn


@dataclass
class FileMetadata:
    """Everything we can say about a recording before analysing it."""
    path: str
    file_stem: str
    participant: str = ""
    visit: str = ""
    night: str = ""
    hypnogram_path: str = ""     # explicit scoring file from the manifest, if any
    subject_id: str = ""         # unique, file-safe label used for output naming
    flags: List[str] = field(default_factory=list)   # edge cases, never silent

    def as_dict(self) -> Dict[str, object]:
        d = asdict(self)
        d["flags"] = ";".join(self.flags)
        return d


def _first_group(m: "re.Match") -> str:
    """The first group that actually matched.

    The participant pattern is an alternation (``(SP\\d{3})|([A-Za-z]{2,6}\\d{2,6})``)
    so the winning branch may be group 1 or group 2; taking group 1 blindly would
    return None for every non-SP id.
    """
    for g in (m.groups() or ()):
        if g:
            return str(g).strip()
    return str(m.group(0)).strip()


def _search(text: str, pattern: Optional[str]) -> Optional[str]:
    if not pattern:
        return None
    m = re.search(pattern, text, flags=re.IGNORECASE)
    return _first_group(m) if m else None


def _all_matches(text: str, pattern: Optional[str]) -> List[str]:
    if not pattern:
        return []
    return [_first_group(m) for m in re.finditer(pattern, text, flags=re.IGNORECASE)]


def _format_participant(value: Optional[str], cfg: Config) -> str:
    if not value:
        return ""
    value = str(value).strip()
    prefix = str(cfg.get("metadata", "participant_prefix", "") or "")
    pad = int(cfg.get("metadata", "participant_zero_pad", 0) or 0)
    if value.isdigit() and pad > 0:
        value = f"{int(value):0{pad}d}"
    out = f"{prefix}{value}"
    return out.upper() if bool(cfg.get("metadata", "participant_upper", True)) else out


def _load_manifest(cfg: Config) -> Optional[pd.DataFrame]:
    manifest = cfg.get("metadata", "manifest", None)
    if not manifest:
        return None
    path = cfg.resolve_path(str(manifest))
    if not path.exists():
        warn(f"Manifest {path} not found; using filename parsing only.")
        return None
    df = pd.read_csv(path, dtype=str, comment="#").fillna("")
    df.columns = [c.strip().lower() for c in df.columns]
    if "file" not in df.columns:
        warn("Manifest has no 'file' column; ignoring it.")
        return None
    info(f"  Loaded manifest with {len(df)} row(s): {path.name}")
    return df


class MetadataResolver:
    """Resolves ``(participant, visit, night)`` for files, then applies a manifest."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.patterns = cfg.section("metadata").get("patterns", {}) or {}
        self.manifest = _load_manifest(cfg)
        self._used_ids: Dict[str, int] = {}

    def _manifest_row(self, path: Path) -> Dict[str, str]:
        if self.manifest is None:
            return {}
        stem, name = path.stem.lower(), path.name.lower()
        for _, row in self.manifest.iterrows():
            key = str(row.get("file", "")).strip().lower()
            if key and key in {stem, name, Path(key).stem.lower()}:
                return {k: str(v).strip() for k, v in row.items()
                        if k != "file" and str(v).strip()}
        return {}

    # -- the three tokens -----------------------------------------------------
    def _participant(self, path: Path, flags: List[str]) -> str:
        """Search the FILENAME first, then the rest of the path.

        A raw Persyst export (``20181129_091350_..._Export.edf``) carries no id in its
        own name but always sits inside an ``SP###_A#`` folder, so the path is the
        fallback rather than a failure.
        """
        pat = self.patterns.get("participant")
        found = _search(path.name, pat)
        if found:
            return _format_participant(found, self.cfg)
        found = _search(str(path.parent), pat)
        if found:
            flags.append("participant_from_folder")
            return _format_participant(found, self.cfg)
        return ""

    def _night(self, path: Path, flags: List[str]) -> str:
        """Night from the filename. Two night tokens is a known data-entry typo
        (``SP029_N2_N4.edf``) and is ambiguous, so it is flagged rather than resolved."""
        pat = self.patterns.get("night")
        hits = _all_matches(path.stem, pat)
        if len(hits) > 1:
            flags.append(f"night_ambiguous({'/'.join(hits)})")
            return str(hits[0]).lstrip("0") or hits[0]
        if hits:
            return str(hits[0]).lstrip("0") or hits[0]
        flags.append("night_missing")
        return ""

    def _visit(self, path: Path, flags: List[str]) -> str:
        """``V#`` from the filename is ground truth; the ``SP###_A#`` folder is the
        fallback. The folder says ``A#`` and the files say ``V#`` for the same visit,
        and they usually but not always agree numerically."""
        v = _search(path.stem, self.patterns.get("visit"))
        if v:
            return str(v).lstrip("0") or v
        v = _search(str(path.parent), self.patterns.get("visit_folder"))
        if v:
            flags.append("visit_from_folder")
            return str(v).lstrip("0") or v
        return ""

    # -- resolution -----------------------------------------------------------
    def resolve(self, path: str | Path) -> FileMetadata:
        path = Path(path)
        flags: List[str] = []

        participant = self._participant(path, flags)
        night = self._night(path, flags)
        visit = self._visit(path, flags)

        row = self._manifest_row(path)
        if row.get("participant"):
            participant = _format_participant(row["participant"], self.cfg)
            flags = [f for f in flags if f != "participant_from_folder"]
        if row.get("night"):
            night = row["night"]
            flags = [f for f in flags if not f.startswith(("night_missing", "night_ambiguous"))]
        if row.get("visit"):
            visit = row["visit"]
            flags = [f for f in flags if f != "visit_from_folder"]
        hypnogram_path = row.get("hypnogram", "")

        if not night:
            night = str(self.cfg.get("metadata", "default_night", "1") or "1")
        if not visit:
            visit = str(self.cfg.get("metadata", "default_visit", "1") or "1")
            if "visit_from_folder" not in flags:
                flags.append("visit_assumed")
        if not participant:
            participant = re.sub(r"[^A-Za-z0-9]+", "", path.stem).upper() or "UNKNOWN"
            flags.append("participant_unparsed")
            warn(f"Could not parse a participant id from {path.name!r} or its folder; "
                 f"using {participant!r}. This id is the join key to the biomarker "
                 "table - fix metadata.patterns.participant or add a manifest row.")

        subject_id = self._make_unique_id(path, participant, visit, night, flags)
        return FileMetadata(path=str(path), file_stem=path.stem, participant=participant,
                            visit=str(visit), night=str(night),
                            hypnogram_path=hypnogram_path, subject_id=subject_id,
                            flags=flags)

    def _make_unique_id(self, path: Path, participant: str, visit: str, night: str,
                        flags: List[str]) -> str:
        """``SP064_V1_N1``. The visit is always in the id: without it, a participant's
        two visits would collide and be silently treated as the same study."""
        parts = [p for p in [participant, (f"V{visit}" if visit else ""),
                             (f"N{night}" if night else "")] if p]
        base = "_".join(parts) if parts else path.stem
        base = re.sub(r"[^A-Za-z0-9_.-]+", "_", base).strip("_") or "recording"
        if base in self._used_ids:
            self._used_ids[base] += 1
            flags.append("duplicate_identity")
            warn(f"Two recordings resolved to the same identity {base!r} "
                 f"({path.name}). They are kept separate as {base}_{self._used_ids[base]}, "
                 "but check the filenames - this usually means a night or visit token is "
                 "wrong.")
            return f"{base}_{self._used_ids[base]}"
        self._used_ids[base] = 1
        return base
