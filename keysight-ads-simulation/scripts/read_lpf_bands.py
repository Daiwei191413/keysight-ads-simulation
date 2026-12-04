"""Read nominal LPF band edges, rejection markers and local notches from an ADS .ds."""
from __future__ import annotations

import argparse
from bisect import bisect_left
import math
from pathlib import Path
import sys

from ads_common import base_status, print_json, sha256_file
from analyze_dataset import sparameter_to_db


def band_indices(freq, band):
    low, high = band
    if not (math.isfinite(low) and math.isfinite(high) and 0 < low < high):
        raise ValueError(f"Expected ordered positive band endpoints in MHz: {band}")
    indices = []
    for edge in band:
        pos = bisect_left(freq, edge)
        nearby = range(max(0, pos - 1), min(len(freq), pos + 1))
        nearest = min(nearby, key=lambda i: abs(freq[i] - edge))
        if not math.isclose(freq[nearest], edge, abs_tol=1e-9, rel_tol=1e-12):
            raise ValueError(f"Missing sampled band edge at {edge:g} MHz")
        indices.append(nearest)
    if indices[0] == indices[1]:
        raise ValueError(f"Band endpoints collapse onto one sample: {band}")
    return indices


def crossing(freq, db, start):
    threshold = -3.0
    if db[start] < threshold:
        return {"status": "already_below_at_passband_edge"}
    for i in range(start + 1, len(freq)):
        a, b = db[i - 1], db[i]
        if a >= threshold >= b and a > b:
            bracket = [freq[i - 1], freq[i]]
            if b == -math.inf and a != threshold:
                return {"status": "no_finite_db_interpolation", "bracket_mhz": bracket}
            delta = 0.0 if a == threshold else (threshold - a) / (b - a)
            value = bracket[0] + delta * (bracket[1] - bracket[0])
            nearest = i - 1 if delta <= 0.5 else i
            return {"status": "crossed", "frequency_mhz": value, "bracket_mhz": bracket,
                    "sample_mhz": freq[nearest], "sample_s21_db": db[nearest]}
    return {"status": "no_downward_crossing_in_sweep"}


def local_notches(freq, db, low, high):
    """Interior sampled minima. A flat bottom is represented by its first sample."""
    result = []
    i = low + 1
    while i < high:
        end = i
        while end < high and db[end + 1] == db[i]:
            end += 1
        if end < high and db[i - 1] > db[i] and db[end + 1] > db[i]:
            result.append({"frequency_mhz": freq[i], "s21_db": db[i]})
        i = end + 1
    return result


def analyze(freq, s11, s21, s22, passband, harmonics, max_step=None, notch_window=None):
    freq = [float(f) for f in freq]
    if len(freq) < 2 or not all(math.isfinite(f) and f >= 0 for f in freq):
        raise ValueError("Expected at least two finite, nonnegative frequency samples")
    steps = [b - a for a, b in zip(freq, freq[1:])]
    if min(steps) <= 0:
        raise ValueError("Expected one strictly increasing nominal frequency sweep")
    if max_step is not None:
        if not math.isfinite(max_step) or max_step <= 0:
            raise ValueError("Maximum step must be finite and positive")
        if max(steps) > max_step and not math.isclose(max(steps), max_step, rel_tol=1e-9, abs_tol=1e-12):
            raise ValueError(f"Frequency step {max(steps):g} MHz exceeds {max_step:g} MHz")
    for v in (s11, s21, s22):
        if len(v) != len(freq) or not all(math.isfinite(abs(x)) for x in v):
            raise ValueError("All three S parameters must be finite and cover the whole sweep")
    lo, hi = band_indices(freq, passband)
    db = [sparameter_to_db(x) for x in s21]
    pb = range(lo, hi + 1)
    il_index = min(pb, key=db.__getitem__)
    highest, lowest = max(db[lo:hi + 1]), db[il_index]

    def point(i):
        return {"frequency_mhz": freq[i], "s21_db": db[i]}

    def reflection(values):
        i = max(pb, key=lambda j: abs(values[j]))
        gamma = abs(values[i])
        if gamma > 1 + 1e-12:
            raise ValueError("VSWR for passive LPF requires |reflection| <= 1 in passband")
        return {"frequency_mhz": freq[i], "min_return_loss_db": -sparameter_to_db(values[i]),
                "max_vswr": (1 + gamma) / (1 - gamma) if gamma < 1 else math.inf}

    stop = {}
    for h in harmonics:
        if h < 2 or int(h) != h or str(h) in stop:
            raise ValueError("Harmonic orders must be distinct integers >= 2")
        band = [h * edge for edge in passband]
        a, b = band_indices(freq, band)
        i = max(range(a, b + 1), key=db.__getitem__)
        stop[str(h)] = {"band_mhz": band, "points": b - a + 1, **point(i),
                        "min_attenuation_db": -db[i]}
    result = {"sweep_mhz": [freq[0], freq[-1]], "points": len(freq), "max_step_mhz": max(steps),
              "passband": {"edges": [point(lo), point(hi)], "points": len(pb),
                           "max_il_db": -lowest, "max_il_frequency_mhz": freq[il_index],
                           "ripple_db": highest - lowest if highest != -math.inf else None,
                           "input": reflection(s11), "output": reflection(s22)},
              "harmonics": stop, "absolute_minus_3db": crossing(freq, db, hi)}
    if notch_window is not None:
        a, b = band_indices(freq, notch_window)
        result["notch_window_mhz"] = list(notch_window)
        result["sampled_local_notches"] = local_notches(freq, db, a, b)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--block", required=True)
    parser.add_argument("--passband-mhz", required=True, type=float, nargs=2, metavar=("LOW", "HIGH"))
    parser.add_argument("--harmonics", nargs="+", type=int, default=[])
    parser.add_argument("--max-step-mhz", type=float)
    parser.add_argument("--notch-window-mhz", type=float, nargs=2, metavar=("LOW", "HIGH"))
    args = parser.parse_args()
    path = args.dataset.resolve()
    result = base_status("read_lpf_bands")
    result.update(dataset=str(path), block=args.block)
    try:
        from keysight.ads import dataset
        with dataset.open(path) as ds:
            if args.block not in ds.varblock_names:
                raise ValueError(f"Missing {args.block}; available: {list(ds.varblock_names)}")
            frame = ds[args.block].to_dataframe()
        if list(frame.index.names) != ["freq"]:
            raise ValueError(f"Expected one nominal freq axis; got {list(frame.index.names)}")
        freq = frame.index.to_numpy(dtype=float) / 1e6
        columns = [frame[key].to_numpy() for key in ("S[1,1]", "S[2,1]", "S[2,2]")]
        result["metrics"] = analyze(freq, *columns, args.passband_mhz, args.harmonics,
                                    args.max_step_mhz, args.notch_window_mhz)
        result.update(status="ok", return_code=0, dataset_sha256=sha256_file(path))
    except Exception as exc:
        result.update(status="failed", return_code=1, fatal_errors=[str(exc)])
    print_json(result)
    return result["return_code"]


if __name__ == "__main__":
    sys.exit(main())
