#!/usr/bin/env python3
"""
Basic statistics and graphs of cubic and bbr in the rtt_rate campaigns.

    python cubic_bbr_report.py ../server_results report_cubic_bbr

The results folder must contain testbed/rtt_rate_* and sim/rtt_rate_* (as copied by testbed/pull_results.sh).
Writes <out>/figures/*.png, <out>/by_size.csv (one row per flow size) and <out>/by_network.csv (one row per
network and flow size), and prints the tables of <out>/results.md.
"""

import argparse
import json
import sys
from pathlib import Path

import matplotlib.colors as mcolors
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.ticker import FuncFormatter, NullFormatter

from plot_campaign import REFERENCE, TEXT_LIGHT, size_label
from rtt_rate_report import DIVERGING, STYLE, end_labels, figure, heatmap, legend, load, log_axis, save, size_axis

ALGOS = ["cubic", "bbr"]
NETWORK = ["rate", "rtt"]
LINE = dict(lw=2, ms=7, mec="white", mew=1, zorder=3)


def ms_label(v):
    return f"{v / 1000:g} s" if v >= 1000 else f"{v:g} ms"


def geo_mean(ratio):
    """The right average for ratios: 2x slower and 2x faster cancel out."""
    return float(np.exp(np.log(ratio).mean()))


def ratios(t):
    """Median FCT of bbr / median FCT of cubic, for every network and flow size."""
    med = t.groupby(NETWORK + ["size", "algorithm"])["fct"].median().unstack()
    return med["bbr"] / med["cubic"]


# ---------------------------------------------------------------- figures

def fig_boxes(tb, sizes, out):
    fig, ax = figure("Flow completion time by flow size",
                     "Testbed, all 25 networks together (150 flows per box). Line: median. Box: middle 50% of the flows.\n"
                     "Whiskers: fastest and slowest flow. The spread comes from the different networks, not from noise.",
                     size=(9, 5))
    for k, a in enumerate(ALGOS):
        color = STYLE[a]["color"]
        data = [tb[(tb.algorithm == a) & (tb["size"] == s)]["fct"] for s in sizes]
        ax.boxplot(data, positions=np.arange(len(sizes)) + (k - 0.5) * 0.36, widths=0.28, whis=(0, 100),
                   patch_artist=True, boxprops=dict(facecolor=mcolors.to_rgba(color, 0.3), edgecolor=color),
                   medianprops=dict(color=color, lw=2.5), whiskerprops=dict(color=color), capprops=dict(color=color),
                   manage_ticks=False)
    log_axis(ax, fmt=ms_label)
    ax.set_xticks(range(len(sizes)), [size_label(s) for s in sizes])
    ax.grid(False, axis="x")
    ax.set_xlabel("Flow size")
    ax.set_ylabel("FCT (log scale)")
    boxes = [plt.Rectangle((0, 0), 1, 1, fc=mcolors.to_rgba(STYLE[a]["color"], 0.3), ec=STYLE[a]["color"]) for a in ALGOS]
    fig.legend(boxes, ALGOS, loc="outside lower center", ncols=2)
    save(fig, out, "fig1_fct_boxes")


def fig_grid(tb, sizes, out):
    rates, rtts = sorted(tb.rate.unique()), sorted(tb.rtt.unique())
    med = tb.groupby(NETWORK + ["size", "algorithm"])["fct"].median().unstack()
    fig, axes = figure("Flow completion time in every network",
                       "Testbed. Median FCT of 6 flows, against the flow size. Both axes are logarithmic.\n"
                       "Gray line: the best possible FCT, 1 RTT + size / rate.",
                       size=(12.5, 11), nrows=len(rates), ncols=len(rtts), sharex=True, sharey=True)
    for i, rate in enumerate(rates):
        for j, rtt in enumerate(rtts):
            ax, t = axes[i, j], med.loc[(rate, rtt)]
            ax.plot(sizes, rtt + np.array(sizes) * 8 / (rate * 1000), color=REFERENCE, lw=1.2, zorder=1)
            for a in ALGOS:
                ax.plot(t.index, t[a], **{**LINE, "lw": 1.6, "ms": 5, "mew": 0.6}, **STYLE[a])
            size_axis(ax, [10000, 100000, 1000000, 5000000])
            log_axis(ax, fmt=ms_label)
            ax.set_yticks([10, 100, 1000])
            ax.set_ylim(9, 7000)
            if i == 0:
                ax.set_title(f"RTT {rtt:g} ms", fontsize=10, loc="left")
            if i == len(rates) - 1:
                ax.set_xlabel("Flow size")
        axes[i, 0].set_ylabel(f"{rate:g} Mbit/s\nFCT")
    legend(fig, ALGOS, extra=[(plt.Line2D([], [], color=REFERENCE, lw=1.2), "best possible")])
    save(fig, out, "fig2_fct_every_network")


