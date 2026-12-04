"""QuesoHusker's Volleyball — Analysis & Benchmarks.

Read-only front end over the precomputed tables in app_data/. Mirrors the structure
and design system of the CFB app: global season + two-team selection, a stat
comparison, a benchmark scorecard, opponent-adjusted power rankings, and a matchup
predictor built on those rankings, with the expected-wins table that follows from it.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from app import bracket as BR
from app import data as D
from app import llm as L
from app import png as PNG
from app import theme as T

st.set_page_config(page_title="QuesoHusker's Volleyball", page_icon="🏐", layout="wide")
st.markdown(T.CSS, unsafe_allow_html=True)

GRADE_MAX = len(D.graded_benchmarks())

# label, own column, opponent column (None = single row), formatter
STAT_CATALOG = [
    ("Side-out %",            "sideout_pct",     "opp_sideout_pct",     "pct1"),
    ("Point-score %",         "point_score_pct", "opp_point_score_pct", "pct1"),
    ("First-ball side-out %", "fbso_pct",        "opp_fbso_pct",        "pct1"),
    ("Transition side-out %", "trans_so_pct",    None,                  "pct1"),
    ("Hitting efficiency",    "hit_pct",         "opp_hit_pct",         "dec3"),
    ("Kill % of attacks",     "kill_pct",        "opp_kill_pct",        "pct1"),
    ("Attack error rate",     "att_err_pct",     None,                  "pct1"),
    ("Blocks per set",        "blocks_per_set",  "opp_blocks_per_set",  "dec2"),
    ("Digs per set",          "digs_per_set",    "opp_digs_per_set",    "dec1"),
    ("Ace % of serves",       "ace_pct",         "opp_ace_pct",         "pct1"),
    ("Reception error rate",  "rec_err_pct",     "opp_rec_err_pct",     "pct1"),
    ("Rally win %",           "rally_win_pct",   None,                  "pct1"),
    # set-level context: the last-match cell reads as Yes/No, the season cell as a rate
    ("Won set 1",             "won_set1",        None,                  ("yn", "pct1")),
    ("First to 20 (share of sets)", "first20_share", None,              "pct1"),
]
# rows where a LOWER value is better
LOWER_IS_BETTER = {"Attack error rate", "Reception error rate"}


def fmt(value, kind: str) -> str:
    if value is None or pd.isna(value):
        return "&mdash;"
    if kind == "yn":
        return "Yes" if value >= 0.5 else "No"
    if kind == "pct1":
        return f"{value * 100:.1f}%"
    if kind == "dec3":
        return f"{value:.3f}"
    if kind == "dec2":
        return f"{value:.2f}"
    return f"{value:.1f}"


PIN_BOARDS = ("Six-rotation hitter", "Front-row hitter")


def rating_note() -> None:
    """How the composite power rating is built, in one click.

    The board leads with a number that is not a raw rate, so the reader is owed the
    recipe without having to open the LLM panel to find it.
    """
    with st.expander("How the power rating is calculated"):
        st.markdown(
            "The rating is **a 50/50 blend of two models that disagree on purpose.**\n\n"
            "**The ridge half** fits one regression over every team-match in the season. "
            "Side-out rate is the currency &mdash; how often a team wins the rally when "
            "it is receiving &mdash; and every team's offense and every opponent's "
            "defense are solved at the same time, so strength of schedule is built in "
            "rather than added on. Its blind spot: it has no memory. Each season starts "
            "from zero, and a match in August counts exactly as much as one in December. "
            "It cannot see a team improve.\n\n"
            "**The Elo half** starts each team at 95% of where it finished last season "
            "and moves the rating after every match, by how far the result landed from "
            "what the rating predicted. Margin counts, measured as the winner's share of "
            "all rallies rather than the set score &mdash; about 180 rallies a match is a "
            "lot more evidence than 5 sets. Its blind spot: it updates one match at a "
            "time and never sees the schedule whole.\n\n"
            "**Why both.** Neither wins. Across 12,508 forecasts in 2022&ndash;2025, each "
            "made before the match it predicts, the ridge called 77.0&ndash;78.9% and Elo "
            "77.5&ndash;79.2%. But they miss *different* matches, so the blend beat both "
            "of them in all four seasons.\n\n"
            "**Strength of schedule is not a separate ingredient here, on purpose.** The "
            "ridge solves every team against every opponent at once, so who you played "
            "is already inside the rating. Adding a schedule term on top was tested: it "
            "improves the calibration slightly, but across 12,508 out-of-sample forecasts "
            "it changed 424 picks for a net of *zero* extra correct, and moved no team in "
            "or out of the top 25. Schedule has its own page instead, where you can read "
            "it directly rather than have it folded into a number twice.\n\n"
            "**Why half and half.** The weight was fitted, not chosen. Trained on three "
            "seasons and tested on the fourth, it came back 52%, 49%, 50% and 49% Elo.\n\n"
            "**Read it as a ranking, not a rate.** The three parts are standardised and "
            "weighted, then stretched back to the ridge's scale so the number still looks "
            "familiar. A +27 means *as far above average as a +27 ridge rating would be*, "
            "not 27 extra side-outs per hundred. The Offense and Defense columns are the "
            "ridge's own numbers and those **are** literally side-outs per hundred: "
            "&ldquo;+6.1&rdquo; is six more per hundred receive rallies than an average "
            "team would manage against the same opponents.\n\n"
            "Ranks stay national when you filter by conference. Wins and losses are not "
            "an input to either half."
        )


def pin_split_note() -> None:
    """Why the two attacking boards are named for the job rather than the position.

    Shown only on the boards it applies to. A reader who arrives at "Six-rotation
    hitter" expecting "Outside hitter" deserves the reason in one click, without it
    sitting on top of every other board.
    """
    with st.expander("Why &ldquo;six-rotation&rdquo; and &ldquo;front-row&rdquo; "
                     "instead of outside and opposite?"):
        st.markdown(
            "Rosters list a player as OH or OPP, and we used to rank her that way. It "
            "doesn't work, for a simple reason: **the label often doesn't describe the "
            "job.**\n\n"
            "About half of teams don't give their opposite a label of her own &mdash; "
            "she just gets listed as an outside hitter. So when we checked, **43% of "
            "players called outside hitters almost never touch serve receive.** They "
            "are doing the opposite's job under the outside's name. Ranking by label "
            "meant ranking a team's paperwork, and it left the opposite board with "
            "fewer than 200 players nationally while the outside board carried 1,200.\n\n"
            "So the split is on what a player actually does, and the dividing line is "
            "serve receive:\n\n"
            "- **Six-rotation hitter** &mdash; she passes *and* attacks. She stays on "
            "for all six rotations, takes serve after serve, and still has to put balls "
            "away. Her hitting numbers carry the cost of passing first.\n"
            "- **Front-row hitter** &mdash; she attacks and blocks, and someone else "
            "passes. She gets more swings from better sets, so we expect a higher "
            "hitting percentage, and she is graded on blocking, which the six-rotation "
            "player does less of.\n\n"
            "These are genuinely different jobs, and now every player is measured "
            "against others doing hers. A terminator isn't penalised for passing she "
            "was never asked to do, and a six-rotation outside isn't compared to "
            "someone who only plays the front row.\n\n"
            "One honest caveat: **the line is a judgment call, not a natural gap in the "
            "data.** Most players are nowhere near it, but about 9% are close enough to "
            "fall either way. That is why receptions per set is shown on both boards "
            "&mdash; you can always see how close a player sits to the boundary.")


# What each board grades, and -- the part readers argue with -- which obvious
# measure was tried and thrown out. Every rejection here is a measured result, not a
# preference; the numbers are the ones the build script records.
METRIC_NOTES = {
    "Six-rotation hitter": (
        "**Graded on:** kills per set, hitting efficiency adjusted for passing load, "
        "reception error rate, digs per set, aces per set.\n\n"
        "She passes and attacks, so her hitting is measured against what her passing "
        "load predicts. An outside taking six serves a set gets the out-of-system ball "
        "more often, and raw efficiency punishes her for it.\n\n"
        "**In-system kill %.** In system means the designated setter delivered "
        "the ball; out of system the pass or dig was bad and a libero or an outside "
        "put up the second touch instead. The difference is not subtle &mdash; "
        "across 1.3 million attacks, in system produced a 36.3% kill rate at .211, "
        "out of system 30.2% at .157.\n\n"
        "It is a **control, never a benchmark.** A hitter's in-system share "
        "correlates +0.25 with her own efficiency, so a low number marks someone "
        "getting worse balls, not someone heroically terminating garbage &mdash; "
        "grading it would simply reward whoever is fed best. What it earns her is "
        "credit: a hitter at 68% in system who hits .250 did more than one at 90% "
        "who hits .250, and the board could not otherwise tell them apart. It is "
        "hers rather than her team's &mdash; teammate correlation +0.06, only 8.6% "
        "of the variance explained by the team she plays for.\n\n"
        "**Ruled out &mdash; receptions per set.** It looks like the obvious way to "
        "credit a six-rotation player, and it double-counts: the efficiency adjustment "
        "already accounts for passing load, so grading volume on top scores the same "
        "fact twice. It cost Pittsburgh's Olivia Babcock &mdash; 5.17 kills a set at "
        ".334 &mdash; a rank of 379th, because she takes no serve receive and was "
        "penalised for it twice over.\n\n"
        "**Ruled out &mdash; charted pass quality.** The source grades every pass "
        "great/good/bad, which sounds far better than counting errors. But two players "
        "on the same roster post nearly the same numbers (+0.54), higher than a "
        "player's own year-over-year, and 60% of the signal vanishes once the team "
        "effect is removed. It is largely measuring who keeps the book."),
    "Front-row hitter": (
        "**Graded on:** kills per set, hitting efficiency, blocks per set, attacks per "
        "set, aces per set.\n\n"
        "Someone else passes, so she is measured purely on terminating and blocking. "
        "Her efficiency is used raw &mdash; no passing adjustment &mdash; because she "
        "is swinging at in-system balls and should be held to that standard.\n\n"
        "**In-system kill %.** In system means the designated setter delivered "
        "the ball; out of system the pass or dig was bad and a libero or an outside "
        "put up the second touch instead. The difference is not subtle &mdash; "
        "across 1.3 million attacks, in system produced a 36.3% kill rate at .211, "
        "out of system 30.2% at .157.\n\n"
        "It is a **control, never a benchmark.** A hitter's in-system share "
        "correlates +0.25 with her own efficiency, so a low number marks someone "
        "getting worse balls, not someone heroically terminating garbage &mdash; "
        "grading it would simply reward whoever is fed best. What it earns her is "
        "credit: a hitter at 68% in system who hits .250 did more than one at 90% "
        "who hits .250, and the board could not otherwise tell them apart. It is "
        "hers rather than her team's &mdash; teammate correlation +0.06, only 8.6% "
        "of the variance explained by the team she plays for.\n\n"
        "**Ruled out &mdash; charted block quality.** The source publishes a blocking "
        "efficiency, and it does not repeat: once the team effect is removed, a "
        "player's year-over-year correlation is +0.26. Blocks per set is cruder and far "
        "more reliable."),
    "Middle blocker": (
        "**Graded on:** kills per set, hitting efficiency, blocks per set, attacks per "
        "set, aces per set.\n\n"
        "Attack volume is graded deliberately: a middle who gets set often is being "
        "trusted, and that is part of being good. A block assist counts as half a "
        "block, since two players share one.\n\n"
        "**In-system kill %.** In system means the designated setter delivered "
        "the ball; out of system the pass or dig was bad and a libero or an outside "
        "put up the second touch instead. The difference is not subtle &mdash; "
        "across 1.3 million attacks, in system produced a 36.3% kill rate at .211, "
        "out of system 30.2% at .157.\n\n"
        "It is a **control, never a benchmark.** A hitter's in-system share "
        "correlates +0.25 with her own efficiency, so a low number marks someone "
        "getting worse balls, not someone heroically terminating garbage &mdash; "
        "grading it would simply reward whoever is fed best. What it earns her is "
        "credit: a hitter at 68% in system who hits .250 did more than one at 90% "
        "who hits .250, and the board could not otherwise tell them apart. It is "
        "hers rather than her team's &mdash; teammate correlation +0.06, only 8.6% "
        "of the variance explained by the team she plays for.\n\n"
        "**Ruled out &mdash; charted block quality** (+0.26 year-over-year once the "
        "team effect is removed), and **hitting efficiency alone**. Middles post the "
        "highest efficiency of any position because they swing at the easiest balls; "
        "ranking on it alone would reward a middle who takes four safe swings a match "
        "over one carrying a real load."),
    "Setter": (
        "**Graded on:** assists per set, charted set quality, digs per set, aces per "
        "set, plus a small credit for a setter who attacks.\n\n"
        "**Set quality is the best-behaved number in this whole project.** Every set she "
        "makes is charted great / good / bad, and the rating is (2&times;great + good) "
        "&divide; total, on a 0&ndash;2 scale. It repeats at +0.78 year over year, and "
        "its teammate correlation is &minus;0.02 &mdash; knowing one setter's number "
        "tells you *nothing* about the other setter on her roster, which is exactly "
        "what you want and exactly what assist rate failed. It also tracks winning "
        "better than anything else here: +0.76 against team hitting efficiency, +0.64 "
        "against win percentage. It covers every primary setter in every season.\n\n"
        "**Bad set %** is shown beside it. A set the hitter can do little with happens "
        "3.4% of the time and repeats at +0.70 &mdash; a real mistake measure. The "
        "*charged* setting error is not: a double or a lift is called 364 times in the "
        "entire dataset against 4.75 million sets, the median setter commits none all "
        "season, and the rate barely repeats (+0.09). Scorers almost never call it.\n\n"
        "**Ruled out &mdash; assists per set attempt.** This is the one that stings, "
        "because it reads like the only measure of setting *quality* a box score "
        "offers: what share of her sets a hitter put away. It validates beautifully "
        "&mdash; +0.50 against team hitting efficiency, +0.43 against win percentage. "
        "It is a trap. Two setters on the same roster post nearly the same assist rate "
        "(+0.72, the highest correlation measured anywhere in this project), and a "
        "setter's own year-over-year signal falls to +0.09 once the team is removed. It "
        "tracks winning **because it is the team**: a setter on a good offence has a "
        "high assist rate because her hitters convert, and grading her on it credits "
        "her with their hitting.\n\n"
        "*An earlier version of this page said charted set quality was too thin to use, "
        "covering 6&ndash;7% of players. That was the wrong denominator &mdash; the "
        "source file lists everyone who ever touched a set, including hitters making an "
        "emergency one. Among actual setters it covers 68&ndash;90%, and 100% of "
        "primary setters.*\n\n"
        "Assists per set is kept alongside because it is demonstrably hers (teammate "
        "correlation &minus;0.70, since two setters split one job) and tracks winning "
        "at +0.53."),
    "Back row": (
        "**Graded on:** digs per set, charted dig quality, receptions per set, "
        "reception error rate, aces per set.\n\n"
        "Dig quality is the only charted touch metric that survived testing &mdash; "
        "teammate correlation +0.05, year-over-year +0.69 that does not move when the "
        "team effect is removed. Digs are graded off what the rally does next rather "
        "than off an opinion about the ball, which is likely why.\n\n"
        "**Why both volume and quality.** They measure different things, and the proof "
        "is blunt: among back-row players, digs per set and charted dig quality "
        "correlate **+0.001**. Knowing how many balls someone reached tells you nothing "
        "about what happened to them.\n\n"
        "**Ruled out &mdash; charted reception quality**, for the scorer bias described "
        "above. Passing is graded on charged errors instead: weaker, but at least it is "
        "the player's."),
}

ALL_BOARDS_NOTE = (
    "**Every board grades aces per set**, and it is the most reliable serving measure "
    "there is (.87 to .93 over a full season). It does not separate a good server from "
    "an aggressive one &mdash; aces and service errors per set correlate about +0.85, "
    "so serving is close to a single axis.\n\n"
    "**Ruled out &mdash; ace-to-service-error ratio.** The obvious way to reward "
    "balance, and it looked respectable at .63&ndash;.67. That number is an artifact of "
    "guarding the divide-by-zero: clipping errors at one orders every zero-error server "
    "by her ace count, so the ratio is secretly measuring volume. Written properly as a "
    "share it falls to .20&ndash;.33. Service errors, meanwhile, correlate &minus;0.05 "
    "with a team's point-score rate &mdash; missed serves cost almost nothing "
    "measurable, while aces are worth a good deal.\n\n"
    "**Players who never serve carry no serving benchmark rather than a zero.** Forty "
    "percent of middles and sixty percent of front-row hitters have a serving sub go in "
    "for them every rotation; scoring them zero would rank them on their coach's "
    "substitution pattern."
)


def metric_note(position: str | None) -> None:
    """What this board grades, and which obvious measure was tried and rejected."""
    body = METRIC_NOTES.get(position)
    label = ("What these boards measure, and what was ruled out" if body is None
             else f"What the {position.lower()} board measures, and what was ruled out")
    with st.expander(label):
        if body:
            st.markdown(body)
            st.markdown("---")
        st.markdown(ALL_BOARDS_NOTE)


def ask_panel(title: str, context: str, tables, key: str,
              glossary=None, limits=None, examples=(), limit: int | None = 300) -> None:
    """The download-and-ask panel at the foot of every page.

    Nothing is sent anywhere and no key is needed. The page packs what it is showing
    into one self-describing Markdown file and the reader takes it to whatever model
    they already use.
    """
    with st.expander("\U0001f9e0 Ask an LLM about this"):
        ex = (" \u2014 for example, " + " or ".join(f"*&ldquo;{e}&rdquo;*" for e in examples)
              if examples else "")
        st.markdown(L.HOWTO.replace("then ask it questions.",
                                    f"then ask it questions{ex}."),
                    unsafe_allow_html=True)
        md = L.build(title, context, tables, glossary, limits, limit)
        st.download_button("\u2b07  Download (.md)", md,
                           file_name=f"{L.slug(title)}.md", mime="text/markdown",
                           key=f"dl_{key}")
        st.caption(f"{len(md):,} characters \u00b7 fits in any current model's context.")


def team_picker(season: str, label: str, default: str | None, key: str) -> str:
    teams = sorted(D.team_seasons().query("season == @season").team.unique())
    idx = teams.index(default) if default in teams else 0
    return st.selectbox(label, teams, index=idx, key=key)


def season_frames(season: str, team: str, match_idx: int | None = None):
    """(season averages, one match, that match's label) for one team.

    match_idx indexes the team's schedule in date order; None means the most recent,
    which is what every view defaulted to before a match could be chosen.
    """
    tm = D.team_matches(season, team)
    if tm.empty:
        return None, None, None
    numeric = tm.select_dtypes("number").mean()
    i = -1 if match_idx is None else max(0, min(match_idx, len(tm) - 1))
    row = tm.iloc[i]
    return numeric, row, match_label(row)


def match_label(row) -> str:
    """'Sep 12 vs Wisconsin - W 3-1', short enough for a column header."""
    # built from parts rather than strftime("%b %-d"): the no-pad flag is a platform
    # extension and is not portable
    date = (f"{row.match_date:%b} {row.match_date.day}"
            if pd.notna(row.match_date) else "?")
    where = "at" if row.location == "away" else "vs"
    if pd.notna(row.get("sets_for")) and pd.notna(row.get("sets_against")):
        result = f"{'W' if row.won else 'L'} {int(row.sets_for)}-{int(row.sets_against)}"
    else:
        result = "W" if row.won else "L"
    return f"{date} {where} {row.opponent} \u00b7 {result}"


def match_picker(season: str, team: str, key: str) -> int | None:
    """Choose which of a team's matches to show. Defaults to the most recent."""
    tm = D.team_matches(season, team)
    if tm.empty:
        return None
    labels = [match_label(r) for _, r in tm.iterrows()]
    # Two matches can label identically -- same day, same opponent, same result, which
    # happens in tournaments. Selecting by label would then always return the first of
    # the pair, so number the repeats.
    seen: dict[str, int] = {}
    for i, lab in enumerate(labels):
        seen[lab] = seen.get(lab, 0) + 1
        if labels.count(lab) > 1:
            labels[i] = f"{lab}  (game {seen[lab]})"

    # most recent first: that is the match someone is usually here to look at
    order = list(range(len(labels)))[::-1]
    shown = [labels[i] for i in order]
    choice = st.selectbox(f"{team} match", shown, index=0, key=key)
    return order[shown.index(choice)]


# ---------------------------------------------------------------- comparison
def page_comparison(season: str, home: str, away: str) -> None:
    st.markdown(f'<h1 class="app">Stat <span class="accent">Comparison</span></h1>',
                unsafe_allow_html=True)
    h_avg, h_last, h_opp = season_frames(season, home)
    a_avg, a_last, a_opp = season_frames(season, away)
    if h_avg is None or a_avg is None:
        st.info("No graded matches for one of these teams in this season.")
        return

    rows = []
    for label, own, opp_col, kind in STAT_CATALOG:
        # a metric may format its match cell differently from its season cell
        last_kind, season_kind = kind if isinstance(kind, tuple) else (kind, kind)
        variants = [("off", own)] + ([("def / allowed", opp_col)] if opp_col else [])
        for suffix, col in variants:
            if col not in h_avg.index or col not in a_avg.index:
                continue
            hs, as_ = h_avg[col], a_avg[col]
            row_label = f"{label} &mdash; {suffix}" if opp_col else label
            # "better" is judged on the season column
            lower_better = (label in LOWER_IS_BETTER) ^ (suffix == "def / allowed")
            if pd.isna(hs) or pd.isna(as_):
                h_better = a_better = False
            elif lower_better:
                h_better, a_better = hs < as_, as_ < hs
            else:
                h_better, a_better = hs > as_, as_ > hs
            rows.append((row_label, fmt(h_last.get(col), last_kind),
                         fmt(hs, season_kind), h_better,
                         fmt(a_last.get(col), last_kind),
                         fmt(as_, season_kind), a_better))

    html = ['<table class="cmp"><thead>',
            f'<tr><th></th><th class="grp" colspan="2">{T.chip(home)}</th>'
            f'<th class="grp sep" colspan="2">{T.chip(away)}</th></tr>',
            f'<tr><th class="lab">Stat</th><th class="sub">Last ({h_opp})</th>'
            f'<th class="sub">Season</th><th class="sub sep">Last ({a_opp})</th>'
            f'<th class="sub">Season</th></tr></thead><tbody>']
    for label, hl, hsv, hb, al, asv, ab in rows:
        hcls = "num better" if hb else "num"
        acls = "num better" if ab else "num"
        html.append(f'<tr><td class="lab">{label}</td><td class="num">{hl}</td>'
                    f'<td class="{hcls}">{hsv}</td><td class="num sep">{al}</td>'
                    f'<td class="{acls}">{asv}</td></tr>')
    html.append("</tbody></table>")
    st.markdown("".join(html), unsafe_allow_html=True)
    st.markdown('<p class="sublabel">Green = better of the two on the season. '
                'Offense rows favor the higher value; allowed rows favor the lower.</p>',
                unsafe_allow_html=True)
    # The image is drawn from the same `rows` the table above was built from, so the
    # two cannot drift. Which side was better is colour on screen and is simply lost
    # here -- a still image has no good way to say it without a legend.
    PNG.button(
        st, pd.DataFrame([{"Stat": lab, f"{home} last": hl, f"{home} season": hsv,
                           f"{away} last": al, f"{away} season": asv}
                          for lab, hl, hsv, _, al, asv, _ in rows]),
        title=f"{home} vs {away} \u2014 {season}",
        subtitle=f"Last match: {home} {h_opp} \u00b7 {away} {a_opp}",
        filename=f"{PNG.slug(home)}_vs_{PNG.slug(away)}_{season}.png", key="png_cmp")
    ask_panel(
        f"Stat Comparison \u2014 {home} vs {away}, {season}",
        "Two teams' season averages side by side. Offense rows are the team's own value; "
        "'allowed' rows are what opponents managed against them. Hitting efficiency is "
        "(kills - errors) / attempts. Side-out % is the share of receive rallies won; "
        "point-score % is the share of serve rallies won.",
        [(f"{home}", h_avg.rename("value").to_frame().reset_index(), None),
         (f"{away}", a_avg.rename("value").to_frame().reset_index(), None)],
        "cmp",
        limits=["Season averages here are unadjusted for schedule strength; the Power "
                "Rankings page carries the opponent-adjusted version.",
                "First-ball side-out is null for 2026 \u2014 the current play-by-play feed "
                "is point-summary only and cannot reconstruct it."],
        examples=["where does this team actually win?", "which gap decides the match?"])


# ---------------------------------------------------------------- benchmarks
def page_benchmarks(season: str, home: str, away: str) -> None:
    st.markdown(f'<h1 class="app">The Volleyball <span class="accent">{GRADE_MAX}</span></h1>',
                unsafe_allow_html=True)
    st.markdown('<p class="sublabel">Seven benchmarks per match. Thresholds are the values '
                'that best separated winning from losing performances across 2021-2023, '
                'validated out of sample.</p>', unsafe_allow_html=True)

    # Where the season figure sits on each metric. Two options only, because the
    # two sides can be in different conferences: "conference" means each team is
    # ranked inside its own, not both inside one.
    hc, ac = D.team_conference(season, home), D.team_conference(season, away)
    conf_label = hc if hc and hc == ac else "conference"
    pool_choice = st.radio("Season rank", ["National", conf_label.title()],
                           horizontal=True, key="bench_pool")
    national = pool_choice == "National"
    pools = {t: D.metric_ranks(season, None if national else c)
             for t, c in ((home, hc), (away, ac))}

    def head_pool(conf: str | None) -> str:
        return "national" if national else (conf or "conference")

    def team_rank(pool, team: str, metric: str) -> int | None:
        """The team's rank on one metric, or None when it is not in the pool.

        A team under the five-match floor, or a metric the season file does not
        carry, leaves the cell unannotated rather than guessing at a rank.
        """
        if pool.empty or metric not in pool.columns or team not in pool.index:
            return None
        v = pool.at[team, metric]
        return None if pd.isna(v) else int(v)

    # one picker per side: the two teams have different schedules, so a single
    # opponent list cannot serve both. Each defaults to that team's most recent match.
    c1, c2 = st.columns(2)
    with c1:
        home_idx = match_picker(season, home, "bench_match_home")
    with c2:
        away_idx = match_picker(season, away, "bench_match_away")

    # a list, not a dict keyed by team: picking the same team on both sides is legal
    frames = [season_frames(season, home, home_idx), season_frames(season, away, away_idx)]
    if any(f[0] is None for f in frames):
        st.info("No graded matches for one of these teams in this season.")
        return

    html = ['<table class="cmp"><thead>',
            f'<tr><th></th><th class="grp" colspan="2">{T.chip(home)}</th>'
            f'<th class="grp sep" colspan="2">{T.chip(away)}</th></tr>',
            f'<tr><th class="lab">Benchmark</th>'
            f'<th class="sub">{frames[0][2]}</th>'
            f'<th class="sub">Season ({head_pool(hc)})</th>'
            f'<th class="sub sep">{frames[1][2]}</th>'
            f'<th class="sub">Season ({head_pool(ac)})</th></tr></thead><tbody>']

    # Collected alongside the HTML so the image cannot drift from the table. On
    # screen "cleared" is the pill colour; an image has no colour legend, so the
    # image spells it with a tick instead.
    bench_rows = []

    TICK, CROSS = "\u2713", "\u2717"

    def mark(text, met):
        if met is None:
            return text or "\u2014"
        return f"{text} {TICK if met else CROSS}"

    season_hits: dict[str, int] = {}
    for b in D.graded_benchmarks():
        metric, flag = b["metric"], b["flag_column"]
        kind = "dec3" if "efficiency" in b["label"] or "margin" in metric else "pct1"
        if metric in ("ace_to_err",):
            kind = "dec2"
        if metric == "won_set1":
            kind = "yn"   # the match cell is a result, not a rate
        # ... but a season of results is a rate again, so the two cells read differently
        # on this row alone: "Yes" for the match, "93%" for the season behind it.
        season_kind = "pct1" if metric == "won_set1" else kind
        cells, plain_cells = [], []
        for team, (avg, last, _) in zip((home, away), frames):
            last_met = None if pd.isna(last.get(flag)) else bool(last[flag])
            last_txt = fmt(last.get(metric), kind)
            cells.append(T.bench_pill(team, last_txt, last_met))
            plain_cells.append(mark(PNG.plain(last_txt), last_met))
            # The season cell is the season played as one long match: the team's own
            # average of the same quantity, judged against the same threshold. It used
            # to be the share of matches that cleared the benchmark, which answered a
            # different question and could not be compared with the cell beside it.
            val = avg.get(metric)
            season_txt = fmt(val, season_kind)
            season_met = None if pd.isna(val) else (
                val >= b["threshold"] if b["direction"] == "higher_is_better"
                else val <= b["threshold"])
            if season_met is not None:
                season_hits[team] = season_hits.get(team, 0) + int(season_met)
            rank = team_rank(pools[team], team, metric)
            cells.append(T.bench_pill(team, season_txt, season_met)
                         + T.rank_note(rank))
            plain_cells.append(mark(PNG.plain(season_txt), season_met)
                               + (f" ({rank})" if rank else ""))
        bench_rows.append({"Benchmark": b["label"],
                           f"{home} last": plain_cells[0], f"{home} season": plain_cells[1],
                           f"{away} last": plain_cells[2], f"{away} season": plain_cells[3]})
        html.append(f'<tr><td class="lab">{b["label"]}</td><td class="num">{cells[0]}</td>'
                    f'<td class="num">{cells[1]}</td><td class="num sep">{cells[2]}</td>'
                    f'<td class="num">{cells[3]}</td></tr>')

    totals = []
    for team, (avg, last, _) in zip((home, away), frames):
        # a benchmark with a missing input is not graded; show what it was graded out of
        of = int(last.graded_on) if pd.notna(last.get("graded_on")) else GRADE_MAX
        # The season total counts what the season's own numbers clear, to match the
        # column above it. The average grade per match is a different statistic and
        # lives on the team board as `grade`.
        totals.append((f"{int(last.grade)} / {of}",
                       f"{season_hits.get(team, 0)} / {GRADE_MAX}"))
    html.append(f'<tr><td class="lab"><b>Met (of {GRADE_MAX})</b></td>'
                f'<td class="num"><b>{totals[0][0]}</b></td><td class="num"><b>{totals[0][1]}</b></td>'
                f'<td class="num sep"><b>{totals[1][0]}</b></td>'
                f'<td class="num"><b>{totals[1][1]}</b></td></tr></tbody></table>')
    st.markdown("".join(html), unsafe_allow_html=True)
    bench_rows.append({"Benchmark": f"Met (of {GRADE_MAX})",
                       f"{home} last": totals[0][0], f"{home} season": totals[0][1],
                       f"{away} last": totals[1][0], f"{away} season": totals[1][1]})
    PNG.button(
        st, pd.DataFrame(bench_rows),
        title=f"The Volleyball {GRADE_MAX} \u2014 {home} vs {away}, {season}",
        subtitle=f"{frames[0][2]} \u00b7 {frames[1][2]}   "
                 f"(\u2713 cleared, \u2717 missed)",
        filename=f"v{GRADE_MAX}_{PNG.slug(home)}_vs_{PNG.slug(away)}_{season}.png",
        key="png_bm")
    st.markdown('<p class="sublabel">Both columns are the same quantity against the same '
                'threshold: one match on the left, the whole season on the right. The '
                'season figure is the team&rsquo;s average, so it can clear a benchmark '
                'the team misses in any given match and the other way round. &ldquo;Won '
                'set 1&rdquo; is the one row that has to read differently, because a '
                'season of yes-or-no results is a rate. The figure in parentheses is '
                'where the team&rsquo;s season average ranks on that metric, in '
                'whichever pool is picked above. Pick any match above &mdash; each '
                'side defaults to its most recent.</p>', unsafe_allow_html=True)
    ask_panel(
        f"The Volleyball {GRADE_MAX} \u2014 {home} vs {away}, {season}",
        f"Every team-match is scored against {GRADE_MAX} benchmarks and the grade is how "
        "many it cleared. Thresholds are empirical: each is the value that best separated "
        "winning from losing performances across 2021-2023, constrained so 30-70% of "
        "team-matches clear it, then validated out of sample on 2024. A team's profile is "
        "the share of its matches that cleared each one.",
        [("Benchmark definitions", pd.DataFrame(D.graded_benchmarks()),
          ["label", "phase", "direction", "threshold"]),
         (f"{home} \u2014 share of matches clearing each benchmark",
          D.benchmark_profile(season, home), None),
         (f"{away} \u2014 share of matches clearing each benchmark",
          D.benchmark_profile(season, away), None)],
        "bm",
        limits=["The grade describes how a team played; it is not a forecast.",
                "It is unadjusted, so a soft schedule inflates it. Ranking uses the "
                "opponent-adjusted rating instead.",
                "Season grade correlates about 0.95 with season win %, so at season level "
                "it largely restates the standings. Its value is per-match diagnosis."],
        examples=["which benchmark is this team missing most?",
                  "what broke in the last match?"])


# ------------------------------------------------------------------ rankings
def page_rankings(season: str, home: str, away: str) -> None:
    st.markdown('<h1 class="app">Power <span class="accent">Rankings</span></h1>',
                unsafe_allow_html=True)
    c1, c2 = st.columns([2, 1])
    conf = c1.selectbox("Conference", ["All D1"] + D.conferences(season))
    min_m = c2.slider("Min matches", 5, 30, 5)

    r = D.rankings(season, None if conf == "All D1" else conf, min_m)
    if r.empty:
        st.info("No teams match that filter.")
        return
    rating_note()
    st.markdown('<p class="sublabel">The Power Ranking blends two opponent-adjusted '
                'models with each contributing equally to the ranking: a season-long ridge '
                'regression model and an Elo that carries last season and weights recent '
                'matches more. Ranks stay national when a conference is selected.</p>',
                unsafe_allow_html=True)

    html = ['<div class="scroller"><table class="grid"><thead><tr><th>Rank</th><th>Team</th><th>Record</th>'
            '<th>Conference</th><th style="text-align:right">Rating</th>'
            '<th style="text-align:right">Offense</th><th style="text-align:right">Defense</th>'
            '<th style="text-align:right">Elo</th>'
            f'<th style="text-align:right">Grade /{GRADE_MAX}</th></tr></thead><tbody>']
    png_rows = []
    for _, row in r.iterrows():
        hl = ' class="hl"' if row.team in (home, away) else ""
        rec = f"{int(row.wins)}-{int(row.losses)}" if pd.notna(row.wins) else "&mdash;"
        grade = f"{row.grade:.2f}" if pd.notna(row.grade) else "&mdash;"
        elo = f"{row.elo:,.0f}" if pd.notna(getattr(row, "elo", None)) else "&mdash;"
        html.append(
            f'<tr{hl}><td class="n">{int(row.rank_composite)}</td><td>{T.chip(row.team, ".85rem")}</td>'
            f'<td>{rec}</td><td>{row.conference or ""}</td>'
            f'<td class="n">{row.rating_composite:+.1f}</td>'
            f'<td class="n">{row.rating_off:+.1f}</td>'
            f'<td class="n">{row.rating_def:+.1f}</td>'
            f'<td class="n">{elo}</td><td class="n">{grade}</td></tr>')
        png_rows.append({"Rank": int(row.rank_composite), "Team": row.team,
                         "Record": PNG.plain(rec), "Conference": row.conference or "",
                         "Rating": f"{row.rating_composite:+.1f}",
                         "Offense": f"{row.rating_off:+.1f}",
                         "Defense": f"{row.rating_def:+.1f}",
                         "Elo": PNG.plain(elo), f"Grade /{GRADE_MAX}": PNG.plain(grade)})
    html.append("</tbody></table></div>")
    st.markdown("".join(html), unsafe_allow_html=True)
    PNG.button(
        st, pd.DataFrame(png_rows),
        title=f"Power Rankings \u2014 {season}"
              + ("" if conf == "All D1" else f", {conf}"),
        subtitle="50/50 blend of a season-long ridge rating and Elo. "
                 f"Ranks are national. Minimum {min_m} matches.",
        filename=f"power_rankings_{season}"
                 + ("" if conf == "All D1" else f"_{PNG.slug(conf)}") + ".png",
        key="png_pwr", max_rows=25,
        highlight_rows=[i for i, x in enumerate(png_rows) if x["Team"] in (home, away)])
    ask_panel(
        f"Power Rankings \u2014 {season}" + ("" if conf == "All D1" else f", {conf}"),
        "Team ratings from three opponent-adjusted measures, blended 48% ridge / 40% Elo / 12% strength of schedule. "
        "MODEL 1, the ridge: one regression over every team-match, with side-out rate as "
        "the currency \u2014 sideout_pct(i receiving against j) = mu + off_i - def_j. It "
        "is centred so an average D1 team is 0.0, in percentage points of side-out rate, "
        "so rating_off '+6.1' means six more side-outs per hundred receive rallies than an "
        "average team would manage against the same opponents. rating_overall = off + def. "
        "It solves the whole schedule at once but has no memory: every season starts from "
        "zero and an August match counts like a December one. "
        "MODEL 2, Elo: sequential, 400-point logistic scale, updated after every match, "
        "with margin entering through the K multiplier as the winner's share of all "
        "rallies. It carries 95% of last season forward and weights recent matches more, "
        "but updates one match at a time and never sees the schedule whole. "
        "THE BLEND: both ratings are standardised within the season, averaged 50/50, then "
        "rescaled to the ridge's spread \u2014 so rating_composite is read like "
        "rating_overall but is not literally side-outs per hundred. The 50/50 weight was "
        "fitted, not chosen: trained on three seasons and tested on the fourth it came "
        "back 52%, 49%, 50% and 49% Elo. Strength of schedule is reported (sos, rank_sos) but carries NO weight in the rating: the ridge already adjusts for opponents, and a "
        "schedule term on top changed 424 picks out of 12,508 for a net of zero extra "
        "correct. Ranks stay national when a conference is selected, and rank_composite "
        "is what the board is sorted by.",
        [("Team ratings", r, ["rank_composite", "team", "conference", "wins", "losses",
                              "rating_composite", "rating_overall", "rank_overall",
                              "elo", "rank_elo", "sos", "rank_sos", "rating_off",
                              "rating_def", "grade", "graded_matches"])],
        "pwr",
        glossary={"rating_composite": "the 50/50 blend the board is ranked by",
                  "rating_overall": "the ridge component alone, = off + def",
                  "elo": "the Elo component alone; league mean is 1500, sd about 365",
                  "sos": "mean rating_overall of the opponents played; NOT in the rating",
                  "rank_sos": "national rank by schedule difficulty, 1 = hardest",
                  "rating_off": "side-out ability when receiving (ridge)",
                  "rating_def": "suppressing the opponent's side-out (ridge)",
                  "grade": f"mean benchmark count out of {GRADE_MAX}, unadjusted"},
        limits=["Ridge shrinks teams with short or lopsided schedules toward average.",
                "The grade column is unadjusted and will disagree with the rating for "
                "teams on very soft or very hard schedules. That disagreement is the "
                "reason both are shown.",
                "Early in a season the two halves disagree most, because Elo is still "
                "mostly last season's team while the ridge knows only this one. The "
                "weight is held flat all season: a sliding weight was fitted and tested "
                "and predicted no better.",
                "The composite is a rank-ordering device. Read rating_off and rating_def "
                "when you want a number that is literally side-outs per hundred."],
        examples=["who is underrated by their record?",
                  "is this conference strong on offense or defense?"])



# ------------------------------------------------------------------- schedule
def schedule_note() -> None:
    """Why schedule has a page of its own rather than a share of the rating."""
    with st.expander("What this measures, and why it is not in the Power Ranking"):
        st.markdown(
            "**SOS is the mean rating of the teams a side actually played**, in the "
            "ridge model's own units. A +12 schedule means the average opponent was "
            "twelve points of side-out rate better than a typical D1 team. Every match "
            "counts once, so playing someone strong twice counts twice, and opponents "
            "with no rating of their own drop out of the average rather than being "
            "scored as average.\n\n"
            "**It deliberately carries no weight in the Power Ranking.** The ridge half "
            "of that rating already solves every team against every opponent at the same "
            "time, so who you played is inside the number before schedule is mentioned. "
            "Bolting a schedule term on top was tested properly: fitted across four "
            "seasons it wanted about 12%, and it did improve calibration. But across "
            "12,508 out-of-sample forecasts it changed 424 picks for a net of **zero** "
            "extra correct, and moved no team into or out of the top 25. Counting "
            "schedule twice to move nothing is a bad trade, so it lives here instead.\n\n"
            "**Read it against the rating, not on its own.** A hard schedule is not an "
            "achievement and an easy one is not a crime. The pair is what tells you "
            "something: a good rating on a hard schedule is the real thing, and a good "
            "record on an easy one is worth a second look.\n\n"
            "**The conference table has two columns for a reason.** A league can look "
            "hard because its own members are strong and play each other, or because it "
            "reached outside for tough non-conference matches. The gap between mean "
            "schedule and mean rating separates those. A negative gap means the league "
            "is stronger than the schedules its teams actually face."
        )


def page_schedule(season: str, home: str, away: str) -> None:
    st.markdown('<h1 class="app">Strength of <span class="accent">Schedule</span></h1>',
                unsafe_allow_html=True)
    c1, c2 = st.columns([2, 1])
    conf = c1.selectbox("Conference", ["All D1"] + D.conferences(season), key="sosconf")
    scope = c2.selectbox("Show", ["Top 50", "Selected teams only", "Everyone"],
                         key="sosscope")

    r = D.schedule_strength(season, None if conf == "All D1" else conf)
    if r.empty:
        st.info("No schedule data for that season yet.")
        return
    schedule_note()
    st.markdown('<p class="sublabel">Mean rating of the opponents each team actually '
                'played, in points of side-out rate against an average D1 team. This is '
                'reported, not scored: the Power Ranking already adjusts for opponents, '
                'so schedule is not counted again there. Ranks stay national when a '
                'conference is selected.</p>', unsafe_allow_html=True)

    if scope == "Selected teams only":
        r = r[r.team.isin([home, away])]
    elif scope == "Top 50":
        r = r.head(50)

    html = ['<div class="scroller"><table class="grid"><thead><tr><th>SOS rank</th>'
            '<th>Team</th><th>Record</th><th>Conference</th>'
            '<th style="text-align:right">SOS</th>'
            '<th style="text-align:right">Matches</th>'
            '<th style="text-align:right">Rating</th>'
            '<th style="text-align:right">Power rank</th></tr></thead><tbody>']
    png_rows = []
    for _, row in r.iterrows():
        hl = ' class="hl"' if row.team in (home, away) else ""
        rec = f"{int(row.wins)}-{int(row.losses)}" if pd.notna(row.wins) else "&mdash;"
        pw = int(row.rank_composite) if pd.notna(row.rank_composite) else "&mdash;"
        html.append(
            f'<tr{hl}><td class="n">{int(row.rank_sos)}</td>'
            f'<td>{T.chip(row.team, ".85rem")}</td><td>{rec}</td>'
            f'<td>{row.conference or ""}</td>'
            f'<td class="n">{row.sos:+.1f}</td>'
            f'<td class="n">{int(row.sos_matches)}</td>'
            f'<td class="n">{row.rating_composite:+.1f}</td>'
            f'<td class="n">{pw}</td></tr>')
        png_rows.append({"SOS rank": int(row.rank_sos), "Team": row.team,
                         "Record": PNG.plain(rec), "Conference": row.conference or "",
                         "SOS": f"{row.sos:+.1f}", "Matches": int(row.sos_matches),
                         "Rating": f"{row.rating_composite:+.1f}",
                         "Power rank": PNG.plain(str(pw))})
    html.append("</tbody></table></div>")
    st.markdown("".join(html), unsafe_allow_html=True)
    PNG.button(st, pd.DataFrame(png_rows),
               title=f"Strength of Schedule \u2014 {season}"
                     + ("" if conf == "All D1" else f", {conf}"),
               subtitle="Mean opponent rating in points of side-out rate. "
                        "Ranks are national.",
               filename=f"schedule_{season}"
                        + ("" if conf == "All D1" else f"_{PNG.slug(conf)}") + ".png",
               key="png_sos", max_rows=50,
               highlight_rows=[i for i, x in enumerate(png_rows)
                               if x["Team"] in (home, away)])

    st.subheader(f"{home}'s schedule")
    sched = D.team_schedule(season, home)
    if sched.empty:
        st.info("No matches for that team in this season.")
    else:
        sh = ['<div class="scroller"><table class="grid"><thead><tr><th>Opponent</th>'
              '<th style="text-align:right">Their rating</th>'
              '<th style="text-align:right">Their rank</th>'
              '<th>Date</th><th>Result</th></tr></thead><tbody>']
        for _, x in sched.iterrows():
            res = ("W" if x.won else "L") + f" {int(x.sets_for)}-{int(x.sets_against)}"
            rk = int(x.opp_rank) if pd.notna(x.opp_rank) else "&mdash;"
            rt = f"{x.opp_rating:+.1f}" if pd.notna(x.opp_rating) else "&mdash;"
            sh.append(f'<tr><td>{T.chip(x.opponent, ".85rem")}</td>'
                      f'<td class="n">{rt}</td><td class="n">{rk}</td>'
                      f'<td>{pd.to_datetime(x.match_date):%b %d}</td>'
                      f'<td>{res}</td></tr>')
        sh.append("</tbody></table></div>")
        st.markdown("".join(sh), unsafe_allow_html=True)
        st.markdown('<p class="sublabel">Sorted by opponent strength. The mean of the '
                    '&ldquo;their rating&rdquo; column is this team&rsquo;s SOS.</p>',
                    unsafe_allow_html=True)

    st.subheader("By conference")
    cs = D.conference_schedule(season)
    if not cs.empty:
        ch = ['<div class="scroller"><table class="grid"><thead><tr><th>Conference</th>'
              '<th style="text-align:right">Teams</th>'
              '<th style="text-align:right">Mean SOS</th>'
              '<th style="text-align:right">Mean rating</th>'
              '<th style="text-align:right">Gap</th></tr></thead><tbody>']
        for _, x in cs.iterrows():
            ch.append(f'<tr><td>{x.conference}</td><td class="n">{int(x.teams)}</td>'
                      f'<td class="n">{x.sos:+.1f}</td>'
                      f'<td class="n">{x.rating:+.1f}</td>'
                      f'<td class="n">{x.gap:+.1f}</td></tr>')
        ch.append("</tbody></table></div>")
        st.markdown("".join(ch), unsafe_allow_html=True)
        st.markdown('<p class="sublabel">Gap is mean schedule minus mean rating. '
                    'Negative means the league is stronger than the schedules its own '
                    'teams face, which is what a pile of soft non-conference looks '
                    'like. Positive means its teams play up.</p>',
                    unsafe_allow_html=True)

    ask_panel(
        f"Strength of Schedule \u2014 {season}"
        + ("" if conf == "All D1" else f", {conf}"),
        "Schedule difficulty per team. SOS is the mean rating_overall of the opponents a "
        "team actually played, in the ridge model's units: percentage points of side-out "
        "rate against an average D1 team, centred so an average team is 0.0. Every match "
        "counts once, so a repeated opponent counts twice; opponents with no rating are "
        "excluded from the mean rather than treated as average. IMPORTANT: SOS carries "
        "no weight in the Power Ranking. The ridge model there already solves every team "
        "against every opponent simultaneously, so schedule is inside that rating "
        "already. A schedule term was fitted on top and tested, and although it wanted "
        "about 12% and improved calibration, it changed 424 picks out of 12,508 "
        "out-of-sample forecasts for a net of zero extra correct and moved nobody in or "
        "out of the top 25. The conference table's gap column is mean SOS minus mean "
        "rating for that league.",
        [("Schedule strength", r, ["rank_sos", "team", "conference", "wins", "losses",
                                   "sos", "sos_matches", "rating_composite",
                                   "rank_composite", "rating_overall", "grade"]),
         (f"{home} \u2014 every opponent played", D.team_schedule(season, home), None),
         ("By conference", D.conference_schedule(season), None)],
        "sos",
        glossary={"sos": "mean rating of the opponents played, side-out points",
                  "sos_matches": "how many of a team's matches had a rated opponent",
                  "rating_composite": "the Power Ranking rating, for comparison",
                  "gap": "mean SOS minus mean rating, by conference"},
        limits=["Schedule is descriptive. A hard one is not an achievement and an easy "
                "one is not a crime; read it next to the rating.",
                "It is the noisiest thing on this site early in a season, because it is "
                "an average of other teams' ratings and those are themselves unsettled.",
                "Opponents outside D1 carry no rating and drop out of the mean, so a "
                "team with several of them is averaged over fewer matches. The Matches "
                "column says how many counted.",
                "A conference's mean SOS is dragged toward its own strength once league "
                "play starts, because most of its matches are against itself."],
        examples=["who has the best record against nobody?",
                  "which conference actually plays up?"])


# ----------------------------------------------------------------- players
# What each board shows beyond rank / player / team / sets / rating. The graded
# metrics come first in the order they are graded, then a little context.
PLAYER_COLUMNS = {
    "Six-rotation hitter": [("K/set", "kills_per_set", "dec2"), ("Hit%", "hit_pct", "dec3"),
                       ("Hit% adj", "hit_pct_pass", "dec3"),
                       ("Rec/set", "receptions_per_set", "dec2"),
                       ("Rec err", "reception_err_rate", "pct1"),
                       ("Digs/set", "digs_per_set", "dec2"),
                       ("In-sys%", "in_system_kill_pct", "pct1"),
                       ("Aces/set", "aces_per_set", "dec2")],
    "Middle blocker": [("K/set", "kills_per_set", "dec2"), ("Hit%", "hit_pct", "dec3"),
                       ("Blk/set", "blocks_per_set", "dec2"),
                       ("Att/set", "attacks_per_set", "dec2"),
                       ("In-sys%", "in_system_kill_pct", "pct1"),
                       ("Aces/set", "aces_per_set", "dec2")],
    "Front-row hitter": [("K/set", "kills_per_set", "dec2"), ("Hit%", "hit_pct", "dec3"),
                 ("Blk/set", "blocks_per_set", "dec2"),
                 ("Att/set", "attacks_per_set", "dec2"),
                 ("Rec/set", "receptions_per_set", "dec2"),
                 ("In-sys%", "in_system_kill_pct", "pct1"),
                 ("Aces/set", "aces_per_set", "dec2")],
    "Setter": [("Ast/set", "assists_per_set", "dec2"),
               ("Set qual", "set_rating", "dec2"),
               ("Bad set%", "set_bad_pct", "pct1"),
               ("Digs/set", "digs_per_set", "dec2"),
               ("Aces/set", "aces_per_set", "dec2"), ("K/set", "kills_per_set", "dec2")],
    "Back row": [("Digs/set", "digs_per_set", "dec2"),
                 ("Dig qual", "dig_rating", "dec2"),
                 ("Rec/set", "receptions_per_set", "dec2"),
                 ("Rec err", "reception_err_rate", "pct1"),
                 ("Aces/set", "aces_per_set", "dec2")],
}


# Shown when the two pin boards are read together: the metrics both are graded on,
# plus the one each is graded on alone (reception error for the six-rotation hitter,
# blocks for the front-row one) so a reader can see why they are scored differently.
PIN_COLUMNS = [("K/set", "kills_per_set", "dec2"), ("Hit%", "hit_pct", "dec3"),
               ("Blk/set", "blocks_per_set", "dec2"),
               ("Rec/set", "receptions_per_set", "dec2"),
               ("Digs/set", "digs_per_set", "dec2"),
               ("In-sys%", "in_system_kill_pct", "pct1"),
               ("Aces/set", "aces_per_set", "dec2")]

TEAM_COLUMNS = [("K/set", "kills_per_set", "dec2"), ("Hit%", "hit_pct", "dec3"),
                ("Blk/set", "blocks_per_set", "dec2"), ("Digs/set", "digs_per_set", "dec2"),
                ("Rec/set", "receptions_per_set", "dec2"),
                ("Ast/set", "assists_per_set", "dec2"),
                ("Aces/set", "aces_per_set", "dec2")]


# The all-positions board is the widest thing on the site, and "Six-rotation hitter"
# spelled out in every row is what pushes it over the frame. The board is sorted and
# grouped by position anyway, so the column is a marker rather than a label.
POS_SHORT = {"Six-rotation hitter": "6-rot", "Front-row hitter": "Front row",
             "Middle blocker": "Middle", "Setter": "Setter", "Back row": "Back row"}


def sort_key(v) -> str:
    """The value a cell sorts on, kept out of the text it displays.

    A reader wants to see "53-326" and "18/49"; a sorter wants one number. Emitting
    both means the JS never parses display text, so a band, a chip or an em-dash sorts
    by what it means rather than by how it reads.
    """
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) or pd.isna(v) else str(v)



