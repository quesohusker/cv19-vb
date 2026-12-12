"""Sets won by a team that gave up a scoring run of N straight points in them.

For every set in a season's play-by-play, every run of consecutive points. A set
counts when the team that gave up a run of at least N (default 9) still won it.
Points are read from the running score, which starts at 0-0 and ends on a legal final
score. Where rows are missing, points for one side only are still unambiguous; points
for both sides between two rows could have come in either order, so such a set is
left out and counted as incomplete rather than guessed at.

Usage:
    python3 analytics/comeback_runs.py 2026
    python3 analytics/comeback_runs.py 2025 2026 --run 10
"""
from __future__ import annotations

import argparse
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent


def sets(season: str) -> pd.DataFrame | None:
    path = ROOT / "data" / "rallies" / f"wvb_rallies_div1_{season}.parquet"
    if not path.exists():
        return None
    # one row per rally: the table can carry several rows for one rally
    return duckdb.sql(f"""
        SELECT date, away_team, home_team, set_no, rally_no,
               any_value(winner) AS winner,
               any_value(score_away) AS sa, any_value(score_home) AS sh
        FROM read_parquet('{path}')
        WHERE winner IS NOT NULL AND score_away IS NOT NULL AND score_home IS NOT NULL
        GROUP BY ALL ORDER BY date, away_team, home_team, set_no, rally_no
    """).df()


def legal(a: int, h: int, cap: int) -> bool:
    hi, gap = max(a, h), abs(a - h)
    return hi >= cap and gap >= 2 and (hi == cap or gap == 2)


def scan(d: pd.DataFrame, run: int, season: str) -> tuple[list[dict], int, int]:
    """Points come from the running score, not the rally's winner field: in this feed
    the score is right where the winner field is sometimes flipped. Each rally's score
    must move by one point for one side (a repeated score is a duplicate row and is
    skipped), and the last point is the one that ends the set legally."""
    found, readable, unreadable = [], 0, 0
    for (date, away, home, set_no), g in d.groupby(["date", "away_team", "home_team", "set_no"],
                                                   sort=False):
        sa, sh = g.sa.astype(int).tolist(), g.sh.astype(int).tolist()
        cap = 15 if int(set_no) == 5 else 25
        w, ok, a, h = [], sa[0] == 0 and sh[0] == 0, 0, 0
        for x, y in zip(sa[1:], sh[1:]):
            da, dh = x - a, y - h
            if (da, dh) == (0, 0):
                continue
            # points for one side only are unambiguous even across a missing row; points
            # for both sides between two rows could have come in either order
            if min(da, dh) < 0 or (da and dh):
                ok = False
                break
            w.extend([away] * da + [home] * dh)
            a, h = x, y
        last = [t for t, (x, y) in ((away, (a + 1, h)), (home, (a, h + 1))) if legal(x, y, cap)]
        if not ok or len(last) != 1:
            unreadable += 1
            continue
        w.append(last[0])
        a, h = (a + 1, h) if last[0] == away else (a, h + 1)
        readable += 1
        fa, fh = a, h
        set_winner = away if fa > fh else home
        # every maximal run; scores are given from the side that gave it up
        a = h = i = 0
        while i < len(w):
            k = i
            while k < len(w) and w[k] == w[i]:
                k += 1
            scorer, n = w[i], k - i
            victim = home if scorer == away else away
            if n >= run and victim == set_winner:
                mine, theirs = (h, a) if victim == home else (a, h)
                found.append({"season": season, "date": date, "team": victim,
                              "opponent": scorer, "set": int(set_no), "run": n,
                              "score_before": f"{mine}-{theirs}",
                              "score_after": f"{mine}-{theirs + n}",
                              "final": f"{fh}-{fa}" if victim == home else f"{fa}-{fh}"})
            a, h = a + n * (scorer == away), h + n * (scorer == home)
            i = k
    return found, readable, unreadable


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("seasons", nargs="+")
    ap.add_argument("--run", type=int, default=9, help="points in a row (default 9)")
    args = ap.parse_args()
    for season in args.seasons:
        d = sets(season)
        if d is None:
            print(f"{season}: no rally table on this machine "
                  f"(data/rallies/wvb_rallies_div1_{season}.parquet)")
            continue
        found, readable, unreadable = scan(d, args.run, season)
        f = pd.DataFrame(found)
        teams = f.team.nunique() if len(f) else 0
        print(f"\n{season}: {len(f)} sets won after giving up a {args.run}-0 run or longer, "
              f"by {teams} different teams ({readable:,} whole sets read, "
              f"{unreadable:,} left out as incomplete)")
        if len(f):
            f = f.sort_values(["run", "date"], ascending=[False, True])
            print(f[["date", "team", "opponent", "set", "run", "score_before", "score_after",
                     "final"]].to_string(index=False))


if __name__ == "__main__":
    main()
