"""Generate a synthetic ADRC-style sleep cohort - overnight .edf files plus matching
sleep-scoring spreadsheets - with a KNOWN aperiodic exponent per sleep stage.

Why this exists:

* it lets anyone try the pipeline end-to-end **without touching patient data**;
* the tests use it to assert that the pipeline recovers the exponent it was given,
  which is the safety net for any change to the spectral code;
* it produces a scoring file in the same awkward shape as the real ADRC export
  (three unlabelled columns, clock times, a night that crosses midnight), so the
  hypnogram alignment code is exercised for real.

Run it directly to write a demo cohort:

    python examples/generate_synthetic_data.py            # -> ./data
    python examples/generate_synthetic_data.py --out /tmp/demo --participants 4
"""
from __future__ import annotations

import argparse
import struct
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

# Ground-truth exponents per stage. The ordering (N3 steepest, wake flattest) is the
# direction reported in the sleep-aperiodic literature; the exact values are made up.
STAGE_EXPONENTS: Dict[str, float] = {"W": 0.9, "N1": 1.1, "N2": 1.4, "N3": 1.8, "R": 1.2,
                                     # not sleep stages - the pipeline must exclude these
                                     "L": 0.7, "M": 0.5}
# Rough per-stage amplitude in uV (N3 slow waves are big, REM is not; lights-on setup and
# movement time are large and messy, which is exactly why they must not be analysed).
STAGE_AMPLITUDE_UV: Dict[str, float] = {"W": 25.0, "N1": 30.0, "N2": 45.0, "N3": 70.0,
                                        "R": 28.0, "L": 55.0, "M": 130.0}
# Oscillatory peaks FOOOF should find as PEAKS rather than absorb into the slope.
# Peaks are kept a little above the bottom of the fit band: FOOOF cannot separate a
# peak sitting exactly on the edge of its fit range from the aperiodic component, which
# would make the "known" exponent unrecoverable by construction rather than by any fault
# of the pipeline.
STAGE_PEAKS: Dict[str, List[Tuple[float, float]]] = {
    "W": [(10.0, 1.0)],                       # posterior alpha
    "N1": [(7.0, 0.4)],                       # theta
    "N2": [(13.5, 1.2), (2.5, 0.6)],          # spindles + slow waves
    "N3": [(2.0, 1.4)],                       # slow-wave activity
    "R": [(6.5, 0.6)],                        # sawtooth-ish theta
    "L": [(10.0, 0.8)],                       # eyes-open alpha during setup
    "M": [],                                  # movement: broadband, no peak
}
DEFAULT_CHANNEL = "C3-A2"


# ---------------------------------------------------------------------------
# signal generation
# ---------------------------------------------------------------------------
def pink_noise(n: int, sfreq: float, exponent: float, rng: np.random.Generator) -> np.ndarray:
    """A zero-mean signal whose power spectrum follows 1/f**exponent."""
    freqs = np.fft.rfftfreq(n, d=1.0 / sfreq)
    spectrum = (rng.standard_normal(len(freqs)) + 1j * rng.standard_normal(len(freqs)))
    scale = np.ones_like(freqs)
    nz = freqs > 0
    # power ~ f^-exponent  =>  amplitude ~ f^-(exponent/2)
    scale[nz] = freqs[nz] ** (-exponent / 2.0)
    scale[~nz] = 0.0
    x = np.fft.irfft(spectrum * scale, n=n)
    sd = float(np.std(x))
    return x / sd if sd > 0 else x


def add_peak(x: np.ndarray, sfreq: float, freq: float, amplitude: float,
             rng: np.random.Generator) -> np.ndarray:
    """Add a narrowband oscillation with a wandering phase (so it is a peak, not a line)."""
    n = len(x)
    t = np.arange(n) / sfreq
    phase = np.cumsum(rng.standard_normal(n)) * 0.02
    envelope = 0.6 + 0.4 * np.abs(np.sin(2 * np.pi * t / 12.0))
    return x + amplitude * envelope * np.sin(2 * np.pi * freq * t + phase)


