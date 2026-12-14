#!/usr/bin/env python3
"""
Figures and numbers for the rtt_rate campaigns: 25 networks x 6 algorithms, on the testbed and the simulator.

    python rtt_rate_report.py ../server_results report

The results folder must contain testbed/rtt_rate_* and sim/rtt_rate_* (as copied by testbed/pull_results.sh).
Writes <out>/figures/*.png and <out>/medians.csv, and prints the numbers quoted in <out>/rtt_rate_results.md.
"""

import argparse
import json
import sys
from pathlib import Path

import matplotlib.colors as mcolors
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.ticker import FuncFormatter, LogLocator, NullFormatter

from plot_campaign import COLORS, GRID, KNOWN_ALGORITHMS, MARKERS, REFERENCE, TEXT, TEXT_LIGHT, size_label

ALGOS = ["cubic", "wip", "newreno", "bbr", "bbr1", "fast"]
ORDER = KNOWN_ALGORITHMS + sorted(set(ALGOS) - set(KNOWN_ALGORITHMS))       # same colors as plot_campaign.py
STYLE = {a: {"color": COLORS[i], "marker": MARKERS[i]} for i, a in enumerate(ORDER)}
IW = 15360                       # picoquic's initial window, PICOQUIC_CWIN_INITIAL = 10 x 1536 bytes
DIVERGING = mcolors.LinearSegmentedColormap.from_list(
    "blue_gray_red", ["#0f4a96", "#519ced", "#efefef", "#f08a8b", "#a52a2b"])
SEQUENTIAL = mcolors.LinearSegmentedColormap.from_list("blue", ["#f4f8fd", "#9dc8f7", "#338ced", "#1757ac", "#0e3d7e"])


# ---------------------------------------------------------------- loading

def load(root, algorithms=ALGOS):
    """One row per request with the statistics of its connection, and one row per run."""
    req_rows, cnx_rows, run_rows = [], [], []
    for platform in ("testbed", "sim"):
        for mpath in sorted((root / platform).glob("rtt_rate_*/*/manifest.json")):
            m = json.loads(mpath.read_text())
            if not m.get("valid") or m["algorithm"] not in algorithms:
                continue
            d = mpath.parent
            key = dict(platform=platform, rate=float(m["network"]["rate_mbit"]), rtt=float(m["network"]["rtt_ms"]),
                       algorithm=m["algorithm"], rep=m["rep"], run_id=m["run_id"])
            run = dict(key)
            if platform == "testbed":
                c = m["bottleneck_counters"]
                run.update(drops=c["dropped"], bneck_pkts=c["packets"], ping_avg=m["ping_ms"]["avg"],
                           ping_mdev=m["ping_ms"]["mdev"], client_s=m["client_duration_s"])
                for label in ("bottleneck_out", "sender_in"):
                    log = (d / "daisy" / f"{label}.tcpdump.log").read_text().split("\n")
                    nums = {line.split(" packets ")[1]: int(line.split()[0]) for line in log if " packets " in line}
                    run[f"{label}_missing"] = nums["received by filter"] - nums["captured"]
                    run[f"{label}_received"] = nums["received by filter"]
            else:
                run.update(lost=m["packets_lost"])
            run_rows.append(run)

            req_rows.append(pd.read_csv(d / m["receiver"] / "client_req.csv", dtype={"cnx_id": str}).assign(**key))
            cc = pd.read_csv(d / m["sender"] / "server_cc.csv", dtype={"cnx_id": str})
            cnx_rows.append(connection_stats(cc, key["rtt"] * 1000).assign(**key))
            if platform == "testbed":
                perf = pd.read_csv(d / m["sender"] / "server_perf.csv", skipinitialspace=True)
                perf = perf.assign(cnx_id=perf["CNX_ID"].str.replace("0x", "", regex=False))
                perf = perf.rename(columns={"retrans.": "retrans", "pkt_sent": "perf_pkt_sent"})
                cnx_rows[-1] = cnx_rows[-1].merge(perf[["cnx_id", "retrans", "spurious", "perf_pkt_sent"]], on="cnx_id")

    req = pd.concat(req_rows, ignore_index=True).rename(columns={"expected_bytes": "size"})
    cnx = pd.concat(cnx_rows, ignore_index=True)
    req = req.merge(cnx, on=["platform", "rate", "rtt", "algorithm", "rep", "run_id", "cnx_id"], how="left")
    req = req[req["ok"] == 1].copy()
    req["fct"] = req["fct_req_us"] / 1000
    req["ttfb"] = req["ttfb_us"] / 1000
    req["bdp"] = req["rate"] * 1e6 / 8 * req["rtt"] / 1000
    req["xbdp"] = req["size"] / req["bdp"]
    req["tx_ms"] = req["size"] * 8 / (req["rate"] * 1000)
    req["ideal"] = req["rtt"] + req["tx_ms"]                 # request + first byte: 1 RTT, then the link at full rate
    req["extra_rtts"] = (req["fct"] - req["ideal"]) / req["rtt"]
    req["rtts_spent"] = (req["fct"] - req["tx_ms"]) / req["rtt"]
    req["queue_rtts"] = (req["rtt_max"] - req["rtt_min"]) / 1000 / req["rtt"]
    req["retx_share"] = req["retrans"] / req["perf_pkt_sent"]
    return req, pd.DataFrame(run_rows)