def fig_network(tb, sizes, out, rate, rtt):
    """One network: median FCT of both algorithms for every flow size, and the difference in % under the axis."""
    g = tb[(tb.rate == rate) & (tb.rtt == rtt)].groupby(["size", "algorithm"])["fct"]
    med, low, high = g.median().unstack(), g.min().unstack(), g.max().unstack()
    fig, ax = figure(f"cubic against bbr at {rate:g} Mbit/s and {rtt:g} ms RTT",
                     "Testbed. Median FCT of 6 flows; thin vertical lines: fastest and slowest of them. "
                     "Both axes are logarithmic.\nGray line: the best possible FCT, 1 RTT + size / rate.", size=(9, 5.2))
    ax.plot(sizes, rtt + np.array(sizes) * 8 / (rate * 1000), color=REFERENCE, lw=1.2, zorder=1)
    for a in ALGOS:
        ax.vlines(sizes, low[a], high[a], color=STYLE[a]["color"], lw=1.2, zorder=2)
        ax.plot(sizes, med[a], **LINE, **STYLE[a])
    size_axis(ax, sizes, rotate=False)
    change = (med["bbr"] / med["cubic"] - 1) * 100
    percent = [f"{change[s]:+.0f}%" if abs(change[s]) >= 0.5 else "0%" for s in sizes]
    ax.set_xticks(sizes, [f"{size_label(s)}\n{p}" for s, p in zip(sizes, percent)], fontsize=9.5)
    ax.annotate("bbr vs cubic", (0, 0), xycoords="axes fraction", xytext=(-8, -22), textcoords="offset points",
                fontsize=8.5, color=TEXT_LIGHT, ha="right", va="center")
    ax.set_xlim(sizes[0] / 1.25, sizes[-1] * 1.25)
    log_axis(ax, fmt=ms_label)
    ax.set_xlabel("Flow size")
    ax.set_ylabel("FCT")
    legend(fig, ALGOS, extra=[(plt.Line2D([], [], color=REFERENCE, lw=1.2), "best possible")])
    save(fig, out, f"network_{rate:03.0f}M_{rtt:03.0f}ms")


def fig_ratio(ratio, sizes, out):
    fig, (a1, a2) = figure("How much slower bbr is than cubic",
                           "Testbed. Median FCT of bbr / median FCT of cubic. 1 = equally fast, 2 = bbr takes twice as long.",
                           size=(11.5, 4.6), ncols=2, width_ratios=[1.25, 1])
    g = ratio.groupby("size")
    a1.axhline(1, color=REFERENCE, lw=1.2, zorder=1)
    a1.vlines(sizes, g.min(), g.max(), color=STYLE["bbr"]["color"], lw=1.4, alpha=0.5, zorder=2)
    a1.plot(sizes, [geo_mean(r) for _, r in g], **LINE, **STYLE["bbr"])
    size_axis(a1, sizes)
    a1.set_ylim(0.8, 3.05)
    a1.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}x"))
    a1.set_xlabel("Flow size")
    a1.set_ylabel("FCT of bbr / FCT of cubic")
    a1.annotate("cubic", (sizes[0], 1), xytext=(0, -5), textcoords="offset points", fontsize=9, va="top", ha="center")
    a1.set_title("By flow size: average and range over the 25 networks", fontsize=10, loc="left")
    table = ratio.groupby(NETWORK).apply(geo_mean).unstack("rtt")
    heatmap(a2, table, DIVERGING, mcolors.TwoSlopeNorm(vmin=0.4, vcenter=1, vmax=2.6), lambda v: f"{v:.2f}", "")
    a2.set_title("By network: average over the 10 flow sizes", fontsize=10, loc="left")
    a2.set_xlabel("RTT (ms)")
    a2.set_ylabel("Rate (Mbit/s)")
    save(fig, out, "fig3_bbr_over_cubic")