def make_stage_series(n: int, sfreq: float, stage: str, rng: np.random.Generator,
                      exponent_offsets: Optional[Dict[str, float]] = None) -> np.ndarray:
    """A full-length signal with the spectral character of one sleep stage, in uV.

    ``exponent_offsets`` shifts a stage's exponent for THIS participant. That is what
    lets a synthetic cohort carry a known relationship between a biomarker and the
    exponent - so the trajectory analysis can be tested against an answer we planted,
    rather than against whatever the noise happens to look like.
    """
    exp = STAGE_EXPONENTS.get(stage, 1.2) + float((exponent_offsets or {}).get(stage, 0.0))
    x = pink_noise(n, sfreq, max(0.05, exp), rng)
    for freq, amp in STAGE_PEAKS.get(stage, []):
        x = add_peak(x, sfreq, freq, amp, rng)
    x = x - float(np.mean(x))
    sd = float(np.std(x))
    if sd > 0:
        x = x / sd
    return x * STAGE_AMPLITUDE_UV.get(stage, 35.0)


# ---------------------------------------------------------------------------
# sleep architecture
# ---------------------------------------------------------------------------
def make_hypnogram(n_epochs: int, rng: np.random.Generator,
                   epoch_sec: float = 30.0, lights_epochs: int = 16) -> List[str]:
    """A plausible night: a lights-on setup period, sleep-onset wake, then ~90-minute
    cycles with N3 loaded early and REM loaded late (which is what makes the
    across-night analyses meaningful on synthetic data).

    ``lights_epochs`` reproduces the ``L`` rows real ADRC Epoch Reports carry: epochs
    outside the lights-off to lights-on window, which the technician deliberately leaves
    unscored. They bracket the recording at BOTH ends - before the participant went to
    bed and after they got up - so they are written at both ends here too, and the
    pipeline must exclude them from every fit.
    """
    stages: List[str] = ["L"] * int(lights_epochs)
    # 10 minutes of wake before sleep onset
    stages += ["W"] * int(round(10 * 60 / epoch_sec))
    cycle_epochs = int(round(90 * 60 / epoch_sec))
    cycle = 0
    while len(stages) < n_epochs:
        frac_late = min(1.0, cycle / 4.0)
        n3_share = max(0.05, 0.32 * (1.0 - frac_late))
        rem_share = 0.08 + 0.22 * frac_late
        n1_share = 0.06
        w_share = 0.03
        n2_share = max(0.1, 1.0 - n3_share - rem_share - n1_share - w_share)
        plan = (["N1"] * int(cycle_epochs * n1_share)
                + ["N2"] * int(cycle_epochs * n2_share * 0.6)
                + ["N3"] * int(cycle_epochs * n3_share)
                + ["N2"] * int(cycle_epochs * n2_share * 0.4)
                + ["R"] * int(cycle_epochs * rem_share)
                + ["W"] * int(cycle_epochs * w_share))
        # a few random brief awakenings, and the occasional movement-time epoch
        for _ in range(rng.integers(0, 3)):
            if plan:
                plan[int(rng.integers(0, len(plan)))] = "W"
        if len(plan) > 4 and rng.random() < 0.6:
            plan[int(rng.integers(0, len(plan)))] = "M"
        stages += plan
        cycle += 1
    stages = stages[:n_epochs]
    # "L" also closes the file: the person got up and the technician stopped scoring.
    tail = min(int(lights_epochs), max(0, len(stages) - int(lights_epochs) - 4))
    if tail:
        stages[-tail:] = ["L"] * tail
    return stages


def assemble_night(stages: Sequence[str], sfreq: float, epoch_sec: float,
                   rng: np.random.Generator,
                   exponent_offsets: Optional[Dict[str, float]] = None) -> np.ndarray:
    """Build the continuous signal from the stage sequence.

    Each stage gets its own full-length series; the night is a weighted blend of them
    with a one-second cross-fade at every transition, so there is no step
    discontinuity at stage boundaries that the gradient test would (correctly) flag as
    an artifact.
    """
    n_epochs = len(stages)
    ep = int(round(epoch_sec * sfreq))
    n = n_epochs * ep
    unique = sorted(set(stages))
    series = {s: make_stage_series(n, sfreq, s, rng, exponent_offsets)
              for s in unique}

    weights = np.zeros((len(unique), n), dtype=float)
    index = {s: i for i, s in enumerate(unique)}
    for e, stage in enumerate(stages):
        weights[index[stage], e * ep:(e + 1) * ep] = 1.0
    ramp = max(2, int(round(1.0 * sfreq)))
    kernel = np.ones(ramp) / ramp
    for i in range(weights.shape[0]):
        weights[i] = np.convolve(weights[i], kernel, mode="same")
    total = weights.sum(axis=0)
    total[total == 0] = 1.0
    weights /= total

    out = np.zeros(n, dtype=float)
    for s, i in index.items():
        out += weights[i] * series[s]
    return out