def player_png_df(r, cols, show_position: bool = False) -> pd.DataFrame:
    """The same board player_table draws, as a frame of display strings for the image.

    Kept next to player_table deliberately: the two build the same columns from the
    same specs, so a change to one that is not made to the other is visible in a
    single screenful rather than hiding in another file.
    """
    out = []
    for _, row in r.iterrows():
        d = {"Rank": int(row.rank_in_position) if pd.notna(row.rank_in_position) else "\u2014",
             "In conf": (f"{int(row.rank_in_conference)}/{int(row.players_in_conference)}"
                         if pd.notna(row.rank_in_conference) else "\u2014"),
             "Player": row.player}
        if show_position:
            d["Pos"] = row.position
        d["Team"] = row.team
        d["Conference"] = row.conference or ""
        d["Sets"] = PNG.plain(fmt(row.get("sets"), "dec1"))
        d["Rating"] = PNG.plain(fmt(row.get("rating"), "dec1"))
        for lab, c, k in cols:
            d[lab] = PNG.plain(fmt(row.get(c), k))
        out.append(d)
    return pd.DataFrame(out)


def player_table(r, cols, home: str, away: str, show_position: bool = False) -> str:
    """The ranked-player table. One renderer for the position boards and the team view."""
    head = "".join(f'<th class="srt" data-t="n" style="text-align:right">{lab}</th>'
                   for lab, _, _ in cols)
    pos_h = '<th class="srt" data-t="s">Pos</th>' if show_position else ""
    html = ['<div class="scroller"><table class="grid"><thead><tr>'
            '<th class="srt" data-t="n">Rank</th>'
            '<th class="srt" data-t="n" style="text-align:right">In conf</th>'
            '<th class="srt" data-t="s">Player</th>'
            f'{pos_h}<th class="srt" data-t="s">Team</th>'
            '<th class="srt" data-t="s">Conference</th>'
            '<th class="srt" data-t="n" style="text-align:right">Sets</th>'
            '<th class="srt" data-t="n" style="text-align:right">Rating</th>'
            f'{head}</tr></thead><tbody>']
    for _, row in r.iterrows():
        hl = ' class="hl"' if row.team in (home, away) else ""
        rank = int(row.rank_in_position) if pd.notna(row.rank_in_position) else "&mdash;"
        cr = (f'{int(row.rank_in_conference)}/{int(row.players_in_conference)}'
              if pd.notna(row.rank_in_conference) else "&mdash;")
        pos_c = (f'<td class="ph" data-s="{row.position}">'
                 f'{POS_SHORT.get(row.position, row.position)}</td>'
                 if show_position else "")
        cells = "".join(
            f'<td class="n" data-s="{sort_key(row.get(c))}">{fmt(row.get(c), k)}</td>'
            for _, c, k in cols)
        html.append(
            f'<tr{hl}><td class="n" data-s="{sort_key(row.rank_in_position)}">{rank}</td>'
            f'<td class="n" data-s="{sort_key(row.rank_in_conference)}">{cr}</td>'
            f'<td class="pl" data-s="{row.player}" title="{row.player}">'
            f'<b>{row.player}</b></td>{pos_c}'
            f'<td data-s="{row.team}">{T.chip(row.team, ".85rem")}</td>'
            f'<td data-s="{row.conference or ""}">{row.conference or ""}</td>'
            f'<td class="n" data-s="{sort_key(row.sets)}">{row.sets:.0f}</td>'
            f'<td class="n" data-s="{sort_key(row.rating)}">{row.rating:.1f}</td>'
            f'{cells}</tr>')
    html.append("</tbody></table></div>")
    return "".join(html)