def fig_goodput(tb, sizes, out):
    use = tb.groupby(NETWORK + ["size", "algorithm"])["link_use"].median().groupby(["size", "algorithm"])
    mid, low, high = use.median().unstack(), use.quantile(0.25).unstack(), use.quantile(0.75).unstack()
    fig, ax = figure("Share of the link that a flow uses",
                     "Testbed. Goodput (flow size / FCT) in % of the link rate. Line: median of the 25 networks.\n"
                     "Band: middle 50% of the networks.")
    for a in ALGOS:
        ax.fill_between(sizes, low[a], high[a], color=STYLE[a]["color"], alpha=0.12, lw=0)
        ax.plot(sizes, mid[a], **LINE, **STYLE[a])
    size_axis(ax, sizes)
    ax.set_xlim(sizes[0] / 1.2, sizes[-1] * 1.7)
    ax.set_ylim(0, 100)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}%"))
    ax.set_xlabel("Flow size")
    ax.set_ylabel("Goodput / link rate")
    end_labels(ax, {a: (sizes[-1], mid[a].iloc[-1]) for a in ALGOS})
    legend(fig, ALGOS)
    save(fig, out, "fig4_link_use")


def fig_loss_queue(tb, sizes, out):
    total = tb.groupby(["size", "algorithm"])[["retrans", "perf_pkt_sent"]].sum()
    loss = (total["retrans"] / total["perf_pkt_sent"] * 100).unstack()
    queue = (tb.groupby(["size", "algorithm"])["queue_rtts"].mean() * 100).unstack()
    fig, (a1, a2) = figure("Packet loss and queueing delay",
                           "Testbed, all 25 networks together. The buffer holds 1 RTT of data, so a full buffer is 100% "
                           "in the right graph.", size=(11.5, 4.6), ncols=2)
    for ax, table, title in ((a1, loss, "Retransmitted packets, % of all packets sent"),
                             (a2, queue, "Highest minus lowest RTT of a flow, % of the RTT (mean)")):
        for a in ALGOS:
            ax.plot(sizes, table[a], clip_on=False, **LINE, **STYLE[a])
        size_axis(ax, sizes)
        ax.set_xlim(sizes[0] / 1.2, sizes[-1] * 1.9)
        ax.set_title(title, fontsize=10, loc="left")
        ax.set_xlabel("Flow size")
        ax.set_ylim(bottom=0)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}%"))
        end_labels(ax, {a: (sizes[-1], table[a].iloc[-1]) for a in ALGOS})
    a2.annotate("The first 15% are not a queue: 10 KB flows\nshow 2 to 7 ms on every network.", (0.03, 0.99),
                xycoords="axes fraction", fontsize=9, color=TEXT_LIGHT, va="top")
    legend(fig, ALGOS)
    save(fig, out, "fig5_loss_and_queue")


def fig_simulator(req, out):
    med = req.groupby(["platform", "algorithm", "size"] + NETWORK)["fct"].median().unstack("platform")
    lim = (med.min().min() * 0.8, med.max().max() * 1.25)
    ticks = [20, 50, 100, 200, 500, 1000, 2000, 5000]
    fig, axes = figure("Simulator against testbed",
                       "Median FCT of the same network and flow size on both. On the line, they agree; below it, the "
                       "simulator is faster.", size=(10.5, 5.2), ncols=2, sharey=True)
    for ax, a in zip(axes, ALGOS):
        m = med.loc[a]
        ax.plot(lim, lim, color=REFERENCE, lw=1.2, zorder=1)
        ax.scatter(m["testbed"], m["sim"], s=26, edgecolors="white", linewidths=0.6, zorder=2, **STYLE[a])
        ax.set_title(f"{a}", fontsize=10, loc="left")
        for axis in ("x", "y"):
            getattr(ax, f"set_{axis}scale")("log")
            getattr(ax, f"set_{axis}ticks")(ticks, [ms_label(v) for v in ticks], fontsize=8.5)
            getattr(ax, f"{axis}axis").set_minor_formatter(NullFormatter())
            ax.tick_params(axis=axis, which="minor", length=0)
        ax.set_xlim(lim)
        ax.set_ylim(lim)
        ax.set_xlabel("FCT on the testbed")
    axes[0].set_ylabel("FCT in the simulator")
    save(fig, out, "fig6_simulator")


# ---------------------------------------------------------------- numbers