def inject_artifacts(x: np.ndarray, sfreq: float, stages: Sequence[str], epoch_sec: float,
                     rng: np.random.Generator, n_transients: int = 25,
                     flat_seconds: float = 20.0) -> np.ndarray:
    """Add the artifacts a real overnight recording has, so the QC layers have work
    to do: brief high-amplitude transients (movement / electrode pops), a stretch of
    flat signal (a lead came off), and muscle bursts during wake."""
    x = x.copy()
    n = len(x)
    ep = int(round(epoch_sec * sfreq))

    for _ in range(n_transients):
        start = int(rng.integers(0, max(1, n - int(sfreq))))
        width = int(rng.integers(int(0.05 * sfreq), int(0.6 * sfreq)))
        amp = float(rng.uniform(400, 900)) * float(np.sign(rng.standard_normal()))
        window = np.hanning(width)
        x[start:start + width] += amp * window[:len(x[start:start + width])]

    if flat_seconds > 0:
        start = int(rng.integers(int(0.3 * n), int(0.7 * n)))
        x[start:start + int(flat_seconds * sfreq)] = 0.0

    wake_epochs = [i for i, s in enumerate(stages) if s == "W"]
    rng.shuffle(wake_epochs)
    for e in wake_epochs[:max(1, len(wake_epochs) // 4)]:
        seg = slice(e * ep, (e + 1) * ep)
        emg = pink_noise(ep, sfreq, 0.1, rng) * 22.0     # broadband, high-frequency heavy
        x[seg] = x[seg] + emg[:len(x[seg])]
    return x


# ---------------------------------------------------------------------------
# minimal EDF writer (no extra dependency)
# ---------------------------------------------------------------------------
def write_edf(path: Path, signal_uv: np.ndarray, sfreq: float, channel: str,
              start: datetime, patient_id: str = "X X X X",
              recording_id: str = "Startdate X X X X") -> None:
    """Write a single-channel EDF. Enough of the spec for MNE to read it back exactly.

    Kept deliberately small and dependency-free: the alternative (mne.export.export_raw)
    needs EDFlib, which would make the demo data harder to produce than the analysis.
    """
    path = Path(path)
    sfreq_i = int(round(sfreq))
    if abs(sfreq - sfreq_i) > 1e-9:
        raise ValueError("write_edf needs an integer sampling rate.")
    n_records = int(len(signal_uv) // sfreq_i)
    if n_records < 1:
        raise ValueError("Signal is shorter than one 1-second data record.")
    data = np.asarray(signal_uv[:n_records * sfreq_i], dtype=float)

    phys_min, phys_max = -3276.8, 3276.7          # uV, giving 0.1 uV per digital step
    dig_min, dig_max = -32768, 32767
    clipped = np.clip(data, phys_min, phys_max)
    scale = (dig_max - dig_min) / (phys_max - phys_min)
    digital = np.round((clipped - phys_min) * scale + dig_min).astype(np.int16)

    def fixed(text: str, width: int) -> bytes:
        return f"{text:<{width}}"[:width].encode("ascii", errors="replace")

    header = b""
    header += fixed("0", 8)                                   # version
    header += fixed(patient_id, 80)
    header += fixed(recording_id, 80)
    header += fixed(start.strftime("%d.%m.%y"), 8)
    header += fixed(start.strftime("%H.%M.%S"), 8)
    header += fixed(str(256 * 2), 8)                          # header bytes (1 signal)
    header += fixed("", 44)                                   # reserved
    header += fixed(str(n_records), 8)
    header += fixed("1", 8)                                   # record duration (s)
    header += fixed("1", 4)                                   # number of signals

    header += fixed(channel, 16)                              # label
    header += fixed("AgAgCl electrode", 80)                   # transducer
    header += fixed("uV", 8)                                  # physical dimension
    header += fixed(f"{phys_min:g}", 8)
    header += fixed(f"{phys_max:g}", 8)
    header += fixed(str(dig_min), 8)
    header += fixed(str(dig_max), 8)
    header += fixed("HP:0.1Hz LP:100Hz", 80)                  # prefiltering
    header += fixed(str(sfreq_i), 8)                          # samples per record
    header += fixed("", 32)                                   # reserved

    with open(path, "wb") as fh:
        fh.write(header)
        fh.write(struct.pack(f"<{len(digital)}h", *digital.tolist()))


def write_hypnogram(path: Path, stages: Sequence[str], start: datetime,
                    epoch_sec: float = 30.0, label_style: str = "aasm",
                    excel_time_objects: bool = True) -> None:
    """Write a scoring file in the real ADRC "Epoch Report" shape.

    Three UNLABELLED columns - epoch number, stage label, clock time - and a night that
    crosses midnight, exactly like the export the pipeline has to read.

    ``excel_time_objects`` reproduces a genuinely awkward property of those files. The
    scoring software writes a running Excel time serial, so crossing midnight rolls the
    value past 1.0 into "day 1" - and openpyxl therefore hands back a ``datetime.time``
    for rows before midnight and a ``datetime.datetime`` pinned to 1900-01-01 for rows
    after it. One column, two Python types. Writing them the same way here means the
    parser is tested against the real thing rather than a tidy version of it.
    """
    aliases = {"aasm": {"W": "W", "N1": "N1", "N2": "N2", "N3": "N3", "R": "R"},
               "verbose": {"W": "Wake", "N1": "Stage1", "N2": "Stage2",
                           "N3": "Stage3", "R": "REM"},
               "numeric": {"W": "0", "N1": "1", "N2": "2", "N3": "3", "R": "5"}}[label_style]
    # non-sleep markers pass through unchanged in every labelling style
    aliases = {**aliases, "L": "L", "M": "M"}
    path = Path(path)
    is_excel = path.suffix.lower() in {".xlsx", ".xls"}

    if is_excel and excel_time_objects:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = f"{path.stem.replace('_EpochReport', '')}_Epoch Report"[:31]
        midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
        for i, stage in enumerate(stages):
            t = start + timedelta(seconds=i * epoch_sec)
            ws.cell(row=i + 1, column=1, value=i + 1)
            ws.cell(row=i + 1, column=2, value=aliases.get(stage, stage))
            cell = ws.cell(row=i + 1, column=3,
                           value=(t - midnight).total_seconds() / 86400.0)
            cell.number_format = "h:mm:ss"
        wb.save(path)
        return

    rows = [[i + 1, aliases.get(stage, stage),
             (start + timedelta(seconds=i * epoch_sec)).strftime("%H:%M:%S")]
            for i, stage in enumerate(stages)]
    df = pd.DataFrame(rows)
    if is_excel:
        df.to_excel(path, header=False, index=False)
    else:
        df.to_csv(path, header=False, index=False)


# ---------------------------------------------------------------------------
# cohort
# ---------------------------------------------------------------------------
def make_recording(out_dir: Path, participant: str, night: int, hours: float = 7.0,
                   visit: int = 1,
                   sfreq: float = 128.0, epoch_sec: float = 30.0, seed: int = 0,
                   scoring_suffix: str = "_EpochReport.xlsx", label_style: str = "aasm",
                   channel: str = DEFAULT_CHANNEL,
                   start_clock: str = "22:45:11",
                   exponent_offsets: Optional[Dict[str, float]] = None,
                   stem: Optional[str] = None,
                   date: Optional[datetime] = None) -> Tuple[Path, Path, List[str]]:
    """Write one night's .edf plus its scoring file. Returns (edf, scoring, stages)."""
    rng = np.random.default_rng(seed)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    n_epochs = int(round(hours * 3600 / epoch_sec))
    stages = make_hypnogram(n_epochs, rng, epoch_sec)
    signal = assemble_night(stages, sfreq, epoch_sec, rng, exponent_offsets)
    signal = inject_artifacts(signal, sfreq, stages, epoch_sec, rng)

    # The default start time is late enough that even a short test night crosses
    # midnight - which is the case the clock-unwrapping code has to get right.
    hh, mm, ss = (int(v) for v in start_clock.split(":"))
    day = date or datetime(2026, 3, 14)
    start = datetime(day.year, day.month, day.day, hh, mm, ss)

    # Real ADRC recordings are named SP###_V#_N# - the identity TRIPLE.
    stem = stem or f"{participant}_V{visit}_N{night}"
    edf_path = out_dir / f"{stem}.edf"
    scoring_path = out_dir / f"{stem}{scoring_suffix}"
    write_edf(edf_path, signal, sfreq, channel, start,
              patient_id=f"{participant} X X X")
    write_hypnogram(scoring_path, stages, start, epoch_sec, label_style)
    return edf_path, scoring_path, stages


def generate_cohort(out_dir: str | Path, n_participants: int = 3, nights: int = 1,
                    hours: float = 7.0, sfreq: float = 128.0, seed: int = 0,
                    scoring_suffix: str = "_EpochReport.xlsx",
                    write_participants_csv: bool = True) -> Path:
    """Write a small demo cohort plus a participant biomarker table to join to it."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    rows = []
    for p in range(1, n_participants + 1):
        participant = f"SP{p:03d}"
        for n in range(1, nights + 1):
            make_recording(out_dir, participant, n, hours=hours, sfreq=sfreq,
                           seed=seed * 1000 + p * 10 + n, scoring_suffix=scoring_suffix)
        age = int(rng.integers(62, 86))
        amyloid = "positive" if rng.random() < 0.4 else "negative"
        rows.append(dict(participant=participant, age=age,
                         sex=("F" if rng.random() < 0.55 else "M"),
                         diagnosis=("MCI" if amyloid == "positive" and rng.random() < 0.6
                                    else "CN"),
                         amyloid_status=amyloid,
                         centiloid=round(float(rng.uniform(60, 110) if amyloid == "positive"
                                               else rng.uniform(-5, 20)), 1),
                         ptau181=round(float(rng.uniform(1.0, 4.0)), 2),
                         mmse=int(rng.integers(22, 31)),
                         apoe4=int(rng.integers(0, 2))))
    if write_participants_csv:
        pd.DataFrame(rows).to_csv(out_dir / "participants.csv", index=False)
    return out_dir


def generate_adrc_cohort(out_dir: str | Path, n_participants: int = 40,
                         hours: float = 1.5, sfreq: float = 128.0, seed: int = 0,
                         marker_beta: float = -0.12,
                         biphasic_amplitude: float = 0.0,
                         late_stage_fraction: float = 0.25,
                         effect_stage: str = "N2") -> Path:
    """A synthetic ADRC-style study with a KNOWN exponent-vs-pathology relationship.

    Writes what the real study has, in the real shapes:

    * ``edf/SP###_V1_N1.edf`` + ``scoring/SP###_V1_N1_EpochReport.xlsx`` per participant;
    * ``sleep_IDs.csv`` - the dem_sid / redcap_event_name / mapid crosswalk;
    * ``ADRC_eeg.csv`` - the cohort table the adrceeg R package produces, with the same
      column names (ID, mri_date, visitage, SEX, EDUC, cdrglob, cdr_bin, apoe*, z_pib,
      z_tau, z_cort_sig, z_hippvol, PACC) plus MMSE and FDG.

    Two plantable truths, because the pipeline makes two different claims:

    ``marker_beta`` plants the PAPER'S effect - a monotone relationship between amyloid
    and the exponent in ``effect_stage``. A **negative** beta is the paper's direction:
    more amyloid, LOWER exponent, i.e. a flatter slope and more excitability. This is what
    the primary directional tests have to recover, in the right stage and the right sign.

    ``biphasic_amplitude`` plants the EXPLORATORY effect - a U across the ordered clinical
    stage, lowest (flattest) in the middle of the disease course. It is planted on
    clinical stage rather than amyloid for the same reason the test runs on clinical stage:
    amyloid plateaus, so it does not order people along the disease course. Setting it
    non-zero also forces ``late_stage_fraction`` participants into MCI/dementia, since a
    cohort with nobody at the late end cannot show the second limb at all - and the
    pipeline is supposed to say so rather than quietly return a null.

    Both default-off/monotone, so the ordinary fixture is the realistic case.
    """
    out_dir = Path(out_dir)
    edf_dir = out_dir / "edf"
    scoring_dir = out_dir / "scoring"
    edf_dir.mkdir(parents=True, exist_ok=True)
    scoring_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)

    # clinical stage ranks 0..3 = CN A-, preclinical, MCI, dementia
    if biphasic_amplitude:
        n_late = max(2, int(round(n_participants * late_stage_fraction)))
        ranks = ([2] * n_late + [3] * n_late
                 + [0] * ((n_participants - 2 * n_late + 1) // 2)
                 + [1] * ((n_participants - 2 * n_late) // 2))
        ranks = (ranks + [0] * n_participants)[:n_participants]
        rng.shuffle(ranks)
    else:
        ranks = [int(rng.choice([0, 1, 2], p=[.45, .35, .20])) for _ in range(n_participants)]

    sleep_rows, adrc_rows = [], []
    for i in range(1, n_participants + 1):
        sid = i                                     # dem_sid
        mapid = f"{90000 + i * 7:05d}"              # 5-digit ADRC id
        rank = ranks[i - 1]

        # amyloid: negative in CN A-, positive and plateauing thereafter (as in life)
        amyloid = (float(rng.uniform(-1.5, 0.6)) if rank == 0
                   else float(rng.uniform(1.2, 4.0)))
        cdr = {0: 0.0, 1: 0.0, 2: 0.5, 3: 1.0}[rank]

        offset = marker_beta * amyloid
        if biphasic_amplitude:
            # U across stage rank, minimum (flattest) at rank 1.5
            offset += biphasic_amplitude * ((rank - 1.5) ** 2 / 2.25 - 0.5)
        offsets = {effect_stage: offset}

        # sleep study date, and an imaging visit a few months either side of it
        sleep_day = datetime(2024, 1, 1) + timedelta(days=int(rng.integers(0, 700)))
        mri_day = sleep_day + timedelta(days=int(rng.integers(-200, 200)))

        stem = f"SP{sid:03d}_V1_N1"
        make_recording(edf_dir, f"SP{sid:03d}", 1, hours=hours, sfreq=sfreq,
                       seed=seed * 977 + i, exponent_offsets=offsets,
                       stem=stem, date=sleep_day)
        (scoring_dir / f"{stem}_EpochReport.xlsx").write_bytes(
            (edf_dir / f"{stem}_EpochReport.xlsx").read_bytes())
        (edf_dir / f"{stem}_EpochReport.xlsx").unlink()

        sleep_rows.append(dict(dem_sid=sid, redcap_event_name="baseline_arm_1", mapid=mapid))

        adrc_rows.append(dict(
            ID=mapid, mri_date=mri_day.strftime("%m/%d/%Y"), visit=1, visit_num=1,
            max_visit=1, EDUC=int(rng.integers(10, 21)),
            SEX=("F" if rng.random() < 0.55 else "M"),
            visitage=round(float(rng.uniform(62, 88)), 1),
            cdrglob=cdr, cdr_bin=int(cdr > 0),
            apoe=str(rng.choice(["33", "34", "23", "44"])),
            apoe_bin=int(rng.random() < 0.35), apoe_e4_count=int(rng.integers(0, 3)),
            z_pib=round(amyloid, 4),
            z_tau=round(float(amyloid * 0.6 + rank * 0.4 + rng.normal(0, 0.5)), 4),
            z_cort_sig=round(float(-amyloid * 0.4 + rng.normal(0, 0.8)), 4),
            z_hippvol=round(float(-amyloid * 0.3 + rng.normal(0, 0.8)), 4),
            FDG=round(float(2.0 - rank * 0.25 + rng.normal(0, 0.12)), 4),
            MMSE=int(np.clip(30 - rank * 2.5 + rng.normal(0, 1.2), 12, 30)),
            PACC=round(float(-rank * 0.7 + rng.normal(0, 0.6)), 4),
        ))

    pd.DataFrame(sleep_rows).to_csv(out_dir / "sleep_IDs.csv", index=False)
    pd.DataFrame(adrc_rows).to_csv(out_dir / "ADRC_eeg.csv", index=False)
    return out_dir


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="data", help="Folder to write the demo cohort into.")
    ap.add_argument("--participants", type=int, default=3)
    ap.add_argument("--nights", type=int, default=1)
    ap.add_argument("--hours", type=float, default=7.0)
    ap.add_argument("--sfreq", type=float, default=128.0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--scoring", default="_EpochReport.xlsx",
                choices=["_EpochReport.xlsx", ".xlsx", ".csv"],
                help="Scoring-file naming. The default mirrors the real ADRC export.")
    args = ap.parse_args()

    out = generate_cohort(args.out, args.participants, args.nights, args.hours,
                          args.sfreq, args.seed, args.scoring)
    print(f"Wrote a demo cohort to {out.resolve()}")
    print("Ground-truth exponents per stage:")
    for stage, exp in STAGE_EXPONENTS.items():
        print(f"  {stage:<4} {exp}")
    print("\nNow run:  ./scripts/run.sh run --input-dir "
          f"{out} --output outputs --set stats.participants_csv={out}/participants.csv")


if __name__ == "__main__":
    main()