def connection_stats(cc, rtt_us):
    """Per connection: RTT range, and the first quarter RTT after the handshake (testbed only: needs the state)."""
    rows = []
    for cnx, c in cc.groupby("cnx_id"):
        rtt = c.loc[c["rtt_sample_us"] > 0, "rtt_sample_us"]
        row = {"cnx_id": cnx, "rtt_max": rtt.max(), "rtt_min": rtt.min(), "cwin_max": c["cwin"].max()}
        ready = c[c["state"] >= 14] if c["state"].notna().any() else c.iloc[0:0]
        if len(ready):
            t0 = ready["cnx_time_us"].iloc[0]
            early = c[(c["cnx_time_us"] >= t0) & (c["cnx_time_us"] <= t0 + rtt_us / 4)]
            peak = c.loc[c["peak_bandwidth_estimate_Bps"] > 0, "peak_bandwidth_estimate_Bps"]
            row.update(pacing_ready=ready["pacing_rate_Bps"].iloc[0], cwin_early=early["cwin"].max(),
                       inflight_early=early["bytes_in_transit"].max(), first_peak_bw=peak.iloc[0] if len(peak) else np.nan)
        rows.append(row)
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- plot helpers

def figure(title, subtitle, size=(7.2, 4.6), **subplots):
    fig, axes = plt.subplots(figsize=size, layout="constrained", **subplots)
    x, inch = 0.08 / size[0], 1 / size[1]
    fig.text(x, 1 - 0.08 * inch, title, ha="left", va="top", fontsize=12.5, fontweight="bold")
    fig.text(x, 1 - 0.34 * inch, subtitle, ha="left", va="top", fontsize=9, color=TEXT_LIGHT, linespacing=1.35)
    fig.get_layout_engine().set(rect=(0, 0, 1, 1 - (0.6 + 0.15 * subtitle.count("\n")) * inch))
    return fig, axes


def legend(fig, algos, extra=()):
    handles = [plt.Line2D([], [], lw=1.8, ms=6.5, mec="white", mew=1, **STYLE[a]) for a in algos]
    handles += [h for h, _ in extra]
    fig.legend(handles, list(algos) + [t for _, t in extra], loc="outside lower center", ncols=len(handles))


def size_axis(ax, sizes, rotate=True):
    ax.set_xscale("log")
    ax.set_xticks(sizes, [size_label(s) for s in sizes], rotation=35 if rotate else 0,
                  ha="right" if rotate else "center", rotation_mode="anchor")
    ax.xaxis.set_minor_formatter(NullFormatter())
    ax.tick_params(axis="x", which="minor", length=0)
    ax.grid(False, axis="x")