def first_round_trip(root, size=1_000_000):
    """How fast the flows of one size start (testbed): data sent in the first RTT, and the window just after it."""
    rows = []
    for mpath in sorted((root / "testbed").glob("rtt_rate_*/*/manifest.json")):
        m = json.loads(mpath.read_text())
        if not m.get("valid") or m["algorithm"] not in ALGOS:
            continue
        req = pd.read_csv(mpath.parent / m["receiver"] / "client_req.csv", dtype={"cnx_id": str})
        cc = pd.read_csv(mpath.parent / m["sender"] / "server_cc.csv", dtype={"cnx_id": str},
                         usecols=["cnx_id", "cnx_time_us", "state", "cwin", "bytes_sent"])
        for cnx in req.loc[req["expected_bytes"] == size, "cnx_id"]:
            c = cc[(cc["cnx_id"] == cnx) & (cc["state"] >= 14)]          # from the end of the handshake
            t = (c["cnx_time_us"] - c["cnx_time_us"].iloc[0]) / 1000 / m["network"]["rtt_ms"]
            rows.append((m["algorithm"], m["network"]["rtt_ms"], c["bytes_sent"][t <= 1].max() / 1000,
                         c["cwin"][t <= 1.25].max() / 1000))
    t = pd.DataFrame(rows, columns=["algorithm", "rtt", "KB sent in 1 RTT", "window after 1.25 RTT (KB)"])
    print("\n### the first round trip of the", size_label(size), "flows (testbed, median)")
    print(t.groupby(["algorithm", "rtt"]).median().unstack().round(0).to_string())


def markdown(table, index):
    print("| " + " | ".join([index] + [str(c) for c in table.columns]) + " |")
    print("|" + "---|" * (len(table.columns) + 1))
    for i, row in table.iterrows():
        print("| " + " | ".join([str(i)] + [str(v) for v in row]) + " |")
    print()


