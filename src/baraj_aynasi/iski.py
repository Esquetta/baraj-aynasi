"""İSKİ reported occupancy after the İBB series ends: parsing and date matching."""

import json
from pathlib import Path

import numpy as np
import pandas as pd

# İSKİ API names -> dams.py keys
DAM_KEYS = {
    "Omerli": "omerli",
    "Darlik": "darlik",
    "Elmali": "elmali",
    "Terkos": "terkos",
    "Alibey": "alibey",
    "BCekmece": "buyukcekmece",
    "Sazlidere": "sazlidere",
    "Kazandere": "kazandere",
    "Pabucdere": "pabucdere",
    "Istrancalar": "istrancalar",
}
MATCH_POINTS = 0.5
# The largest change over a week, in occupancy points, that is published without the author
# looking. The largest real ones in İSKİ's 2024-2026 figures: 62.1 at Istrancalar, 26.5 elsewhere.
WEEK_LIMIT = 30.0
WEEK_LIMITS = {"istrancalar": 65.0}


def _date(s: str) -> pd.Timestamp:
    return pd.to_datetime(s, format="%d.%m.%Y")


def parse_daily_summary(path: Path) -> pd.DataFrame:
    """One `gunlukOzet` response (all dams, one day), e.g. a Wayback Machine copy."""
    data = json.loads(path.read_text(encoding="utf-8"))["data"]
    return pd.DataFrame(
        {"dam": DAM_KEYS[d["baraj"]], "date": _date(d["tarih"]), "occupancy_pct": float(d["yuzde"]), "source": "daily_summary"}
        for d in data
    )


def parse_page_windows(path: Path) -> pd.DataFrame:
    """Per-dam windows read from the İSKİ occupancy page: month ends, last 14 days,
    and the same calendar day in each of the last ten years."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    rows = []
    for name, windows in raw.items():
        for source, key in (("month_end", "ayson"), ("last_14_days", "ondort")):
            rows += [(DAM_KEYS[name], _date(r["tarih"]), float(r["dolulukOrani"]), source) for r in windows[key]]
        rows += [(DAM_KEYS[name], _date(r["tarih"]), float(r["oran"]), "same_day_10y") for r in windows["onyil"]]
    return pd.DataFrame(rows, columns=["dam", "date", "occupancy_pct", "source"])


def mislabelled(raw: dict, reported: pd.DataFrame) -> list[str]:
    """What shows that a page read (the live_*.json shape) holds one reservoir's data under another's name.

    The ten-year window has to match İBB's figures (`reported`: dam, date, occupancy_pct) for the years
    they share, and its latest figure has to match the 14-day window's for that day. No two
    reservoirs may share a window. An empty list means the read is sound."""
    known = reported.set_index(["dam", "date"]).occupancy_pct
    out = []
    for name, windows in raw.items():
        shared = [(float(r["oran"]), (DAM_KEYS[name], _date(r["tarih"]))) for r in windows["onyil"]]
        gaps = [abs(v - known[k]) for v, k in shared if k in known.index]
        if not gaps or np.median(gaps) > MATCH_POINTS:
            out.append(f"{name}: ten-year window is not this reservoir's in the IBB data")
        latest = windows["onyil"][-1]  # the page may update its windows at different times of the day
        recent = {r["tarih"]: float(r["dolulukOrani"]) for r in windows["ondort"]}
        if abs(float(latest["oran"]) - recent.get(latest["tarih"], np.inf)) > MATCH_POINTS:
            out.append(f"{name}: the ten-year and 14-day windows disagree on {latest['tarih']}")
    for key in ("ayson", "ondort", "onyil"):
        first = {}
        for name, windows in raw.items():
            other = first.setdefault(json.dumps(windows[key]), name)
            if other != name:
                out.append(f"{name}: same {key} window as {other}")
    return out


def deviations(new: pd.DataFrame, published: pd.DataFrame) -> list[str]:
    """Reservoirs whose newest figure in `new` is further than its limit from the published figure of
    a week earlier (the last one at least seven days older). Both are series: dam, date, occupancy_pct.
    An empty list means every figure can be published."""
    out = []
    for dam, rows in new.groupby("dam"):
        latest = rows.loc[rows.date.idxmax()]
        old = published[(published.dam == dam) & (published.date <= latest.date - pd.Timedelta(days=7))]
        if old.empty:
            continue
        before = old.loc[old.date.idxmax()]
        limit = WEEK_LIMITS.get(dam, WEEK_LIMIT)
        if abs(latest.occupancy_pct - before.occupancy_pct) > limit:
            out.append(
                f"{dam}: {before.occupancy_pct} on {before.date:%Y-%m-%d}, "
                f"{latest.occupancy_pct} on {latest.date:%Y-%m-%d} (limit {limit:.0f} points)"
            )
    return out


PRIORITY = ["daily_summary", "last_14_days", "month_end", "same_day_10y"]


def load_collected(root: Path) -> pd.DataFrame:
    """Every İSKİ figure collected under root: Wayback copies in root/wayback and page windows in root/live_*.json."""
    frames = [parse_daily_summary(p) for p in sorted((root / "wayback").glob("*.json"))]
    frames += [parse_page_windows(p) for p in sorted(root.glob("live_*.json"))]
    return pd.concat(frames, ignore_index=True)


def series(obs: pd.DataFrame, after: pd.Timestamp) -> pd.DataFrame:
    """One figure per dam and day after `after`, best source first, sorted."""
    out = pick_by_priority(obs[obs.date > after], PRIORITY)
    return out.sort_values(["dam", "date"], ignore_index=True)[["dam", "date", "occupancy_pct", "source"]]


def pick_by_priority(obs: pd.DataFrame, priority: list[str]) -> pd.DataFrame:
    """One figure per dam and date: the source listed first in `priority` wins."""
    rank = obs.source.map(priority.index)
    return obs.assign(_rank=rank).sort_values(["dam", "date", "_rank"]).drop_duplicates(["dam", "date"]).drop(columns="_rank")


def one_per_scene(pairs: pd.DataFrame) -> pd.DataFrame:
    """Keep, for each dam and scene date, the pair whose İSKİ date is closest
    (earlier İSKİ date on ties), so no measurement is counted twice."""
    gap = (pd.to_datetime(pairs.iski_date) - pd.to_datetime(pairs.scene_date)).dt.days.abs()
    out = pairs.assign(gap_days=gap).sort_values(["dam", "scene_date", "gap_days", "iski_date"], kind="stable")
    return out.drop_duplicates(["dam", "scene_date"])


def match_nearest(scene_dates: pd.Series, obs_dates: pd.Series, max_days: int) -> np.ndarray:
    """For each observation date, the index of the nearest scene date within
    `max_days` (ties go to the earlier scene), or -1 when none is close enough."""
    s = scene_dates.to_numpy(dtype="datetime64[D]").astype(np.int64)
    out = np.full(len(obs_dates), -1)
    for i, d in enumerate(obs_dates.to_numpy(dtype="datetime64[D]").astype(np.int64)):
        if s.size == 0:
            break
        gap = np.abs(s - d)
        j = int(np.argmin(gap))
        if gap[j] <= max_days:
            out[i] = j
    return out