def log_axis(ax, axis="y", fmt=lambda v: f"{v:g}"):
    getattr(ax, f"set_{axis}scale")("log")
    a = getattr(ax, f"{axis}axis")
    a.set_major_locator(LogLocator(subs=(1, 2, 5)))
    a.set_major_formatter(FuncFormatter(lambda v, _: fmt(v)))
    a.set_minor_formatter(NullFormatter())
    ax.tick_params(axis=axis, which="minor", length=0)


def end_labels(ax, series, min_gap=11):
    """Name every line at its last point; labels that would overlap are pushed apart, with a thin connector."""
    ax.figure.canvas.draw()
    ends = sorted(((y, x, a) for a, (x, y) in series.items()), key=lambda e: e[0])
    px = 72 / ax.figure.dpi
    y0 = [ax.transData.transform((x, y))[1] * px for y, x, _ in ends]
    placed = list(y0)
    for _ in range(200):
        for i in range(len(placed) - 1):
            overlap = min_gap - (placed[i + 1] - placed[i])
            if overlap > 0:
                placed[i] -= overlap / 2
                placed[i + 1] += overlap / 2
    for (y, x, a), a0, a1 in zip(ends, y0, placed):
        moved = abs(a1 - a0) > 3
        ax.annotate(a, (x, y), xytext=(18, a1 - a0), textcoords="offset points", va="center", fontsize=9, color=TEXT,
                    annotation_clip=False,
                    arrowprops=dict(arrowstyle="-", color=REFERENCE, lw=0.6, shrinkA=1, shrinkB=5) if moved else None)


def heatmap(ax, table, cmap, norm, fmt, title):
    """table: rows = rate, columns = RTT."""
    ax.imshow(table.values, cmap=cmap, norm=norm, aspect="auto", origin="lower")
    for i in range(table.shape[0]):
        for j in range(table.shape[1]):
            v = table.values[i, j]
            if np.isnan(v):
                continue
            r, g, b, _ = cmap(norm(v))
            light = 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.55
            ax.text(j, i, fmt(v), ha="center", va="center", fontsize=7.5, color=TEXT if light else "white")
    ax.set_xticks(range(table.shape[1]), [f"{c:g}" for c in table.columns], fontsize=8)
    ax.set_yticks(range(table.shape[0]), [f"{r:g}" for r in table.index], fontsize=8)
    ax.grid(False)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.tick_params(length=0)
    ax.set_title(title, fontsize=9.5, loc="left")


def save(fig, out, name):
    fig.savefig(out / f"{name}.png")
    plt.close(fig)
    print(f"  figure {name}.png")


# ---------------------------------------------------------------- figures

def fig_overview(req, out):
    """Every algorithm against cubic, over all 25 networks, by flow size (testbed)."""
    tb = req[req.platform == "testbed"]
    med = tb.groupby(["rate", "rtt", "size", "algorithm"])["fct"].median().unstack()
    ratio = np.log(med[ALGOS].div(med["cubic"], axis=0))
    g = ratio.groupby("size")
    center, low, high = np.exp(g.mean()), np.exp(g.quantile(0.1)), np.exp(g.quantile(0.9))
    sizes = list(center.index)
    fig, ax = figure("Flow completion time compared with cubic",
                     "Testbed. Line: geometric mean over the 25 networks of median FCT / median FCT of cubic.\n"
                     "Whiskers: 10th to 90th percentile over the networks. Below 1 = faster than cubic.")
    others = [a for a in ALGOS if a != "cubic"]
    ax.axhline(1, color=REFERENCE, lw=1, zorder=1)
    ends = {"cubic": (sizes[-1] * 1.05 ** 3, 1.0)}
    for i, a in enumerate(others):
        x = np.array(sizes) * 1.05 ** (i - 2)
        ax.vlines(x, low[a], high[a], color=STYLE[a]["color"], lw=1.2, alpha=0.5, zorder=2)
        ax.plot(x, center[a], lw=1.8, ms=6.5, mec="white", mew=1, zorder=3, **STYLE[a])
        ends[a] = (x[-1], center[a].iloc[-1])
    size_axis(ax, sizes)
    ax.set_xlim(sizes[0] / 1.3, sizes[-1] * 1.9)
    log_axis(ax, fmt=lambda v: f"{v:g}x")
    ax.set_ylim(0.65, 3.4)
    ax.set_xlabel("Flow size")
    ax.set_ylabel("FCT relative to cubic (log scale)")
    end_labels(ax, ends)
    legend(fig, others)
    save(fig, out, "fig1_overview_vs_cubic")