def numbers(req, runs, out):
    tb, sim = req[req.platform == "testbed"], req[req.platform == "sim"]
    keys = NETWORK + ["size"]
    ratio, ratio_sim = ratios(tb), ratios(sim)
    print("\n### data")
    print("flows:", req.groupby(["platform", "algorithm"]).size().to_dict())
    print("runs:", runs.groupby(["platform", "algorithm"]).size().to_dict())
    ping = runs[runs.platform == "testbed"]
    print("ping - configured RTT, mean (ms):", round((ping.ping_avg - ping.rtt).mean(), 2))
    cell = tb.groupby(keys + ["algorithm"])["fct"]
    print("std / mean of the 6 flows of a point:",
          (cell.std() / cell.mean() * 100).groupby("algorithm").quantile([0.5, 0.9, 1]).unstack().round(2).to_dict("index"))

    print("\n### FCT by flow size (testbed, ms)")
    stats = tb.groupby(["size", "algorithm"])["fct"].agg(
        flows="size", mean="mean", std="std", min="min", p25=lambda x: x.quantile(0.25), median="median",
        p75=lambda x: x.quantile(0.75), p95=lambda x: x.quantile(0.95), max="max")
    total = tb.groupby(["size", "algorithm"])[["retrans", "perf_pkt_sent"]].sum()
    stats["retransmitted_percent"] = total["retrans"] / total["perf_pkt_sent"] * 100
    stats["flows_with_loss_percent"] = tb.groupby(["size", "algorithm"])["retrans"].apply(lambda x: (x > 0).mean() * 100)
    stats["queue_percent_of_rtt"] = tb.groupby(["size", "algorithm"])["queue_rtts"].mean() * 100
    stats["link_use_percent"] = tb.groupby(["size", "algorithm"])["link_use"].median()
    stats.round(3).to_csv(out / "by_size.csv")
    show = stats[["mean", "median", "std", "min", "max"]].round(0).astype(int).unstack()
    show = show[[(c, a) for a in ALGOS for c in ("mean", "median", "std", "min", "max")]]
    markdown(show.set_axis([f"{a} {c}" for c, a in show.columns], axis=1).rename(index=size_label), "Flow size")

    print("### bbr / cubic by flow size")
    g, gs = ratio.groupby("size"), ratio_sim.groupby("size")
    table = pd.DataFrame({"average": g.apply(geo_mean), "lowest": g.min(), "highest": g.max(),
                          "bbr faster (of 25)": (ratio < 1).groupby("size").sum(), "simulator": gs.apply(geo_mean)}).round(2)
    markdown(table.set_axis([size_label(s) for s in table.index]).astype(object), "Flow size")
    print("overall: testbed", round(geo_mean(ratio), 3), " simulator", round(geo_mean(ratio_sim), 3))
    print("by RTT: testbed", ratio.groupby("rtt").apply(geo_mean).round(2).to_dict(),
          " simulator", ratio_sim.groupby("rtt").apply(geo_mean).round(2).to_dict())
    print("by rate: testbed", ratio.groupby("rate").apply(geo_mean).round(2).to_dict())
    lo, hi = cell.min().unstack(), cell.max().unstack()
    print("points where all 6 bbr flows are slower than all 6 cubic flows:", int((lo["bbr"] > hi["cubic"]).sum()),
          " faster:", int((hi["bbr"] < lo["cubic"]).sum()), " of", len(ratio))
    print("bbr faster:", ratio[ratio < 1].round(3).to_dict(), "\nlargest:", ratio.nlargest(5).round(2).to_dict())

    print("\n### loss, queue, link use (testbed)")
    sums = tb.groupby("algorithm")[["retrans", "perf_pkt_sent"]].sum().astype(int)
    print(sums.assign(percent=(sums.retrans / sums.perf_pkt_sent * 100).round(2),
                      flows_with_loss=tb.groupby("algorithm")["retrans"].apply(lambda x: (x > 0).sum())).to_string())
    print("smallest flow with loss, in BDP:", tb[tb.retrans > 0].groupby("algorithm")["xbdp"].min().round(2).to_dict())
    show = stats[["retransmitted_percent", "flows_with_loss_percent", "queue_percent_of_rtt", "link_use_percent"]]
    show = show.unstack()[[(c, a) for c in show.columns for a in ALGOS]].round(1)
    show.columns = [f"{c} {a}" for c, a in show.columns]
    markdown(show.set_axis([size_label(s) for s in show.index]), "Flow size")

    print("### simulator / testbed")
    med = req.groupby(["platform", "algorithm"] + keys)["fct"].median().unstack("platform")
    r = med["sim"] / med["testbed"]
    print(r.groupby("algorithm").describe(percentiles=[0.05, 0.5, 0.95]).round(2).to_string())
    print("within 10%:", (np.abs(r - 1) < 0.1).groupby("algorithm").mean().round(2).to_dict())
    print("median by RTT:", r.groupby(["algorithm", "rtt"]).median().unstack().round(2).to_string())

    points = med.rename(columns={"testbed": "testbed_ms", "sim": "simulator_ms"}).unstack("algorithm")
    points.columns = [f"{a}_{p}" for p, a in points.columns]
    points = points[[f"{a}_{p}" for p in ("testbed_ms", "simulator_ms") for a in ALGOS]]
    points.assign(bbr_over_cubic_testbed=ratio, bbr_over_cubic_simulator=ratio_sim).round(3).to_csv(out / "by_network.csv")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("results", type=Path, help="folder with testbed/ and sim/ (e.g. ../server_results)")
    ap.add_argument("out", type=Path, help="output folder (e.g. report_cubic_bbr)")
    ap.add_argument("--networks", nargs="+", metavar="RATE/RTT", default=["10/10", "10/200", "50/50", "200/10", "200/200"],
                    help="networks that get their own figure, in Mbit/s and ms (default: %(default)s)")
    args = ap.parse_args()
    if not (args.results / "testbed").is_dir() or not (args.results / "sim").is_dir():
        sys.exit(f"{args.results} must contain testbed/ and sim/")
    figures = args.out / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    print("loading ...")
    req, runs = load(args.results, ALGOS)
    req["link_use"] = req["size"] * 8 / (req["fct"] * 1000) / req["rate"] * 100
    tb = req[req.platform == "testbed"]
    sizes = sorted(tb["size"].unique())
    fig_boxes(tb, sizes, figures)
    fig_grid(tb, sizes, figures)
    measured = set(zip(tb.rate, tb.rtt))
    for name in args.networks:
        rate, rtt = (float(v) for v in name.split("/"))
        if (rate, rtt) not in measured:
            known = [", ".join(f"{v:g}" for v in sorted(tb[c].unique())) for c in NETWORK]
            sys.exit(f"no testbed results for {name}. Rates: {known[0]} Mbit/s. RTTs: {known[1]} ms.")
        fig_network(tb, sizes, figures, rate, rtt)
    fig_ratio(ratios(tb), sizes, figures)
    fig_goodput(tb, sizes, figures)
    fig_loss_queue(tb, sizes, figures)
    fig_simulator(req, figures)
    numbers(req, runs, args.out)
    first_round_trip(args.results)


if __name__ == "__main__":
    sys.exit(main())