SORT_JS = """
<script>
// Click a header to sort. Lives in a component iframe because st.markdown strips
// <script>; the trade is that this table cannot see the page's CSS, so the theme is
// inlined above. Rows carry data-s, so nothing here parses display text.
document.querySelectorAll('table.grid th.srt').forEach(function (th, i) {
  th.addEventListener('click', function () {
    var table = th.closest('table');
    var body = table.tBodies[0];
    var numeric = th.dataset.t === 'n';
    var wasAsc = th.classList.contains('asc');
    // Rank-like columns read best smallest-first; everything else biggest-first.
    var asc = th.classList.contains('asc') || th.classList.contains('desc')
        ? !wasAsc : (numeric ? i < 3 : true);
    table.querySelectorAll('th.srt').forEach(function (o) {
      o.classList.remove('asc', 'desc');
    });
    th.classList.add(asc ? 'asc' : 'desc');
    var rows = Array.prototype.slice.call(body.rows);
    rows.sort(function (a, b) {
      var x = a.cells[i] ? a.cells[i].dataset.s : '';
      var y = b.cells[i] ? b.cells[i].dataset.s : '';
      // A blank is "not measured", never "worst" -- it sits at the bottom either way.
      if (x === '' && y === '') return 0;
      if (x === '') return 1;
      if (y === '') return -1;
      var c = numeric ? (parseFloat(x) - parseFloat(y))
                      : x.localeCompare(y, undefined, {sensitivity: 'base'});
      return asc ? c : -c;
    });
    rows.forEach(function (r) { body.appendChild(r); });
  });
});
</script>
"""