def fig_rounds(req, out, rate=100):
    """RTTs spent per flow, against a slow start model, one panel per RTT (testbed, one rate)."""
    tb = req[(req.platform == "testbed") & (req.rate == rate)]
    rtts = sorted(tb.rtt.unique())
    sizes = sorted(tb["size"].unique())
    fig, axes = figure(f"RTTs needed per flow at {rate} Mbit/s",
                       "Testbed. (FCT - size / rate) / RTT: the time beyond sending at full rate, in round trips. "
                       "Median of 6 flows.\nGray steps: slow start that doubles (x2) or quadruples (x4) a 15 KB window "
                       "every RTT, without losses.", size=(12.5, 4.6), ncols=len(rtts), sharey=True)
    model = {}
    for growth in (2, 4):
        steps = []
        for s in sizes:
            n, sent, w = 0, 0, IW
            while sent < s:
                sent, w, n = sent + w, w * growth, n + 1
            steps.append(n)
        model[growth] = steps
    for ax, rtt in zip(axes, rtts):
        t = tb[tb.rtt == rtt].groupby(["size", "algorithm"])["rtts_spent"].median().unstack()
        for growth, ls in ((2, "-"), (4, (0, (1, 1.5)))):
            ax.step(sizes, model[growth], where="mid", color=REFERENCE, lw=1, ls=ls, zorder=1)
        for a in ALGOS:
            ax.plot(t.index, t[a], lw=1.6, ms=5, mec="white", mew=0.8, zorder=3, **STYLE[a])
        bdp = rate * 1e6 / 8 * rtt / 1000
        ax.axvline(bdp, color=GRID, lw=6, zorder=0)
        ax.annotate("1 BDP", (bdp, 0.98), xycoords=("data", "axes fraction"), xytext=(4, 0), textcoords="offset points",
                    fontsize=8, color=TEXT_LIGHT, va="top")
        ax.set_title(f"RTT {rtt:g} ms", fontsize=10, loc="left")
        size_axis(ax, [10000, 100000, 1000000, 5000000])
        ax.set_xlim(8000, 6.5e6)
    axes[0].set_ylabel("RTTs spent")
    axes[0].set_ylim(0, 12)
    legend(fig, ALGOS, extra=[(plt.Line2D([], [], color=REFERENCE, lw=1), "model x2"),
                              (plt.Line2D([], [], color=REFERENCE, lw=1, ls=(0, (1, 1.5))), "model x4")])
    save(fig, out, "fig2_rtts_per_flow")


def fig_wip_heatmaps(req, out, platform="testbed"):
    t = req[req.platform == platform]
    med = t.groupby(["size", "rate", "rtt", "algorithm"])["fct"].median().unstack()
    change = (med["wip"] / med["cubic"] - 1) * 100
    sizes = sorted(t["size"].unique())
    fig, axes = figure("wip compared with cubic, for every network and flow size",
                       f"{'Testbed' if platform == 'testbed' else 'Simulator'}. Change of the median FCT, in %. "
                       "Blue: wip is faster; red: slower. Rows: rate (Mbit/s); columns: RTT (ms).",
                       size=(12.5, 6.4), nrows=2, ncols=5, sharex=True, sharey=True)
    norm = mcolors.TwoSlopeNorm(vmin=-30, vcenter=0, vmax=30)
    for ax, s in zip(axes.flat, sizes):
        table = change.xs(s).unstack("rtt")
        heatmap(ax, table, DIVERGING, norm, lambda v: f"{v:+.0f}" if abs(v) >= 0.5 else "0", size_label(s))
    for ax in axes[1]:
        ax.set_xlabel("RTT (ms)", fontsize=9)
    for ax in axes[:, 0]:
        ax.set_ylabel("Rate (Mbit/s)", fontsize=9)
    save(fig, out, f"fig3_wip_vs_cubic_{platform}")


