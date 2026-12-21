import json

import pandas as pd

from baraj_aynasi.iski import (
    deviations,
    load_collected,
    match_nearest,
    mislabelled,
    one_per_scene,
    parse_daily_summary,
    parse_page_windows,
    pick_by_priority,
    series,
)


def test_match_nearest_within_window():
    scenes = pd.Series(pd.to_datetime(["2025-01-01", "2025-01-05", "2025-01-10"]))
    obs = pd.Series(pd.to_datetime(["2025-01-04", "2025-01-03", "2025-01-08", "2025-01-20"]))
    # 01-03 is two days from both 01-01 and 01-05: no match within one day.
    assert match_nearest(scenes, obs, max_days=1).tolist() == [1, -1, -1, -1]
    assert match_nearest(scenes, obs, max_days=2).tolist() == [1, 0, 2, -1]


def test_match_nearest_without_scenes():
    assert match_nearest(pd.Series([], dtype="datetime64[ns]"), pd.Series(pd.to_datetime(["2025-01-01"])), 1).tolist() == [-1]


def test_parse_daily_summary(tmp_path):
    p = tmp_path / "g.json"
    p.write_text(json.dumps({"data": [{"baraj": "BCekmece", "tarih": "25.10.2025", "yuzde": 27.69}]}), encoding="utf-8")
    df = parse_daily_summary(p)
    assert df.iloc[0].to_dict() == {
        "dam": "buyukcekmece",
        "date": pd.Timestamp("2025-10-25"),
        "occupancy_pct": 27.69,
        "source": "daily_summary",
    }


def test_parse_page_windows(tmp_path):
    p = tmp_path / "live.json"
    p.write_text(
        json.dumps(
            {
                "Omerli": {
                    "ayson": [{"dolulukOrani": 17.88, "tarih": "31.10.2025"}],
                    "ondort": [{"dolulukOrani": 79.47, "tarih": "28.10.2026"}],
                    "onyil": [{"oran": 41.43, "tarih": "28.10.2016"}],
                }
            }
        ),
        encoding="utf-8",
    )
    df = parse_page_windows(p)
    assert df.source.tolist() == ["month_end", "last_14_days", "same_day_10y"]
    assert df.dam.unique().tolist() == ["omerli"]
    assert df.occupancy_pct.tolist() == [17.88, 79.47, 41.43]


def test_pick_by_priority():
    obs = pd.DataFrame(
        {
            "dam": ["omerli", "omerli", "omerli"],
            "date": pd.to_datetime(["2026-10-28", "2026-10-28", "2026-10-27"]),
            "occupancy_pct": [79.0, 80.0, 77.0],
            "source": ["month_end", "last_14_days", "month_end"],
        }
    )
    out = pick_by_priority(obs, ["last_14_days", "month_end"])
    assert out.occupancy_pct.tolist() == [77.0, 80.0]


def test_one_per_scene_keeps_closest_iski_day():
    pairs = pd.DataFrame(
        {
            "dam": ["omerli"] * 3,
            "iski_date": ["2026-10-21", "2026-10-22", "2026-10-23"],
            "scene_date": ["2026-10-22"] * 3,
            "iski_pct": [77.47, 77.55, 77.47],
        }
    )
    out = one_per_scene(pairs)
    assert out.iski_date.tolist() == ["2026-10-22"] and out.gap_days.tolist() == [0]


def test_series_keeps_after_cutoff_best_source(tmp_path):
    (tmp_path / "wayback").mkdir()
    (tmp_path / "wayback" / "a.json").write_text(
        json.dumps({"data": [{"baraj": "Omerli", "tarih": "01.03.2024", "yuzde": 80.0}]}), encoding="utf-8"
    )
    (tmp_path / "live_2026-10-31.json").write_text(
        json.dumps(
            {
                "Omerli": {
                    "ayson": [{"dolulukOrani": 79.0, "tarih": "31.10.2026"}],
                    "ondort": [{"dolulukOrani": 78.99, "tarih": "31.10.2026"}],
                    "onyil": [{"oran": 41.0, "tarih": "31.10.2016"}, {"oran": 16.9, "tarih": "31.10.2025"}],
                }
            }
        ),
        encoding="utf-8",
    )
    out = series(load_collected(tmp_path), pd.Timestamp("2024-02-19"))
    assert out.date.dt.strftime("%Y-%m-%d").tolist() == ["2024-03-01", "2025-10-31", "2026-10-31"]
    assert out.occupancy_pct.tolist() == [80.0, 16.9, 78.99]
    assert out.source.tolist() == ["daily_summary", "same_day_10y", "last_14_days"]