ROW_PX = 26          # one line plus padding, measured in the rendered component
HEAD_PX = 24         # one line; the widened container means names no longer wrap
VISIBLE_ROWS = 50    # show the whole table up to here, then scroll inside the frame


FIT_JS = """
<script>
// Size the frame to what actually rendered, rather than to a guess made server-side.
// Row height is not a constant: it depends on which board is showing and on whether a
// player's name wrapped, and the boards here range from 26px rows to 53px. Measuring
// is the only way to get a frame that is exactly as tall as its table on every board.
(function () {
  function fit() {
    var sc = document.querySelector('.scroller');
    var t = sc && sc.querySelector('table.grid');
    if (!t) return;
    var head = t.querySelector('thead');
    var rows = t.querySelectorAll('tbody tr');
    var headH = head ? head.getBoundingClientRect().height : 0;
    var n = rows.length;
    var shown = Math.min(n, VISIBLE_ROWS);
    // Sum the rows actually shown instead of multiplying one row's height, so a board
    // where two names wrap and the rest do not still comes out right.
    var bodyH = 0;
    for (var i = 0; i < shown; i++) bodyH += rows[i].getBoundingClientRect().height;
    var total = Math.ceil(headH + bodyH) + 2;
    sc.style.maxHeight = total + 'px';
    // Only past VISIBLE_ROWS is a vertical scrollbar wanted; below it the frame is the
    // table and there is nothing to scroll.
    sc.style.overflowY = (n > VISIBLE_ROWS) ? 'auto' : 'hidden';
    if (window.parent !== window) {
      window.parent.postMessage({isStreamlitMessage: true,
                                 type: 'streamlit:setFrameHeight',
                                 height: total}, '*');
    }
  }
  fit();
  window.addEventListener('load', fit);
  window.addEventListener('resize', fit);
  setTimeout(fit, 60);
  setTimeout(fit, 400);
})();
</script>
"""