def fig_mechanisms(req, out):
    """How fast the first window goes out: pacing rate when the handshake completes, and the window soon after."""
    first = req[(req.platform == "testbed")].drop_duplicates(["run_id", "rate", "rtt", "cnx_id"])
    fig, (a1, a2) = figure("The first round trip after the handshake",
                           "Testbed, all connections. Median over the 5 rates. cubic and wip have the same values, "
                           "so wip's line hides cubic's.", size=(11, 4.5), ncols=2)
    rtts = sorted(first.rtt.unique())
    pacing = first.groupby(["rtt", "algorithm"])["pacing_ready"].median().unstack() / 1000
    ends = {}
    for a in ALGOS:
        a1.plot(pacing.index, pacing[a], lw=1.6, ms=5.5, mec="white", mew=0.8, **STYLE[a])
        ends[a] = (pacing.index[-1], pacing[a].iloc[-1])
    a1.set_title("Pacing rate when the handshake completes", fontsize=10, loc="left")
    log_axis(a1, "x")
    a1.set_xticks(rtts, [f"{r:g}" for r in rtts])
    log_axis(a1)
    a1.set_xlabel("RTT (ms)")
    a1.set_ylabel("kB/s (log scale)")
    a1.annotate("bbr from 50 ms: 2.77 x 15 KB / 250 ms\n= 170 kB/s, whatever the RTT", (10.5, 118), fontsize=8.5,
                color=TEXT_LIGHT, ha="left", va="top")
    early = first.groupby(["rtt", "algorithm"])["cwin_early"].median().unstack() / 1000
    peak = first[first.algorithm == "cubic"].groupby("rtt")["first_peak_bw"].median()
    x = np.geomspace(10, 200, 50)
    a2.plot(x, np.maximum(IW / 1000, np.interp(x, peak.index, peak.values) / 1000 * x / 1000 / 2),
            color=REFERENCE, lw=1, zorder=1)
    a2.annotate("max(15 KB, first bandwidth estimate x RTT / 2)", (x[38], 47), fontsize=8.5, color=TEXT_LIGHT,
                ha="right")
    for a in ["cubic", "wip", "newreno", "bbr1", "bbr", "fast"]:
        a2.plot(early.index, early[a], lw=1.6, ms=5.5, mec="white", mew=0.8, **STYLE[a])
    a2.set_title("Congestion window a quarter RTT later", fontsize=10, loc="left")
    log_axis(a2, "x")
    a2.set_xticks(rtts, [f"{r:g}" for r in rtts])
    a2.set_xlabel("RTT (ms)")
    a2.set_ylabel("KB")
    a2.set_ylim(0, 70)
    legend(fig, ALGOS)
    save(fig, out, "fig4_first_round_trip")
    return pacing, early, peak


def binned(t, column, bins):
    t = t.assign(xbin=pd.cut(t.xbdp, bins))
    m = t.groupby(["xbin", "algorithm"], observed=True)[column].median().unstack()
    centers = np.sqrt([iv.left * iv.right for iv in m.index])
    return m.set_index(pd.Index(centers))