def _read(values, today=None):
    """A page read where each reservoir's figure is the same on every day."""
    days = [f"04.11.{y}" for y in range(2020, 2025)]
    return {
        name: {
            "onyil": [{"oran": v, "tarih": d} for d in days],
            "ondort": [{"dolulukOrani": v, "tarih": "03.11.2024"}, {"dolulukOrani": (today or {}).get(name, v), "tarih": "04.11.2024"}],
            "ayson": [{"dolulukOrani": v, "tarih": "31.10.2024"}],
        }
        for name, v in values.items()
    }


def _reported(values):
    return pd.DataFrame(
        [{"dam": dam, "date": pd.Timestamp(y, 11, 4), "occupancy_pct": v} for dam, v in values.items() for y in range(2020, 2024)]
    )


def test_mislabelled_accepts_each_reservoirs_own_windows():
    assert mislabelled(_read({"Omerli": 50.0, "Darlik": 70.0}), _reported({"omerli": 50.0, "darlik": 70.0})) == []


def test_mislabelled_catches_the_previous_reservoirs_windows():
    found = mislabelled(_read({"Omerli": 50.0, "Darlik": 50.0}), _reported({"omerli": 50.0, "darlik": 70.0}))
    assert found and all(f.startswith("Darlik") for f in found)


def test_mislabelled_catches_a_14_day_window_that_does_not_belong():
    found = mislabelled(_read({"Omerli": 50.0, "Darlik": 70.0}, today={"Darlik": 50.0}), _reported({"omerli": 50.0, "darlik": 70.0}))
    assert found == ["Darlik: the ten-year and 14-day windows disagree on 04.11.2024"]


def _weekly(rows):
    return pd.DataFrame(rows, columns=["dam", "date", "occupancy_pct"]).assign(date=lambda d: pd.to_datetime(d.date))


def test_deviations_holds_a_figure_past_its_weekly_limit():
    published = _weekly([("omerli", "2026-12-13", 80.0), ("omerli", "2026-12-14", 81.0), ("terkos", "2026-12-14", 70.0)])
    new = _weekly([("omerli", "2026-12-20", 60.0), ("omerli", "2026-12-21", 50.9), ("terkos", "2026-12-21", 40.0)])
    # Ömerli's newest figure is 30.1 from the one a week earlier; Terkos is exactly at the limit.
    assert deviations(new, published) == ["omerli: 81.0 on 2026-12-14, 50.9 on 2026-12-21 (limit 30 points)"]


def test_deviations_gives_istrancalar_its_own_limit():
    published = _weekly([("istrancalar", "2026-10-29", 37.89), ("kazandere", "2026-10-29", 37.89)])
    new = _weekly([("istrancalar", "2026-11-05", 100.0), ("kazandere", "2026-11-05", 100.0)])
    assert [m.split(":")[0] for m in deviations(new, published)] == ["kazandere"]
    assert deviations(_weekly([("istrancalar", "2026-11-05", 34.0)]), _weekly([("istrancalar", "2026-10-29", 100.0)])) != []


def test_deviations_compares_with_the_last_figure_a_week_or_more_older():
    published = _weekly([("omerli", "2026-12-07", 20.0), ("omerli", "2026-12-18", 85.0)])
    # After a missed week nothing is exactly seven days older; 12-18 is too recent to count.
    assert len(deviations(_weekly([("omerli", "2026-12-21", 84.0)]), published)) == 1
    assert deviations(_weekly([("darlik", "2026-12-21", 84.0)]), published) == []