def sortable(html: str, rows: int) -> None:
    """Render a grid table as a component so its headers can be clicked to sort.

    Two rules about scrollbars, both deliberate.

    Vertically the frame is the table: a six-row board is six rows tall and nothing
    scrolls, and only past VISIBLE_ROWS does it scroll inside the frame under its sticky
    header rather than stretching the page to two thousand rows. The height is measured
    in the browser by FIT_JS, not computed here, because row height is not a constant --
    it runs from 26px to 53px across these boards depending on the columns and on whether
    a name wrapped. The height passed below is only a starting value for the first paint.

    Horizontally there is never a scrollbar, which means the table has to be made to FIT
    rather than clipped: the component tightens its own padding and type and lets both
    column names and cells wrap, so the widest board comes in under the frame. overflow-x
    is hidden as a backstop, not as the mechanism.
    """
    shown = min(max(rows, 1), VISIBLE_ROWS)
    # Fifty rows of a 1px rounding error is half a row of clipping, so the capped case
    # gets a little headroom. It costs nothing: FIT_JS caps the scroller at exactly
    # fifty rows, and any slack left over is below the scrollbar, not inside it.
    inner = HEAD_PX + shown * ROW_PX + 4 + (36 if rows > VISIBLE_ROWS else 0)
    components.html(
        T.CSS
        + f'<style>body{{margin:0;background:{T.BG};color:{T.TEXT};font-family:{T.FONT}}}'
          f'.scroller{{max-height:{inner}px;overflow-x:hidden;overflow-y:auto;'
          f'scrollbar-width:thin}}'
          # Wide boards only fit because of these. Column names wrap instead of forcing a
          # column as wide as its longest word, cells wrap too, padding comes down from
          # 10px, and the type drops a step. Without them the widest board overflows and
          # the browser puts back the horizontal scrollbar this exists to remove.
          'table.grid{font-size:.73rem;table-layout:auto}'
          'table.grid th.srt{white-space:normal}'
          'table.grid th{padding:5px 5px;vertical-align:bottom}'
          'table.grid td{padding:4px 5px;white-space:nowrap}'
          # One 29-character name ("Maria Eduarda Pereira Tonella") is enough to
          # push the full board past the frame, and it only appears once you show
          # every player. Cap the column and ellipsize; the full name is on hover.
          'table.grid td.pl{max-width:170px;overflow:hidden;text-overflow:ellipsis}'
          # The team chip sets its own size inline, so only !important reaches it. It is
          # the widest unbreakable thing in a row ("Southern California" cannot wrap and
          # still look like a pill), which makes it the column that decides whether the
          # whole table fits.
          'table.grid td span{font-size:.74rem!important;padding:.1rem .4rem!important}'
          '</style>'
        + html
        + f'<script>var VISIBLE_ROWS={VISIBLE_ROWS};</script>'
        + SORT_JS + FIT_JS,
        height=inner + 2, scrolling=False)


def page_players(season: str, home: str, away: str) -> None:
    st.markdown('<h1 class="app">Position <span class="accent">Rankings</span></h1>',
                unsafe_allow_html=True)
    pb = D.player_benchmarks()
    positions = [D.ALL_POSITIONS, D.PIN_HITTERS] + D.positions()
    c1, c2, c3 = st.columns([1.3, 1.2, 1.2])
    position = c1.selectbox("Position", positions,
                            index=positions.index("Outside hitter")
                            if "Outside hitter" in positions else 0)
    conf = c2.selectbox("Conference", ["All D1"] + D.player_conferences(season), key="pconf")
    every = position == D.ALL_POSITIONS
    pins = position == D.PIN_HITTERS
    scope_opts = (["Selected teams only", "One team", "Top 25 per position", "Everyone"]
                  if every else
                  ["Top 50", "Top 100", "Selected teams only", "Everyone"])
    scope = c3.selectbox("Show", scope_opts, key="pscope")

    conference = None if conf == "All D1" else conf
    if pins:
        r = D.pin_hitters(season, conference)
        if scope == "Selected teams only":
            r = r[r.team.isin([home, away])]
        elif scope == "Top 50":
            r = r.head(50)
        elif scope == "Top 100":
            r = r.head(100)
        cols, show_pos = PIN_COLUMNS, True
        metric_note(None)
        pin_split_note()
        st.markdown(
            f'<p class="sublabel">Both pin boards in one table, interleaved by rank. '
            f'Each player is still rated on <em>her own</em> board and against her own '
            f'benchmarks &mdash; a six-rotation hitter on passing and digging, a '
            f'front-row hitter on blocking &mdash; because that is what each is actually '
            f'asked to do. Nothing here re-ranks anyone, so two rows can show the same '
            f'rating and not be comparable. The position column says which board a '
            f'rating came from, and it is the thing to read first. Minimum '
            f'{pb["min_sets"]} sets, and in {pb["recency_rule"]["current_season"]} at '
            f'least one set in the team&rsquo;s last three matches.</p>',
            unsafe_allow_html=True)
    elif every:
        team = None
        if scope == "One team":
            teams = D.player_teams(season)
            team = st.selectbox("Team", teams,
                                index=teams.index(home) if home in teams else 0, key="pteam")
        r = D.all_positions(season, conference, team)
        if scope == "Selected teams only":
            r = r[r.team.isin([home, away])]
        elif scope == "Top 25 per position":
            r = r.groupby("position", group_keys=False).head(25)
        cols, show_pos = TEAM_COLUMNS, True
        metric_note(None)
        pin_split_note()
        who = team or (f"{home} and {away}" if scope == "Selected teams only" else "D1")
        st.markdown(
            f'<p class="sublabel">Every ranked {who} player in {season}, all five '
            f'positions. Rank and rating are national and <em>within her own position</em> '
            f'&mdash; the boards grade different jobs, so a setter&rsquo;s 92 and a '
            f'middle&rsquo;s 92 are not the same 92, and the rows are not a pecking order. '
            f'&ldquo;In conf&rdquo; is the same rank taken inside her conference. Minimum '
            f'{pb["min_sets"]} sets, and in {pb["recency_rule"]["current_season"]} at '
            f'least one set in the team&rsquo;s last three matches.</p>',
            unsafe_allow_html=True)
    else:
        r = D.player_rankings(season, position, conference)
        if scope == "Selected teams only":
            r = r[r.team.isin([home, away])]
        elif scope == "Top 50":
            r = r.head(50)
        elif scope == "Top 100":
            r = r.head(100)
        cols, show_pos = PLAYER_COLUMNS.get(position, []), False
        metric_note(position)
        if position in PIN_BOARDS:
            pin_split_note()
        graded = ", ".join(x["label"].lower() for x in pb["groups"].get(position, []))
        bonus = (" Setters who attack carry a small credit on kills per set."
                 if position == "Setter" else "")
        st.markdown(
            f'<p class="sublabel">Rating is the mean percentile on {graded}, computed on '
            f'values adjusted for the opponents she actually faced, against fixed '
            f'2022&ndash;2025 reference distributions &mdash; so it means the same thing in '
            f'every season.{bonus} The benchmark count beside it is deliberately '
            f'<em>un</em>adjusted, the same split the team pages make between the grade and '
            f'the power rating. Minimum {pb["min_sets"]} sets, and in '
            f'{pb["recency_rule"]["current_season"]} at least one set in the team&rsquo;s '
            f'last three matches. Ranks stay national under every filter.</p>',
            unsafe_allow_html=True)
    if r.empty:
        st.info("Nobody matches that filter.")
        return

    # How wide the bands run tells the reader, before they read a single name, whether
    # these are ranks or merely an ordering of overlapping guesses.
    width = ((r.rank_high - r.rank_low) / r.players_in_position).median()
    if pd.notna(width) and width >= 0.30:
        st.warning(
            f"**{season} is still being played.** The 90% band on a rank currently spans "
            f"about {width:.0%} of a position, against roughly 18% for a finished season. "
            f"The ordering is real but individual places are not yet separable &mdash; two "
            f"players twenty apart are not distinguishable. Bands are shown beside every "
            f"rank.")

    sortable(player_table(r, cols, home, away, show_position=show_pos), len(r))
    _pdf = player_png_df(r, cols, show_position=show_pos)
    PNG.button(
        st, _pdf,
        title=f"{position} \u2014 {season}" + ("" if conf == "All D1" else f", {conf}"),
        subtitle=f"Minimum {pb['min_sets']} sets. Ranks are national.",
        filename=f"{PNG.slug(position)}_{season}.png", key="png_players",
        highlight_rows=[i for i, t in enumerate(r.team) if t in (home, away)])
    st.markdown('<p class="tiny" style="color:#6f7681">The band is where this player '
                'plausibly sits, at 90% confidence. It is measured, not assumed: every '
                'player&rsquo;s season is split odd/even and scored twice, and the spread '
                'between her own two halves is the error bar. A dash means the stat is not '
                'part of that position&rsquo;s job, or she has too few attempts to be '
                'graded on it.</p>', unsafe_allow_html=True)

    # ---- one player's season, match by match
    names = r.player.tolist()
    default = next((i for i, n in enumerate(names) if r.team.iloc[i] in (home, away)), 0)
    pick = st.selectbox("Match log", names, index=default, key="plog")
    prow = r[r.player == pick].iloc[0]
    log = D.player_log(season, prow.team, pick)
    if log.empty:
        return
    col, kind = {"Six-rotation hitter": ("hit_pct", "dec3"),
                 "Middle blocker": ("hit_pct", "dec3"),
                 "Front-row hitter": ("hit_pct", "dec3"),
                 "Setter": ("assists_per_set", "dec2"),
                 "Back row": ("digs_per_set", "dec2")}[prow.position]
    recent = log.tail(3)[col].mean()
    season_val = pd.to_numeric(prow.get(col), errors="coerce")
    arrow = ""
    if pd.notna(recent) and pd.notna(season_val):
        delta = recent - season_val
        word = "above" if delta > 0 else "below"
        arrow = (f" &middot; last three matches {fmt(recent, kind)}, "
                 f"{fmt(abs(delta), kind)} {word} her season {fmt(season_val, kind)}")
    st.markdown(
        f'<p class="sublabel"><b>{pick}</b>, {prow.team} &mdash; {prow.position}, rank '
        f'{int(prow.rank_in_position)} of {int(prow.players_in_position):,}, band '
        f'{int(prow.rank_low)}&ndash;{int(prow.rank_high)}{arrow}</p>',
        unsafe_allow_html=True)
    lh = ['<div class="scroller"><table class="grid"><thead><tr><th>Date</th>'
          '<th>Opponent</th><th style="text-align:right">Sets</th>'
          '<th style="text-align:right">K</th><th style="text-align:right">E</th>'
          '<th style="text-align:right">TA</th><th style="text-align:right">Hit%</th>'
          '<th style="text-align:right">Digs</th><th style="text-align:right">Rec</th>'
          '<th style="text-align:right">RErr</th><th style="text-align:right">Ast</th>'
          '<th style="text-align:right">Blk</th><th style="text-align:right">Aces</th>'
          '</tr></thead><tbody>']
    for _, x in log.iterrows():
        lh.append(
            f'<tr><td>{x.date}</td><td>{x.opponent}</td>'
            f'<td class="n">{x.S:.0f}</td><td class="n">{x.Kills:.0f}</td>'
            f'<td class="n">{x.Errors:.0f}</td><td class="n">{x.TotalAttacks:.0f}</td>'
            f'<td class="n">{fmt(x.hit_pct, "dec3")}</td>'
            f'<td class="n">{x.Digs:.0f}</td><td class="n">{x.RetAtt:.0f}</td>'
            f'<td class="n">{x.RErr:.0f}</td><td class="n">{x.Assists:.0f}</td>'
            f'<td class="n">{x.BlockSolos + x.BlockAssists / 2:.1f}</td>'
            f'<td class="n">{x.Aces:.0f}</td></tr>')
    lh.append("</tbody></table></div>")
    st.markdown("".join(lh), unsafe_allow_html=True)
    st.markdown('<p class="tiny" style="color:#6f7681">A season rating is an average. '
                'This is what it averaged.</p>', unsafe_allow_html=True)

    ctx_cols = ["rank_in_position", "players_in_position", "rank_low", "rank_high",
                "rank_in_conference", "players_in_conference", "player", "team",
                "conference", "position", "sets", "rating", "benchmarks_met",
                "benchmarks_of"] + [c for _, c, _ in cols]
    graded_defs = "\n".join(
        f"- **{g}**: " + "; ".join(f'{x["label"]} (median threshold {x["threshold"]}, '
                                   f'{x["direction"]})' for x in v)
        for g, v in pb["groups"].items())
    ask_panel(
        f"Position Rankings \u2014 {position or 'all positions'}, {season}",
        "Each position is graded on its own small set of benchmarks, because the "
        "positions do not share a job. Two numbers per player, deliberately different:\n\n"
        "- `benchmarks_met` is RAW, against fixed 2022-2025 medians. It describes what she "
        "did and stays readable.\n"
        "- `rating` is 0-100: the mean of her percentiles on the same metrics after an "
        "opponent adjustment, against the same fixed reference seasons. It is what "
        "ranks.\n\n"
        "The opponent adjustment is fitted per match, not per season: "
        "rate(player i vs team j) = mu + player_i - opponent_j, by alternating weighted "
        "means with a ridge penalty on the opponent effects only.\n\n"
        "`rank_low`..`rank_high` is a 90% confidence band on the rank. It is measured, not "
        "assumed: every player's matches are split odd/even and scored twice, and the "
        "spread between her own two halves is the standard error. **Players whose bands "
        "overlap heavily are not distinguishable and should not be ranked against each "
        "other.**\n\n"
        f"What each position is graded on:\n{graded_defs}\n\n"
        f"Minimum {pb['min_sets']} sets. In {pb['recency_rule']['current_season']}, which "
        "is still being played, a player is ranked only if she played at least one set in "
        "her team's last three matches.",
        [("Board", r, ctx_cols),
         (f"Match log \u2014 {pick} ({prow.team})", log,
          ["date", "opponent", "S", "Kills", "Errors", "TotalAttacks", "hit_pct", "Digs",
           "RetAtt", "RErr", "Assists", "Aces"])],
        "plr",
        glossary={
            "rating": "0-100, mean percentile on this position's benchmarks, opponent-adjusted",
            "benchmarks_met": "how many benchmarks she cleared, unadjusted",
            "rank_in_conference": "the same rank taken inside her conference",
            "hit_pct_pass": "hitting efficiency adjusted for her serve-receive load",
            "dig_rating": "charted dig quality, (2*great + good) / total, back row only",
            "sets": "sets played, the sample everything here rests on"},
        limits=[
            pb["opponent_adjustment"]["does_not_fix"],
            "About half of teams do not give their opposite a distinct label, so the "
            "outside board contains many true opposites.",
            "Charted reception, serve and block quality were tested and rejected as "
            "scorer-contaminated: charted pass quality correlates +0.54 between teammates, "
            "higher than its own year-over-year, and 60% of its signal disappears once the "
            "team effect is removed. Only dig quality survived, and only for back row.",
            "Every board grades aces per set, which measures serving aggression as much as "
            "serving quality: aces and service errors per set correlate about +0.85.",
            "Players who never serve carry no serving benchmark rather than a zero, and "
            "are graded out of one fewer.",
            "Early in a season the bands are wide. Read them before comparing two players.",
        ],
        examples=["why is this player ranked where she is?",
                  "which of these players are actually distinguishable?"])

    with st.expander("What this board does not fix"):
        oa = pb["opponent_adjustment"]
        st.markdown(f"- **Usage.** {oa['does_not_fix']}")
        st.markdown(
            "- **Boards are split by what a player did, not what the roster called her.** "
            "43% of players listed as outside hitters take under half a reception per "
            "set &mdash; only about half of teams give their opposite a label of her own "
            "&mdash; so ranking on the label ranked a coach's paperwork. The split is "
            "serve receive, taken at the 37th percentile of each season's attackers, "
            "and the line is chosen rather than found: the distribution has no clean "
            "gap, and about 9% of attackers sit close enough to fall either way. "
            "Receptions per set is shown on both boards so you can see who is near it.")
        st.markdown(
            "- **Small samples early in a season.** The set minimum is a season-long floor, "
            "so in the first weeks a board is ordered on twenty-odd sets and will move a "
            "lot. The rank band is the measurement of exactly that; at 23 sets it spans "
            "hundreds of places.")
        st.markdown(
            "- **Serving aggression.** Every board grades aces per set, the most reliable "
            "serving measure there is and the one that tracks winning serve rallies. It "
            "does not separate a good server from an aggressive one: aces and service "
            "errors per set correlate about +0.85, so serving is close to a single axis, "
            "and the balance measures that would separate them do not repeat well enough "
            "to grade. Players who never serve &mdash; 43% of middles and 61% of opposites, "
            "who have a serving sub go in for them &mdash; carry no serving benchmark "
            "rather than a zero, and are graded out of one fewer.")
        st.markdown(
            "- **Charted touch quality, mostly unusable.** The source charts reception, "
            "serve, dig, block and set quality from play-by-play. Only digs survive "
            "testing, and only for back-row players. The rest are contaminated by who "
            "keeps the book: charted reception quality correlates +0.54 between teammates "
            "&mdash; double any box-score metric, and higher than its own year-over-year "
            "&mdash; and 60% of its apparent signal disappears once the team effect is "
            "removed. Passing is still graded on charged errors, which is weak but is at "
            "least the player&rsquo;s.")
        st.caption("Opponent model: " + oa["model"])