def fig_costs(req, out):
    tb = req[req.platform == "testbed"]
    bins = [0.03, 0.1, 0.3, 1, 3, 10, 30, 100, 1000]
    retx = binned(tb, "retx_share", bins) * 100
    queue = binned(tb, "queue_rtts", bins)
    fig, (a1, a2) = figure("What the flows cost the network",
                           "Testbed. Flows grouped by their size in bandwidth-delay products (BDP); median per group.\n"
                           "The buffer holds 1 BDP, so a full queue adds 1 RTT.", size=(11, 4.6), ncols=2)
    for a in ALGOS:
        a1.plot(retx.index, retx[a], lw=1.6, ms=5.5, mec="white", mew=0.8, **STYLE[a])
        a2.plot(queue.index, queue[a], lw=1.6, ms=5.5, mec="white", mew=0.8, **STYLE[a])
    a1.set_title("Retransmitted packets, % of the packets sent", fontsize=10, loc="left")
    a2.set_title("Queueing delay: highest minus lowest RTT, in RTTs", fontsize=10, loc="left")
    for ax in (a1, a2):
        log_axis(ax, "x")
        ax.set_xlabel("Flow size / BDP")
        ax.set_ylim(bottom=0)
    a1.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}%"))
    legend(fig, ALGOS)
    save(fig, out, "fig5_loss_and_queue")
    return retx, queue


def fig_drops(runs, out):
    tb = runs[runs.platform == "testbed"].assign(share=lambda x: x.drops / (x.bneck_pkts + x.drops) * 100)
    algos = ["cubic", "wip", "newreno", "bbr", "bbr1", "fast"]
    fig, axes = figure("Packets dropped at the bottleneck, per run",
                       "Testbed, tc counter on daisy. % of the packets that reached the bottleneck. Median of 3 runs.\n"
                       "Rows: rate (Mbit/s); columns: RTT (ms).", size=(12.5, 3.6), ncols=len(algos), sharey=True)
    norm = mcolors.Normalize(0, 30)
    for ax, a in zip(axes, algos):
        table = tb[tb.algorithm == a].groupby(["rate", "rtt"])["share"].median().unstack()
        heatmap(ax, table, SEQUENTIAL, norm, lambda v: f"{v:.0f}" if v >= 0.5 else "0", a)
        ax.set_xlabel("RTT (ms)", fontsize=9)
    axes[0].set_ylabel("Rate (Mbit/s)", fontsize=9)
    save(fig, out, "fig6_bottleneck_drops")


def fig_sim_vs_testbed(req, out):
    med = req.groupby(["platform", "rate", "rtt", "algorithm", "size"])["fct"].median().unstack("platform")
    fig, axes = figure("Simulator against testbed",
                       "Median FCT of the same network, algorithm and flow size on both platforms. "
                       "On the diagonal, they agree.", size=(11, 6.6), nrows=2, ncols=3, sharex=True, sharey=True)
    lim = (med.min().min() * 0.8, med.max().max() * 1.25)
    for ax, a in zip(axes.flat, ALGOS):
        m = med.xs(a, level="algorithm")
        ax.plot(lim, lim, color=REFERENCE, lw=1, zorder=1)
        ax.scatter(m["testbed"], m["sim"], s=14, color=STYLE[a]["color"], marker=STYLE[a]["marker"],
                   edgecolors="white", linewidths=0.4, zorder=2)
        r = (m["sim"] / m["testbed"]).median()
        ax.set_title(f"{a}: simulator / testbed, median {r:.2f}", fontsize=10, loc="left")
        ticks = [20, 50, 100, 200, 500, 1000, 2000, 5000]
        labels = [f"{t / 1000:g}k" if t >= 1000 else f"{t}" for t in ticks]
        for axis in ("x", "y"):
            getattr(ax, f"set_{axis}scale")("log")
            getattr(ax, f"set_{axis}ticks")(ticks, labels)
            getattr(ax, f"{axis}axis").set_minor_formatter(NullFormatter())
            ax.tick_params(axis=axis, which="minor", length=0)
        ax.set_xlim(lim)
        ax.set_ylim(lim)
    for ax in axes[1]:
        ax.set_xlabel("Testbed FCT (ms)")
    for ax in axes[:, 0]:
        ax.set_ylabel("Simulator FCT (ms)")
    save(fig, out, "fig7_sim_vs_testbed")

    ratio = (med["sim"] / med["testbed"]).groupby(["rtt", "size"]).median().unstack("size")
    fig, ax = figure("Where the simulator is faster than the testbed",
                     "Median over the 5 rates and 6 algorithms of simulator FCT / testbed FCT. "
                     "Blue: the simulator is faster.", size=(9, 3.6))
    norm = mcolors.TwoSlopeNorm(vmin=0.7, vcenter=1, vmax=1.3)
    heatmap(ax, ratio, DIVERGING, norm, lambda v: f"{v:.2f}", "")
    ax.set_xticklabels([size_label(s) for s in ratio.columns])
    ax.set_xlabel("Flow size")
    ax.set_ylabel("RTT (ms)")
    save(fig, out, "fig8_sim_over_testbed")
    return med