# ---------------------------------------------------------------------- about
def page_about() -> None:
    meta = D.meta()
    st.markdown('<h1 class="app">How it <span class="accent">works</span></h1>',
                unsafe_allow_html=True)
    st.markdown(
        f"Each match is scored against **{GRADE_MAX} benchmarks**; the grade is how many were "
        "cleared. Thresholds are empirical, not chosen by feel: each is the value that best "
        "separated winning from losing performances across 2021-2023, constrained so that "
        "30-70% of team-matches clear it, then validated out of sample on 2024.")
    _bench = pd.DataFrame(D.graded_benchmarks())[["label", "phase", "direction", "threshold"]]
    _bench = _bench.rename(columns={"label": "Benchmark", "phase": "Phase",
                                    "direction": "Direction", "threshold": "Threshold"})
    st.dataframe(_bench, width='stretch', hide_index=True)
    PNG.button(
        st, _bench.assign(Threshold=lambda d: d.Threshold.map(lambda v: f"{v:g}")),
        title=f"The Volleyball {GRADE_MAX} \u2014 benchmark definitions",
        subtitle="Thresholds fitted on 2021\u20132023, validated out of sample on 2024.",
        filename="benchmark_definitions.png", key="png_about")

    st.subheader("Grade tracks season success")
    st.dataframe(pd.DataFrame([{"Season": k, "r (grade vs win%)": v}
                               for k, v in meta["grade_vs_win_pct_by_season"].items()]),
                 width='stretch', hide_index=True)
    st.markdown('<p class="sublabel">The grade is a description of how a team played, not a '
                'forecast of the next match. Ranking is done by the opponent-adjusted rating '
                'instead, because the grade is unadjusted and rewards a soft schedule.</p>',
                unsafe_allow_html=True)

    st.subheader("Context metrics — shown, never scored")
    st.markdown('<p class="sublabel">Real stats that fail as benchmarks: either algebraically '
                'redundant with a graded one, or too weak to carry equal weight in a count.</p>',
                unsafe_allow_html=True)
    st.dataframe(pd.DataFrame(D.context_benchmarks())[["label", "phase"]]
                 .rename(columns={"label": "Metric", "phase": "Phase"}),
                 width='stretch', hide_index=True)

    st.subheader("Caveats")
    for c in meta["caveats"]:
        st.markdown(f"- {c}")
    st.caption(f"Built {meta['built_at']} · {meta['source']}")
    ask_panel(
        "How it works \u2014 methodology",
        f"The {GRADE_MAX} graded benchmarks, the context metrics shown but never scored, "
        "and the project's own caveats. Seven rather than fourteen because volleyball will "
        "not carry fourteen independent measurements: every rally is won by exactly one "
        "team and is either a side-out or a point-score, so most 'different' volleyball "
        "stats are components of the same two numbers. Two of the original fourteen were "
        "algebraic identities rather than correlations \u2014 hitting efficiency IS kill "
        "rate minus attack-error rate \u2014 and three more had infinite variance "
        "inflation.",
        [("Graded benchmarks", pd.DataFrame(D.graded_benchmarks()), None),
         ("Context metrics, shown but never scored",
          pd.DataFrame(D.context_benchmarks()), None),
         ("Grade vs win % by season",
          pd.DataFrame([{"season": k, "r": v}
                        for k, v in meta["grade_vs_win_pct_by_season"].items()]), None)],
        "abt",
        limits=meta["caveats"],
        examples=["why seven benchmarks?", "what is deliberately not measured?"])


# ------------------------------------------------------------------- predictor
def _pct(p: float) -> str:
    """A probability as a reader wants it: whole percents, never a false 100% or 0%."""
    if p > 0.995:
        return "&gt;99%"
    if p < 0.005:
        return "&lt;1%"
    return f"{p:.0%}"


def _bar_colors(a: str, b: str) -> tuple[str, str]:
    """Each side's primary colour, unless the two would read as one bar.

    Nebraska and Wisconsin are both red. When the primaries sit this close, the second
    team takes the neutral slate so the split is still visible.
    """
    ca, cb = T.team_colors(a)[0], T.team_colors(b)[0]

    def rgb(h: str) -> tuple[int, ...]:
        h = h.lstrip("#")
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))

    if sum((x - y) ** 2 for x, y in zip(rgb(ca), rgb(cb))) ** 0.5 < 90:
        cb = T.NEUTRAL[1]
    return ca, cb


def ratings_asof(season: str) -> str:
    mp = D.match_predictions()
    s = mp[mp.season == season] if not mp.empty else mp
    if s.empty:
        return f"the end of {season}"
    last = pd.to_datetime(s.date.max())
    return (f"{last:%b} {last.day}, {last.year}" if season == D.matchup_model().get(
        "current_season") else f"the end of {season}")


def predictor_note() -> None:
    m = D.matchup_model()
    c = m["coef"]
    v = pd.DataFrame(m["validation"])
    with st.expander("How the predictor works, and how well it has done"):
        st.markdown(
            "**Three numbers.** The chance of winning comes from the gap between the two "
            "teams on the two ratings the Power Rankings page already publishes, plus a "
            "home edge:\n\n"
            f"- every 100 points of **Elo** is worth {c['elo_per_100']:.2f} on the "
            "log-odds scale,\n"
            f"- every 10 points of **ridge rating** is worth {c['ridge_per_10']:.2f},\n"
            f"- **hosting** is worth {c['home']:.2f}, about "
            f"{1 / (1 + math.exp(-c['home'])):.0%} for the host between two even teams. "
            "The feed has no neutral-site flag, so tournament hosts count as hosts and "
            "the edge is an average over both.\n\n"
            f"Fitted on {', '.join(m['fit_seasons'])}, using only what was known before "
            "each match: Elo as it stood going into the match, and a ridge refitted every week on "
            f"the matches already played. {m['current_season']} is never in the fit, so "
            "every match below for that season is a genuine out-of-sample test.\n\n"
            "**Why both ratings.** Held out a season at a time, the blend beats either "
            "rating alone on log loss in every season. Elo carries last season and "
            "weights recent form; the ridge solves the whole schedule at once. They miss "
            "in different places.\n\n"
            "**Scorelines** are not computed by treating sets as coin flips. That method "
            "says 26% of near-even matches end in sweeps; 35% do. Matches are more "
            "lopsided than independent sets allow, so the 3-0 / 3-1 / 3-2 odds come "
            "from what actually happened to favourites of the same size.")
        acc = v.pivot(index="spec", columns="season", values="accuracy").loc[
            ["blend", "elo", "ridge"]]
        ll = v.pivot(index="spec", columns="season", values="log_loss").loc[
            ["blend", "elo", "ridge"]]
        names = {"blend": "Elo + ridge (this model)", "elo": "Elo alone",
                 "ridge": "Ridge alone"}
        html = ['<table class="cmp"><thead><tr><th class="lab">Held-out season</th>']
        html += [f'<th class="sub">{s}</th>' for s in acc.columns]
        html.append("</tr></thead><tbody>")
        for spec in acc.index:
            html.append(f'<tr><td class="lab">{names[spec]} &mdash; picks right</td>'
                        + "".join(f'<td class="num">{x:.1%}</td>' for x in acc.loc[spec])
                        + "</tr>")
        for spec in ll.index:
            html.append(f'<tr><td class="lab">{names[spec]} &mdash; log loss</td>'
                        + "".join(f'<td class="num">{x:.3f}</td>' for x in ll.loc[spec])
                        + "</tr>")
        html.append("</tbody></table>")
        st.markdown("".join(html), unsafe_allow_html=True)
        st.markdown('<p class="sublabel">Log loss rewards confidence that turns out right '
                    'and punishes confidence that turns out wrong; lower is better. It is '
                    'the honest score. Picks right only counts the side of 50% a forecast '
                    'landed on.</p>', unsafe_allow_html=True)
        cal = pd.DataFrame(m["calibration_current"])
        html = ['<table class="cmp"><thead><tr><th class="lab">Favourite called at</th>'
                '<th class="sub">Matches</th><th class="sub">Predicted</th>'
                '<th class="sub">Won</th></tr></thead><tbody>']
        for r in cal.itertuples():
            html.append(f'<tr><td class="lab">{r.bin}</td><td class="num">{r.n:,}</td>'
                        f'<td class="num">{r.predicted:.1%}</td>'
                        f'<td class="num">{r.actual:.1%}</td></tr>')
        html.append("</tbody></table>")
        st.markdown(f"**Calibration, {m['current_season']} so far.** When the model calls "
                    "a favourite at 70-80%, it should win about 75% of the time.")
        st.markdown("".join(html), unsafe_allow_html=True)
        st.markdown(f'<p class="sublabel">In {m["current_season"]} favourites have won '
                    'two to three points less often than called in the 50-90% range. '
                    'Across the fitted seasons the gap is under a point. Early-season '
                    'ratings are the likeliest cause; it is small next to the noise in '
                    'any one match, and it is reported rather than corrected.</p>',
                    unsafe_allow_html=True)


def page_matchup(season: str, home: str, away: str) -> None:
    st.markdown('<h1 class="app">Matchup <span class="accent">Predictor</span></h1>',
                unsafe_allow_html=True)
    if not D.matchup_model():
        st.info("The predictor has not been built yet. Run analytics/matchup_model.py.")
        return
    if home == away:
        st.info("Pick two different teams above.")
        return
    st.markdown(f'<p class="sublabel">Win probability from the two ratings on the Power '
                f'Rankings page, Elo and the ridge, plus the home edge. Ratings as of '
                f'{ratings_asof(season)}.</p>', unsafe_allow_html=True)

    labels = [f"{home} hosts", "Neutral floor", f"{away} hosts"]
    pick = st.radio("Venue", labels, index=1, horizontal=True, key="mp_venue")
    venue = D.VENUES[labels.index(pick)]
    r = D.predict(season, home, away, venue)
    if r is None:
        st.info("One of these teams has no rating for this season yet. A team needs five "
                "matches to be rated.")
        return

    ca, cb = _bar_colors(home, away)
    best = max(((home, k, v) for k, v in r["sets_a"].items()),
               key=lambda x: x[2])
    best_b = max(((away, k, v) for k, v in r["sets_b"].items()), key=lambda x: x[2])
    best = best if best[2] >= best_b[2] else best_b
    big = "font-size:2.6rem;font-weight:800;line-height:1.05;margin-top:.35rem"
    st.markdown(
        f'<div style="max-width:980px;margin:.3rem 0 .6rem">'
        f'<div style="display:flex;justify-content:space-between;align-items:flex-end">'
        f'<div>{T.chip(home)}<div style="{big}">{_pct(r["p_a"])}</div></div>'
        f'<div style="text-align:right">{T.chip(away)}'
        f'<div style="{big}">{_pct(r["p_b"])}</div></div></div>'
        f'<div style="display:flex;height:12px;border-radius:6px;overflow:hidden;'
        f'margin-top:.5rem"><div style="width:{r["p_a"] * 100:.1f}%;background:{ca}">'
        f'</div><div style="flex:1;background:{cb}"></div></div>'
        f'<p class="sublabel" style="margin-top:.5rem">Most likely result: '
        f'<b>{best[0]} {best[1].replace("_", "-")}</b> ({_pct(best[2])}) &middot; '
        f'goes five sets: {_pct(r["five_sets"])}</p></div>',
        unsafe_allow_html=True)

    # scorelines and the ratings behind them, side by side as one narrow table
    rows = [("Wins 3-0", r["sets_a"]["3_0"], r["sets_b"]["3_0"]),
            ("Wins 3-1", r["sets_a"]["3_1"], r["sets_b"]["3_1"]),
            ("Wins 3-2", r["sets_a"]["3_2"], r["sets_b"]["3_2"])]
    html = ['<table class="cmp"><thead><tr><th></th>'
            f'<th class="grp">{T.chip(home, ".85rem")}</th>'
            f'<th class="grp sep">{T.chip(away, ".85rem")}</th></tr></thead><tbody>']
    for lab, a, b in rows:
        html.append(f'<tr><td class="lab">{lab}</td><td class="num">{_pct(a)}</td>'
                    f'<td class="num sep">{_pct(b)}</td></tr>')
    html.append(f'<tr><td class="lab"><b>Wins the match</b></td>'
                f'<td class="num"><b>{_pct(r["p_a"])}</b></td>'
                f'<td class="num sep"><b>{_pct(r["p_b"])}</b></td></tr>')
    facts = [("Power ranking", f'#{r["rank_a"]}', f'#{r["rank_b"]}'),
             ("Elo", f'{r["elo_a"]:,.0f}', f'{r["elo_b"]:,.0f}'),
             ("Ridge rating", f'{r["ridge_a"]:+.1f}', f'{r["ridge_b"]:+.1f}'),
             ("Projected side-out %", f'{r["sideout_a"]:.1f}%', f'{r["sideout_b"]:.1f}%')]
    for lab, a, b in facts:
        html.append(f'<tr><td class="lab">{lab}</td><td class="num">{a}</td>'
                    f'<td class="num sep">{b}</td></tr>')
    html.append("</tbody></table>")
    st.markdown("".join(html), unsafe_allow_html=True)
    st.markdown(f'<p class="sublabel">Each rating on its own: Elo alone gives {home} '
                f'{_pct(r["p_elo"])}, the ridge alone {_pct(r["p_ridge"])}, the two '
                f'together {_pct(r["p_a"])}. Projected side-out is what the ridge expects '
                f'each side to manage receiving serve against the other, on a neutral '
                f'floor.</p>', unsafe_allow_html=True)

    h2h = D.head_to_head(season, home, away)
    if not h2h.empty:
        lines = []
        for x in h2h.itertuples():
            res = f"{'W' if x.won else 'L'} {int(x.sf)}-{int(x.sa)}"
            where = "vs" if x.venue == "home" else "at"
            lines.append(f"{x.date:%b} {x.date.day} {where} {away}: <b>{res}</b>, "
                         f"given {_pct(x.p)} beforehand")
        st.markdown(f'<p class="sublabel"><b>Already this season</b> ({home}’s '
                    f'side): ' + " &middot; ".join(lines) + "</p>",
                    unsafe_allow_html=True)

    png = pd.DataFrame(
        [{"": lab, home: PNG.plain(_pct(a)), away: PNG.plain(_pct(b))} for lab, a, b in rows]
        + [{"": "Wins the match", home: PNG.plain(_pct(r["p_a"])),
            away: PNG.plain(_pct(r["p_b"]))}]
        + [{"": lab, home: a, away: b} for lab, a, b in facts])
    PNG.button(st, png, title=f"{home} vs {away} — {pick.lower()}, {season}",
               subtitle=f"Ratings as of {ratings_asof(season)}. Elo + ridge + home edge.",
               filename=f"matchup_{PNG.slug(home)}_vs_{PNG.slug(away)}_{season}.png",
               key="png_mp")
    predictor_note()
    m = D.matchup_model()
    ask_panel(
        f"Matchup prediction — {home} vs {away}, {pick.lower()}, {season}",
        "A win probability from a three-number logistic regression on two published team "
        "ratings. Elo: sequential, 400-point scale, carries last season. Ridge: "
        "sideout_pct(i receiving against j) = mu + off_i - def_j, fitted on the whole "
        "season to date, centred so an average D1 team is 0.0, in points of side-out "
        f"rate. Coefficients: {m['coef']['elo_per_100']:.3f} per 100 Elo, "
        f"{m['coef']['ridge_per_10']:.3f} per 10 ridge points, {m['coef']['home']:.3f} "
        "for the host, all on the log-odds scale. Fitted on pre-match information only "
        f"over {', '.join(m['fit_seasons'])}; {m['current_season']} is held out. "
        "Scoreline odds are empirical: the share of each result among past favourites of "
        "the same size, scaled to sum to the match probability.",
        [("Prediction", png, None),
         ("Held-out performance by season", pd.DataFrame(m["validation"]), None),
         (f"Calibration, {m['current_season']}", pd.DataFrame(m["calibration_current"]),
          None)],
        "mp",
        limits=["Ratings are as of the latest match. A team that has changed since "
                "(injury, lineup) is not seen until results show it.",
                "The feed has no neutral-site flag, so the home edge is averaged over true "
                "home matches and tournament hosts.",
                "Projected side-out ignores venue; the ridge has no home term."],
        examples=["how sure is this?", "what would have to change for the underdog?"])


# ------------------------------------------------------------------- expected wins
def page_expected(season: str, home: str, away: str) -> None:
    st.markdown('<h1 class="app">Expected <span class="accent">Wins</span></h1>',
                unsafe_allow_html=True)
    m = D.matchup_model()
    if not m:
        st.info("The predictor has not been built yet. Run analytics/matchup_model.py.")
        return
    if season <= m["burn_in_season"]:
        st.info(f"Expected wins start in {m['fit_seasons'][0]}. {m['burn_in_season']} is "
                "the season the ratings learn from: every team starts it at the same Elo, "
                "so there is no honest pre-match number to add up.")
        return
    st.markdown('<p class="sublabel">Expected wins add up the chance the Matchup '
                'Predictor gave a team before each match it has played. The gap to its '
                'real record is how far results ran ahead of the ratings, or behind '
                'them.</p>', unsafe_allow_html=True)

    c1, c2 = st.columns([2, 1])
    conf = c1.selectbox("Conference", ["All D1"] + D.conferences(season), key="xw_conf")
    min_m = c2.slider("Min matches", 5, 30, 5, key="xw_min")
    x = D.expected_wins(season, None if conf == "All D1" else conf, min_m)
    if x.empty:
        st.info("No teams match that filter.")
        return
    expected_note()
    proj = "proj_w" in x.columns

    html = ['<div class="scroller"><table class="grid"><thead><tr>'
            '<th class="srt" data-t="s">Team</th>'
            '<th class="srt" data-t="s">Conference</th>'
            '<th class="srt" data-t="n" style="text-align:right">Record</th>'
            '<th class="srt" data-t="n" style="text-align:right">Expected</th>'
            '<th class="srt" data-t="n" style="text-align:right">Wins vs expected</th>'
            '<th class="srt" data-t="n" style="text-align:right">Luck (&sigma;)</th>'
            '<th class="srt" data-t="n" style="text-align:right">Upset wins</th>'
            '<th class="srt" data-t="n" style="text-align:right">Upset losses</th>'
            + ('<th class="srt" data-t="n" style="text-align:right">Left</th>'
               '<th class="srt" data-t="n" style="text-align:right">Projected</th>'
               '<th class="srt" data-t="n" style="text-align:right">Win out</th>'
               if proj else "")
            + '</tr></thead><tbody>']
    png_rows = []
    for row in x.itertuples():
        hl = ' class="hl"' if row.team in (home, away) else ""
        z = "&mdash;" if pd.isna(row.z) else f"{row.z:+.1f}"
        html.append(
            f'<tr{hl}><td data-s="{row.team}">{T.chip(row.team, ".85rem")}</td>'
            f'<td data-s="{row.conference or ""}">{row.conference or ""}</td>'
            f'<td class="n" data-s="{row.wins / row.matches:.4f}">'
            f'{int(row.wins)}-{int(row.losses)}</td>'
            f'<td class="n" data-s="{row.xw / row.matches:.4f}">'
            f'{row.xw:.1f}-{row.xl:.1f}</td>'
            f'<td class="n" data-s="{row.diff:.4f}">{row.diff:+.1f}</td>'
            f'<td class="n" data-s="{sort_key(row.z)}">{z}</td>'
            f'<td class="n" data-s="{int(row.upset_wins)}">{int(row.upset_wins)}</td>'
            f'<td class="n" data-s="{int(row.upset_losses)}">{int(row.upset_losses)}</td>'
            + (f'<td class="n" data-s="{row.left}">{row.left}</td>'
               f'<td class="n" data-s="{row.proj_w / (row.proj_w + row.proj_l):.4f}" '
               f'title="80% range: {int(row.proj_lo)} to {int(row.proj_hi)} wins">'
               f'{row.proj_w:.1f}-{row.proj_l:.1f}</td>'
               f'<td class="n" data-s="{row.win_out:.6f}">{_pct(row.win_out)}</td>'
               if proj else "")
            + '</tr>')
        png_row = {"Team": row.team, "Conference": row.conference or "",
                   "Record": f"{int(row.wins)}-{int(row.losses)}",
                   "Expected": f"{row.xw:.1f}-{row.xl:.1f}",
                   "Wins vs expected": f"{row.diff:+.1f}",
                   "Luck (sd)": PNG.plain(z),
                   "Upset W": int(row.upset_wins), "Upset L": int(row.upset_losses)}
        if proj:
            png_row.update({"Left": row.left,
                            "Projected": f"{row.proj_w:.1f}-{row.proj_l:.1f}",
                            "Win out": PNG.plain(_pct(row.win_out))})
        png_rows.append(png_row)
    html.append("</tbody></table></div>")
    sortable("".join(html), len(x))
    PNG.button(
        st, pd.DataFrame(png_rows),
        title=f"Expected Wins — {season}" + ("" if conf == "All D1" else f", {conf}"),
        subtitle="Actual record against the sum of pre-match win chances. "
                 + ("Sorted by projected win %." if proj
                    else "Sorted by expected win %."),
        filename=f"expected_wins_{season}"
                 + ("" if conf == "All D1" else f"_{PNG.slug(conf)}") + ".png",
        key="png_xw", max_rows=25,
        highlight_rows=[i for i, r in enumerate(png_rows) if r["Team"] in (home, away)])

    # one team, match by match
    t = D.team_predictions(season, home)
    if not t.empty:
        n = len(t)
        w, xw = int(t.won.sum()), float(t.p.sum())
        sd = float((t.p * (1 - t.p)).sum()) ** 0.5
        st.markdown(f"### {T.chip(home)} match by match", unsafe_allow_html=True)
        st.markdown(f'<p class="sublabel">{w}-{n - w} against {xw:.1f}-{n - xw:.1f} '
                    f'expected: {w - xw:+.1f} wins, '
                    f'{(w - xw) / sd if sd else 0:+.1f}&sigma;. The chance shown is the '
                    f'one the predictor gave before the match.</p>', unsafe_allow_html=True)
        html = ['<table class="cmp"><thead><tr><th class="lab">Match</th>'
                '<th class="sub">Chance before</th><th class="sub">Result</th>'
                '<th class="sub">Wins</th><th class="sub">Expected</th><th class="sub">'
                '</th></tr></thead><tbody>']
        for r in t.itertuples():
            where = "vs" if r.venue == "home" else "at"
            res = f"{'W' if r.won else 'L'} {int(r.sf)}-{int(r.sa)}"
            tag = ("Upset win" if r.won and r.p < 0.5
                   else "Upset loss" if not r.won and r.p > 0.5 else "")
            tag_html = (f'<span style="color:{T.GOOD if r.won else T.MISS};'
                        f'font-weight:700">{tag}</span>' if tag else "")
            html.append(f'<tr><td class="lab">{r.date:%b} {r.date.day} {where} '
                        f'{r.opponent}</td><td class="num">{_pct(r.p)}</td>'
                        f'<td class="num">{res}</td><td class="num">{int(r.cum_w)}</td>'
                        f'<td class="num">{r.cum_xw:.1f}</td>'
                        f'<td class="num">{tag_html}</td></tr>')
        html.append("</tbody></table>")
        st.markdown("".join(html), unsafe_allow_html=True)

    up = D.upcoming(season, home)
    if not up.empty:
        cur_w = int(t.won.sum()) if not t.empty else 0
        cur_l = (len(t) - cur_w) if not t.empty else 0
        dist = D._win_dist(up.p.to_numpy())
        cdf = dist.cumsum()
        lo, hi = int(cdf.searchsorted(0.10)), int(cdf.searchsorted(0.90))
        n_left = len(up)
        exp_w = cur_w + float(up.p.sum())
        exp_l = cur_l + n_left - float(up.p.sum())
        st.markdown(f"### {T.chip(home)} still to play", unsafe_allow_html=True)
        st.markdown(f'<p class="sublabel">{n_left} matches left. Projected finish '
                    f'<b>{exp_w:.1f}-{exp_l:.1f}</b>; 80% of the time between '
                    f'{cur_w + lo}-{cur_l + n_left - lo} and {cur_w + hi}-'
                    f'{cur_l + n_left - hi}. Wins out: {_pct(float(dist[-1]))}. '
                    f'Chances use today&rsquo;s ratings and do not move as the season '
                    f'does.</p>', unsafe_allow_html=True)
        html = ['<table class="cmp"><thead><tr><th class="lab">Match</th>'
                '<th class="sub">Win chance</th><th class="sub">Projected wins</th>'
                '</tr></thead><tbody>']
        run = float(cur_w)
        for r in up.itertuples():
            run += r.p
            where = "vs" if r.venue == "home" else "at"
            note = (' <span style="color:#9aa0a6">(unrated; given a low D1 rating)</span>'
                    if r.fallback else "")
            html.append(f'<tr><td class="lab">{r.date:%b} {r.date.day} {where} '
                        f'{r.opponent}{note}</td><td class="num">{_pct(r.p)}</td>'
                        f'<td class="num">{run:.1f}</td></tr>')
        html.append("</tbody></table>")
        st.markdown("".join(html), unsafe_allow_html=True)

    ps = m["persistence"]
    ask_panel(
        f"Expected Wins — {season}" + ("" if conf == "All D1" else f", {conf}"),
        "Each team's expected wins is the sum of the pre-match win probabilities a "
        "three-number logistic model (Elo + ridge rating + home edge) gave it, over the "
        "matches it has played. diff = wins - xw. z = diff / sqrt(sum p(1-p)), the gap in "
        "standard deviations of pure chance. The gap does not persist: odd vs even "
        f"matches r = {ps['odd_vs_even']:+.2f}, first half vs second half "
        f"{ps['first_vs_second_half']:+.2f}, season to season "
        + ", ".join(f"{v:+.2f}" for v in ps["year_over_year"].values())
        + f". Across {ps['team_seasons']:,} team-seasons the z-scores have sd "
        f"{ps['z_sd']:.2f} against 1.00 for pure chance, and {ps['share_beyond_2sd']:.1%} "
        "fall beyond two sigma against 4.6% for pure chance. Read the gap as luck. "
        "proj_w / proj_l: wins and losses so far plus the win chances of every match "
        "left on the schedule, on today's ratings held fixed; proj_lo / proj_hi is the "
        "80% range of final wins; win_out the chance of winning every remaining match.",
        [("Expected wins by team", x, ["team", "conference", "matches", "wins", "losses",
                                       "xw", "xl", "diff", "z", "upset_wins",
                                       "upset_losses"]
          + (["left", "proj_w", "proj_l", "proj_lo", "proj_hi", "win_out"] if proj else [])),
         (f"{home} match by match", t, ["date", "opponent", "venue", "p", "won", "sf",
                                        "sa", "cum_w", "cum_xw"])]
        + ([(f"{home} still to play", up, ["date", "opponent", "venue", "p", "fallback"])]
           if not up.empty else []),
        "xw",
        glossary={"xw": "expected wins: sum of pre-match win probabilities",
                  "diff": "actual wins minus expected wins",
                  "z": "diff in standard deviations of chance; |z| > 2 is about 1 team in 20 "
                       "by luck alone",
                  "p": "the pre-match chance of winning that match"},
        limits=["Probabilities are pre-match, so a team that improved during the season "
                "beats its expectation until the ratings catch up.",
                "With 340 teams, about 15 will sit beyond two sigma by chance alone."],
        examples=["who is due to regress?", "who has been unlucky in close matches?"])