# ---------------------------------------------------------------- numbers for the text

def numbers(req, runs, med):
    pd.set_option("display.width", 220, "display.max_columns", 30, "display.max_rows", 200)
    tb, sim = req[req.platform == "testbed"], req[req.platform == "sim"]
    trun = runs[runs.platform == "testbed"]
    print("\n=== data")
    print("requests:", req.groupby("platform").size().to_dict(), " runs:", runs.groupby("platform").size().to_dict())
    print("ping - configured RTT (ms):", (trun.ping_avg - trun.rtt).describe().round(3).to_dict())
    for label in ("bottleneck_out", "sender_in"):
        share = trun[f"{label}_missing"] / trun[f"{label}_received"]
        print(f"capture {label}: packets missing, median {trun[f'{label}_missing'].median():.0f}, "
              f"share median {share.median():.3f} max {share.max():.3f}")
    print("testbed run time (s): total", round(trun.client_s.sum() / 3600, 2), "h of clients")
    cell = req.groupby(["platform", "rate", "rtt", "algorithm", "size"])["fct"]
    cv = (cell.std() / cell.mean()).groupby("platform").quantile([0.5, 0.9, 0.99]).unstack()
    print("coefficient of variation of the 6 flows per cell:"); print(cv.round(4))

    print("\n=== FCT relative to cubic, geometric mean over networks (testbed | simulator)")
    for name, t in (("testbed", tb), ("sim", sim)):
        m = t.groupby(["rate", "rtt", "size", "algorithm"])["fct"].median().unstack()
        r = np.exp(np.log(m[ALGOS].div(m["cubic"], axis=0)).groupby("size").mean())
        print(name); print(r.round(3))
    m = tb.groupby(["rate", "rtt", "size", "algorithm"])["fct"].agg(["min", "max", "median"]).unstack()
    faster = (m["max"]["wip"] < m["min"]["cubic"])
    slower = (m["min"]["wip"] > m["max"]["cubic"])
    print(f"wip vs cubic, 250 cells: all 6 wip flows faster than all 6 cubic flows in {faster.sum()}, "
          f"slower in {slower.sum()}")
    ch = (m["median"]["wip"] / m["median"]["cubic"] - 1) * 100
    print("best wip cells:"); print(ch.sort_values().head(8).round(1))
    print("worst wip cells:"); print(ch.sort_values().tail(8).round(1))
    small = tb[tb.xbdp < 3].groupby(["rate", "rtt", "size", "algorithm"])["fct"].median().unstack()
    print("flows < 3 BDP: wip/cubic geometric mean", round(float(np.exp(np.log(small.wip / small.cubic).mean())), 3),
          " n cells", len(small))

    print("\n=== extra RTTs beyond 1 RTT + size / rate, testbed median")
    for s in (10000, 20000, 50000):
        print(size_label(s)); print(tb[tb["size"] == s].groupby(["rtt", "algorithm"])["extra_rtts"].median()
                                    .unstack()[ALGOS].round(2))
    print("TTFB - RTT (ms), testbed median by algorithm:", (tb.ttfb - tb.rtt).groupby(tb.algorithm).median().round(2).to_dict())

    print("\n=== losses (testbed)")
    print("retransmitted packets, total:", tb.drop_duplicates(["run_id", "rate", "rtt", "cnx_id"])
          .groupby("algorithm")[["retrans", "spurious", "perf_pkt_sent"]].sum().astype(int).to_string())
    print("connections with retransmissions by size/BDP:")
    t = tb.assign(xbin=pd.cut(tb.xbdp, [0, 1, 2, 3, 10, 1000]))
    print(t.groupby(["xbin", "algorithm"], observed=True)["retrans"].apply(lambda s: (s > 0).mean()).unstack()[ALGOS].round(2))
    trun = trun.assign(share=trun.drops / (trun.bneck_pkts + trun.drops) * 100)
    print("bottleneck drops, % of packets, median per algorithm:", trun.groupby("algorithm")["share"].median().round(2).to_dict())

    print("\n=== link use of 5 MB flows (testbed, goodput / rate, median over networks)")
    big = tb[tb["size"] == 5_000_000].assign(util=lambda x: x["size"] * 8 / (x.fct * 1000) / x.rate)
    print(big.groupby("algorithm")["util"].median().round(3).to_dict())
    print("5 MB flows that are at least 10 BDP:", big[big.xbdp >= 10].groupby("algorithm")["util"].median().round(3).to_dict())

    print("\n=== simulator against testbed")
    r = med["sim"] / med["testbed"]
    print("sim/testbed quantiles:", r.quantile([0.05, 0.25, 0.5, 0.75, 0.95]).round(3).to_dict())
    print("share of cells within 10% / 25%:", round(float((abs(np.log(r)) < np.log(1.1)).mean()), 3),
          round(float((abs(np.log(r)) < np.log(1.25)).mean()), 3))
    print("median by algorithm:", r.groupby("algorithm").median().round(3).to_dict())
    print("median by rtt:", r.groupby("rtt").median().round(3).to_dict())
    rel = med.unstack("algorithm")
    for a in ["wip", "bbr", "fast"]:
        x = np.log(rel["testbed"][a] / rel["testbed"]["cubic"])
        y = np.log(rel["sim"][a] / rel["sim"]["cubic"])
        print(f"{a} vs cubic: correlation of log ratios testbed/sim {np.corrcoef(x, y)[0, 1]:.2f}, "
              f"geometric means testbed {np.exp(x.mean()):.3f} sim {np.exp(y.mean()):.3f}")
    print("first bandwidth estimate (kB/s), cubic, testbed by RTT:",
          (tb[tb.algorithm == "cubic"].groupby("rtt")["first_peak_bw"].median() / 1000).round(0).to_dict())


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("results", type=Path, help="folder with testbed/ and sim/ (e.g. ../server_results)")
    ap.add_argument("out", type=Path, help="output folder (e.g. report)")
    args = ap.parse_args()
    if not (args.results / "testbed").is_dir() or not (args.results / "sim").is_dir():
        sys.exit(f"{args.results} must contain testbed/ and sim/")
    figures = args.out / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    print("loading ...")
    req, runs = load(args.results)
    fig_overview(req, figures)
    fig_rounds(req, figures)
    fig_wip_heatmaps(req, figures, "testbed")
    fig_wip_heatmaps(req, figures, "sim")
    fig_mechanisms(req, figures)
    fig_costs(req, figures)
    fig_drops(runs, figures)
    med = fig_sim_vs_testbed(req, figures)
    keys = ["platform", "rate", "rtt", "algorithm", "size"]
    table = req.groupby(keys).agg(flows=("fct", "size"), fct_median_ms=("fct", "median"), fct_min_ms=("fct", "min"),
                                  fct_max_ms=("fct", "max"), ttfb_median_ms=("ttfb", "median"),
                                  extra_rtts_median=("extra_rtts", "median"), retx_share_median=("retx_share", "median"),
                                  queue_rtts_median=("queue_rtts", "median"))
    table.round(4).to_csv(args.out / "medians.csv")
    print("  medians.csv")
    numbers(req, runs, med)


if __name__ == "__main__":
    sys.exit(main())