def expected_note() -> None:
    ps = D.matchup_model()["persistence"]
    yy = ", ".join(f"{v:+.2f}" for v in ps["year_over_year"].values())
    with st.expander("What expected wins measure, and why the gap is luck"):
        st.markdown(
            "**The number.** Before every match the predictor gives each team a chance of "
            "winning. Add those chances up over a season and you get the record the "
            "ratings expected: a team given 80% in ten matches is expected to go 8-2. "
            "*Wins vs expected* is the real record minus that. *Luck (σ)* puts the "
            "gap in units of pure chance, because ten coin flips at 80% land anywhere "
            "from 6-4 to 10-0 without anything being wrong.\n\n"
            "**It is luck, and it does not carry forward.** If beating expectations were "
            "a skill, a team that did it in one stretch would do it in the next. Tested "
            f"across {ps['team_seasons']:,} team-seasons:\n\n"
            f"- odd-numbered matches against even-numbered ones: r = {ps['odd_vs_even']:+.2f}\n"
            f"- first half of a season against the second: r = "
            f"{ps['first_vs_second_half']:+.2f}\n"
            f"- one season against the next: r = {yy}\n\n"
            "All of them are at zero or slightly below it. And the spread across teams is "
            "exactly what chance produces: the σ column has a standard deviation of "
            f"{ps['z_sd']:.2f} against 1.00 for pure coin flips, and "
            f"{ps['share_beyond_2sd']:.1%} of teams land beyond two sigma against 4.6% "
            "for pure coin flips.\n\n"
            "**So read it the other way round.** A team well above its expected wins has "
            "been lucky and should expect to come back to its ratings. A team well below "
            "is better than its record. With 340 teams about fifteen will sit beyond two "
            "sigma by chance alone, so even a big number here is not a story by itself.\n\n"
            "**Upsets** are wins the predictor gave under 50% before the match, and losses "
            "it gave over 50%.\n\n"
            "**Projected** (current season) is wins so far plus the win chances of every "
            "match still on the NCAA schedule, scored on today's ratings. *Win out* is the "
            "chance of winning every one of them. Hover a projection for its 80% range. "
            "The ratings are held fixed from today, so the ranges are a little narrower "
            "than they would be if the ratings could still move, and an opponent that has "
            "never played a rated match, usually a non-D1 side, is given the "
            "5th-percentile D1 rating.")


# ------------------------------------------------------------------- bracket
BRACKET_HTML = (Path(__file__).resolve().parent / "app" / "bracket_component.html").read_text()
# jsPDF 2.5.2 (MIT, app/vendor/jspdf.LICENSE), inlined rather than fetched from a CDN so
# the PDF export works wherever the app does and needs nothing at click time.
JSPDF = (Path(__file__).resolve().parent / "app" / "vendor" / "jspdf.umd.min.js").read_text()


def bracket_note(b: dict) -> None:
    with st.expander("How the bracket is built, simulated and scored"):
        st.markdown(
            "**The format** is the one the committee used in 2025: 64 teams, one "
            f"automatic bid per conference ({b['n_auto']}) and at-large picks for the "
            "rest. The top 32 are seeded 1-8 inside four regions; the other 32 are "
            "unseeded. The top 16 seeds host the first two rounds on campus, so the "
            "host gets the home edge there. Regional rounds and the Final Four are "
            "played as neutral.\n\n"
            "**Automatic bids** that have been won go to their winners "
            f"({b['n_clinched']} so far). The rest go to the projected regular-season "
            "conference champion: conference wins so far plus the win chances of the "
            "conference matches left on the schedule. Conference tournaments are not "
            "modelled, so until a league's winner is in, its bid is a regular-season "
            "guess.\n\n"
            "**The official bracket**, once the committee publishes it, replaces the "
            "projection: its seeds, its pairings, its campus hosts, and regional hosts "
            "where it names them. The national semifinals pair the regions as printed.\n\n"
            "**At-large picks and seeds** follow the order you choose. *Committee-style* "
            "uses RPI, computed here from this season's Division I results (25% own "
            "winning percentage, 50% opponents', 25% opponents' opponents'). The "
            "committee works from RPI first, so this is the better guess at the bracket "
            "it will actually publish. It is an approximation, not the NCAA's own figure. "
            "*Power rating* uses the app's Elo + ridge composite: the better guess at who "
            "is actually best. Seeds snake across regions; unseeded teams are matched by "
            "rank, strongest against the weakest seed. The committee places unseeded "
            "teams mostly by geography, which is not modelled.\n\n"
            "**Each simulated match** is a weighted coin flip at the Matchup Predictor's "
            "win probability, so upsets happen as often as the model expects them to. "
            "Re-rolling replays the last round with fresh draws.\n\n"
            "**Scoring** is bracket-pool style: a correct pick is worth 1 point in the "
            "first round, doubling each round to 32 for the final. Each round's maximum "
            "is 32 points, 192 in all.")


def page_bracket(season: str, home: str, away: str) -> None:
    st.markdown('<h1 class="app">Tournament <span class="accent">Bracket</span></h1>',
                unsafe_allow_html=True)
    b = BR.bracket_data(season)
    if b is None:
        st.info("The bracket needs the matchup predictor and this season's ratings.")
        return
    names = {"official": "Official NCAA bracket", "committee": "Committee-style (RPI)",
             "power": "Power rating"}
    bases = [k for k in names if k in b["fields"]]
    pick = st.radio("Bracket" if "official" in bases else "Seed the field by",
                    [names[k] for k in bases], horizontal=True, key="br_basis")
    basis = next(k for k in bases if names[k] == pick)
    official = basis == "official"
    if b.get("official_error"):
        st.warning("The official bracket file has problems, so it is not shown:\n\n"
                   + b["official_error"])
    f = b["fields"][basis]
    st.markdown(f'<p class="sublabel">'
                + (f"The committee's {season} bracket, locked as published. Pick and "
                   "simulate one round at a time. " if official else
                   f"A projected 64-team field for {season}, seeded by {pick.lower()}. "
                   "Rearrange it, lock it, then pick and simulate one round at a time. ")
                + 'Changing the choice above starts a new bracket.</p>',
                unsafe_allow_html=True)
    bracket_note(b)
    teams = {t: dict(v, color=T.team_colors(t)[0]) for t, v in b["teams"].items()}
    payload = {"basis": basis, "basis_label": pick, "season": season,
               "coef": b["coef"], "teams": teams,
               "slots": f["slots"], "pool": f["pool"], "order": f["order"]}
    if official:
        payload.update({k: f[k] for k in ("seeds", "pod_host_pos", "regional_hosts",
                                           "semis", "region_names", "actual")})
    components.html(BRACKET_HTML.replace("/*__DATA__*/null", json.dumps(payload))
                    .replace("<!--__JSPDF__-->", f"<script>{JSPDF}</script>"),
                    height=980, scrolling=True)

    # the field as published, before any rearranging
    rows = []
    for i, t in enumerate(f["slots"]):
        v = b["teams"][t]
        region = f["region_names"][i // 16] if official else f["slots"][(i // 16) * 16]
        seed = f["seeds"][i] if official else BR.REGION_SEEDS[i % 16]
        rows.append({"Region": region, "Seed": seed or "", "Team": t,
                     "Conference": v["conf"], "Record": v["rec"],
                     "RPI rank": v["rpi_rank"] or "", "Rating rank": v["comp_rank"],
                     **({} if official else
                        {"Bid": "auto" if v["auto"] else "at-large"})})
    field = pd.DataFrame(rows)
    what = "Official NCAA bracket" if official else "Projected NCAA field"
    PNG.button(st, field, title=f"{what} — {season}" + ("" if official else f", {pick.lower()}"),
               subtitle=("The committee's bracket, top to bottom as printed." if official else
                         "Region named for its 1 seed. Seeds 1-8 per region; the rest "
                         "unseeded. Automatic bids: winners where decided, otherwise "
                         "projected regular-season champions."),
               filename=f"{'official' if official else 'projected'}_bracket_{season}"
                        f"{'' if official else '_' + basis}.png", key="png_br",
               max_rows=64)
    ask_panel(
        f"{what} — {season}" + ("" if official else f", {pick.lower()}"),
        ("The committee's 64-team NCAA women's volleyball bracket, in printed order. "
         if official else
         "A projected 64-team NCAA women's volleyball field: automatic bids to the "
         "winners where decided and otherwise to projected regular-season conference "
         "champions, at-large picks and seeds by the chosen order (committee-style = an "
         "RPI computed from this season's Division I results; power = the app's Elo + "
         "ridge composite). Seeds 1-8 per region on an S-curve, unseeded teams matched "
         "strongest against weakest seed. ")
        + "Simulations use the Matchup Predictor, with the home edge for the campus "
          "hosts of the first two rounds.",
        [("Field", field, None)],
        "br",
        limits=(["Ratings are the app's; the committee's seeds are its own judgment."]
                if official else
                ["Conference tournaments are not modelled.",
                 "Unseeded teams are placed by rank, not geography.",
                 "The RPI here is an approximation of the NCAA's."]),
        examples=["who is the most likely bubble team to miss?",
                  "which region is toughest?"])


# ------------------------------------------------------------------- shell
if D.refresh_if_changed():
    BR.bracket_data.cache_clear()          # built from the tables just dropped
st.sidebar.markdown("### 🏐 QuesoHusker's Volleyball")
season = st.sidebar.selectbox("Season", D.seasons())
home = team_picker(season, "Team", "Nebraska", "home")
away = team_picker(season, "Opponent", "Pittsburgh", "away")
st.sidebar.caption(f"NCAA women's D1 · {min(D.seasons())}-{max(D.seasons())} · "
                   f"{D.meta()['team_match_rows']:,} graded team-matches")

tabs = st.tabs(["Stat Comparison", f"The Volleyball {GRADE_MAX}", "Power Rankings",
                "Matchup Predictor", "Expected Wins", "Bracket", "Strength of Schedule",
                "Position Rankings", "How it works"], default="Bracket")
with tabs[0]:
    page_comparison(season, home, away)
with tabs[1]:
    page_benchmarks(season, home, away)
with tabs[2]:
    page_rankings(season, home, away)
with tabs[3]:
    page_matchup(season, home, away)
with tabs[4]:
    page_expected(season, home, away)
with tabs[5]:
    page_bracket(season, home, away)
with tabs[6]:
    page_schedule(season, home, away)
with tabs[7]:
    page_players(season, home, away)
with tabs[8]:
    page_about()
