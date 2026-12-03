#!/usr/bin/env python3
"""
Plots that compare the congestion control algorithms of one campaign.

    python plot_campaign.py ../results/one_connection

The folder is a campaign folder written by testbed/runner.py or testbed/sim_runner.py
(it contains <run_id>/manifest.json). A folder with several campaigns also works:
every campaign in it is plotted separately.

The plots and the numbers behind them go to <folder>/plots/:
    fct_vs_size        median flow completion time (FCT) for every flow size
    fct_vs_baseline    the same, in % faster or slower than one algorithm (default cubic)
    fct_p95            the slow flows: 95th percentile of the FCT
    fct_cdf            the whole FCT distribution, one panel per flow size
    goodput_vs_size    flow size / FCT, compared with the bottleneck rate
    loss_vs_size       share of packets the sender counted as lost
    queue_vs_size      highest queueing delay a connection caused (highest RTT - lowest RTT)
    cwnd_over_time     congestion window of the largest flow
    summary.csv        all numbers, one line per algorithm and flow size

Only runs that the runner marked valid are used, and only requests that succeeded.
Run `python plot_campaign.py -h` for the options.
"""

import argparse
import json
import sys
from pathlib import Path

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import pandas as pd
    from matplotlib.ticker import FuncFormatter, LogLocator, NullFormatter
except ImportError as e:
    sys.exit(f"{e}. Install the packages first: pip install -r requirements.txt")

# Every algorithm keeps its color and marker in every plot, whichever algorithms are compared.
# The order of the colors is chosen so that neighbors can be told apart with color blindness.
COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
MARKERS = ["o", "s", "^", "D", "v", "P", "X", "<"]
KNOWN_ALGORITHMS = ["wip", "cubic", "bbr", "newreno"]   # slots 1-4; others get the next free slots

TEXT, TEXT_LIGHT, GRID, REFERENCE = "#191919", "#666666", "#e6e6e6", "#8c8c8c"
MIN_SAMPLES_P95 = 20

plt.rcParams.update({
    "figure.dpi": 100, "savefig.dpi": 200, "font.family": "sans-serif", "font.size": 10,
    "text.color": TEXT, "axes.labelcolor": TEXT, "axes.edgecolor": "#bdbdbd", "axes.linewidth": 0.8,
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "axes.axisbelow": True,
    "grid.color": GRID, "grid.linewidth": 0.8, "xtick.color": TEXT_LIGHT, "ytick.color": TEXT_LIGHT,
    "xtick.labelcolor": TEXT, "ytick.labelcolor": TEXT, "legend.frameon": False,
    "pdf.fonttype": 42,   # real text in the PDF, not outlines
})


# ---------------------------------------------------------------- reading a campaign

def find_campaigns(folder):
    """The folder itself, or the campaign folders in it."""
    if any(folder.glob("*/manifest.json")):
        return [folder]
    return sorted({m.parent.parent for m in folder.rglob("manifest.json")})


def load_campaign(folder, include_invalid=False):
    """Returns (requests, congestion control samples, manifests of the runs used)."""
    reqs, ccs, manifests, skipped = [], [], [], []
    for path in sorted(folder.glob("*/manifest.json")):
        m = json.loads(path.read_text())
        run_dir = path.parent
        if m.get("status") != "done":
            skipped.append(f"{run_dir.name}: crashed ({m.get('error', 'no reason recorded')})")
            continue
        if not m["valid"] and not include_invalid:
            failed = [k for k, ok in m.get("checks", {}).items() if not ok]
            skipped.append(f"{run_dir.name}: invalid ({', '.join(failed)})")
            continue
        # The manifest says which folder holds the client's and the server's files,
        # so the same code reads results of the testbed, of Docker and of the simulator.
        run = {"run_id": m["run_id"], "algorithm": m["algorithm"], "rep": m["rep"]}
        req = pd.read_csv(run_dir / m["receiver"] / "client_req.csv", dtype={"cnx_id": str})
        reqs.append(req.assign(**run))
        cc_path = run_dir / m["sender"] / "server_cc.csv"
        if cc_path.exists():
            cc = pd.read_csv(cc_path, dtype={"cnx_id": str},
                             usecols=["cnx_time_us", "cnx_id", "state", "cwin", "rtt_sample_us",
                                      "packets_sent", "packets_lost"])
            ccs.append(cc.assign(**run))
        manifests.append(m)

    for s in skipped:
        print(f"  not used: {s}")
    if not reqs:
        print(f"  no usable runs in {folder}")
        return None

    networks = {json.dumps(m["network"], sort_keys=True) for m in manifests}
    if len(networks) > 1:
        sys.exit(f"{folder}: the runs use different networks, so they cannot be compared:\n  "
                 + "\n  ".join(sorted(networks)))
    versions = {json.dumps(m.get("versions"), sort_keys=True) for m in manifests}
    if len(versions) > 1:
        print("  WARNING: the runs do not all use the same code version (see versions in the manifests)")

    req = pd.concat(reqs, ignore_index=True)
    failed = req[req["ok"] != 1]
    if len(failed):
        print(f"  {len(failed)} of {len(req)} requests failed and are not used")
    req = req[req["ok"] == 1].rename(columns={"expected_bytes": "size"})
    cc = pd.concat(ccs, ignore_index=True) if ccs else None
    return req, cc, manifests


def connection_stats(req, cc):
    """Loss and queueing delay of every connection that carried exactly one request
    (with several, they cannot be attributed to one flow size)."""
    if cc is None:
        return None, None
    per_cnx = req.groupby(["run_id", "cnx_id"])["size"].transform("size")
    single = req.loc[per_cnx == 1, ["run_id", "cnx_id", "size", "fct_cnx_us"]]
    cc = cc.merge(single, on=["run_id", "cnx_id"])
    if cc.empty:
        return None, None

    keys = ["algorithm", "size", "run_id", "cnx_id"]
    counts = cc.groupby(keys)[["packets_sent", "packets_lost"]].max()
    # 0 (or empty, in the simulator) means: no RTT sample yet.
    rtt = cc[cc["rtt_sample_us"] > 0].groupby(keys)["rtt_sample_us"].agg(["min", "max"])
    stats = counts.join(rtt)
    stats["queue_ms"] = (stats["max"] - stats["min"]) / 1000
    return stats.reset_index(), cc


# ---------------------------------------------------------------- helpers for the plots

def size_label(size):
    if size >= 1_000_000:
        return f"{size / 1e6:g} MB"
    if size >= 1000:
        return f"{size / 1e3:g} KB"
    return f"{size:g} B"


class Campaign:
    """Data and settings shared by all plots of one campaign."""

    def __init__(self, folder, req, cc, manifests, args):
        self.out = args.out / folder.name if args.out else folder / "plots"
        self.formats, self.show_title = args.format, not args.no_title
        self.req = req.assign(fct_ms=req["fct_req_us" if args.fct == "request" else "fct_cnx_us"] / 1000)
        self.fct_name = ("Flow completion time" if args.fct == "request"
                         else "Flow completion time incl. handshake")
        self.handshake = args.fct == "connection"
        self.stats, self.cc = connection_stats(self.req, cc)
        self.sizes = sorted(self.req["size"].unique())

        present = set(self.req["algorithm"])
        others = sorted(present - set(KNOWN_ALGORITHMS))
        order = KNOWN_ALGORITHMS + others
        if len(order) > len(COLORS):
            sys.exit(f"At most {len(COLORS) - len(KNOWN_ALGORITHMS)} algorithms besides "
                     f"{', '.join(KNOWN_ALGORITHMS)} can be told apart in one plot")
        self.style = {a: {"color": COLORS[i], "marker": MARKERS[i]} for i, a in enumerate(order)}
        self.algorithms = [a for a in order if a in present]

        m = manifests[0]
        net = m["network"]
        self.rate, self.rtt = float(net["rate_mbit"]), float(net["rtt_ms"])
        self.bdp = self.rate * 1e6 / 8 * self.rtt / 1000
        self.buffer = float(m.get("buffer_bytes") or self.bdp * float(net["buffer_bdp"]))
        simulated = ", simulator" if m.get("platform") == "pico_sim" else ""
        self.network_text = (f"{self.rate:g} Mbit/s, {self.rtt:g} ms RTT, {float(net['buffer_bdp']):g} BDP buffer "
                             f"({m['campaign']}{simulated})")
        n = self.req.groupby(["algorithm", "size"]).size()
        self.n_text = f"{n.min()}" if n.min() == n.max() else f"{n.min()} to {n.max()}"

    def by_size(self, data, column, how):
        """Table: one row per flow size, one column per algorithm."""
        grouped = data.groupby(["size", "algorithm"])[column]
        table = grouped.quantile(how) if isinstance(how, float) else grouped.agg(how)
        return table.unstack().reindex(columns=self.algorithms)

    def figure(self, title, subtitle, size=(7.2, 4.5), **subplots):
        fig, axes = plt.subplots(figsize=size, layout="constrained", **subplots)
        if self.show_title:
            x, inch = 0.08 / size[0], 1 / size[1]           # distances from the edges, in inches
            fig.text(x, 1 - 0.08 * inch, title, ha="left", va="top", fontsize=12.5, fontweight="bold")
            fig.text(x, 1 - 0.34 * inch, f"{subtitle}\n{self.network_text}", ha="left", va="top",
                     fontsize=9, color=TEXT_LIGHT, linespacing=1.35)
            fig.get_layout_engine().set(rect=(0, 0, 1, 1 - 0.74 * inch))
        return fig, axes

    def legend(self, fig):
        handles = [plt.Line2D([], [], lw=1.8, ms=6.5, mec="white", mew=1, **self.style[a]) for a in self.algorithms]
        fig.legend(handles, self.algorithms, loc="outside lower center", ncols=len(self.algorithms))

    def lines(self, ax, table, low=None, high=None):
        """One line per algorithm over the flow size, with optional low-high whiskers."""
        drawn = [a for a in self.algorithms if table[a].notna().any()]
        for i, a in enumerate(drawn):
            # Whiskers of different algorithms are shifted slightly, so that they do not overlap.
            shift = 1.03 ** (i - (len(drawn) - 1) / 2)
            x = table.index * shift
            if low is not None:
                ax.vlines(x, low[a], high[a], color=self.style[a]["color"], lw=1.2, alpha=0.55, zorder=2)
            ax.plot(x, table[a], lw=1.8, ms=6.5, mec="white", mew=1, zorder=3, clip_on=False, **self.style[a])
        ax.set_xscale("log")
        ax.set_xlim(min(self.sizes) / 1.25, max(self.sizes) * 1.7)
        ax.set_xticks(self.sizes, [size_label(s) for s in self.sizes], rotation=30 if len(self.sizes) > 5 else 0,
                      ha="right" if len(self.sizes) > 5 else "center", rotation_mode="anchor")
        ax.xaxis.set_minor_formatter(NullFormatter())
        ax.tick_params(axis="x", which="minor", length=0)
        ax.grid(False, axis="x")
        ax.set_xlabel("Flow size")
        self.end_labels(ax, [(a, table[a].dropna()) for a in drawn])

    def end_labels(self, ax, series):
        """Write the name of every algorithm next to the last point of its line,
        moved apart (with a thin connector) where the lines end close together."""
        ax.figure.canvas.draw()
        ends = sorted(((s.iloc[-1], s.index[-1], a) for a, s in series if len(s)), key=lambda e: e[0])
        if not ends:
            return
        px = 72 / ax.figure.dpi                     # pixels -> points
        y_pt = [ax.transData.transform((x, y))[1] * px for y, x, _ in ends]
        placed = list(y_pt)
        for _ in range(200):                        # push apart only the labels that overlap
            for i in range(len(placed) - 1):
                overlap = 11 - (placed[i + 1] - placed[i])
                if overlap > 0:
                    placed[i] -= overlap / 2
                    placed[i + 1] += overlap / 2
        for (y, x, a), y0, y1 in zip(ends, y_pt, placed):
            moved = abs(y1 - y0) > 3
            ax.annotate(a, (x, y), xytext=(22, y1 - y0), textcoords="offset points", va="center", fontsize=9,
                        color=TEXT, annotation_clip=False,
                        arrowprops=dict(arrowstyle="-", color=REFERENCE, lw=0.6, shrinkA=1, shrinkB=5) if moved else None)

    def reference(self, ax, y, text):
        """A horizontal reference line with its name."""
        ax.axhline(y, color=REFERENCE, lw=1, zorder=1)
        ax.annotate(text, (0, y), xycoords=("axes fraction", "data"), xytext=(4, 3), textcoords="offset points",
                    fontsize=8.5, color=TEXT_LIGHT)

    def save(self, fig, name):
        self.out.mkdir(parents=True, exist_ok=True)
        for fmt in self.formats:
            fig.savefig(self.out / f"{name}.{fmt}")
        plt.close(fig)
        print(f"  {name}")


def log_ms_axis(ax):
    ax.set_yscale("log")
    ax.yaxis.set_major_locator(LogLocator(subs=(1, 2, 5)))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}"))
    ax.yaxis.set_minor_formatter(NullFormatter())
    ax.tick_params(axis="y", which="minor", length=0)


# ---------------------------------------------------------------- the plots

def plot_fct_vs_size(c):
    fig, ax = c.figure(f"{c.fct_name} by flow size",
                       f"Line: median of {c.n_text} flows. Whiskers: 10th to 90th percentile.")
    log_ms_axis(ax)
    median = c.by_size(c.req, "fct_ms", 0.5)
    c.lines(ax, median, c.by_size(c.req, "fct_ms", 0.1), c.by_size(c.req, "fct_ms", 0.9))
    # Lower bound: the request and the first byte take one RTT, then the link sends at full rate.
    x = np.geomspace(min(c.sizes), max(c.sizes), 100)
    best = c.rtt * (2 if c.handshake else 1) + x * 8 / (c.rate * 1000)
    ax.plot(x, best, color=REFERENCE, lw=1, zorder=1)
    ax.annotate("best possible: " + ("2 RTTs" if c.handshake else "1 RTT") + " + size / rate", (x[30], best[30]),
                xytext=(0, -13), textcoords="offset points", fontsize=8.5, color=TEXT_LIGHT)
    ax.set_ylim(bottom=best[0] * 0.75)
    ax.set_ylabel("FCT (ms, log scale)")
    c.legend(fig)
    c.save(fig, "fct_vs_size")


def plot_fct_vs_baseline(c, baseline):
    if baseline not in c.algorithms or len(c.algorithms) < 2:
        print(f"  fct_vs_baseline skipped: needs '{baseline}' and another algorithm (see --baseline)")
        return
    median = c.by_size(c.req, "fct_ms", 0.5)
    change = (median.div(median[baseline], axis=0) - 1) * 100
    fig, ax = c.figure(f"FCT compared with {baseline}",
                       f"Difference of the median FCT ({c.n_text} flows per point). Below 0 = faster than {baseline}.")
    ax.axhline(0, color=REFERENCE, lw=1, zorder=1)
    c.lines(ax, change)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:+g}%" if v else "0%"))
    ax.set_ylabel(f"FCT difference from {baseline}")
    c.legend(fig)
    c.save(fig, "fct_vs_baseline")


def plot_fct_p95(c):
    n = c.req.groupby(["algorithm", "size"]).size().min()
    if n < MIN_SAMPLES_P95:
        print(f"  fct_p95 skipped: only {n} flows per point, at least {MIN_SAMPLES_P95} are needed")
        return
    fig, ax = c.figure("Slow flows: 95th percentile of the FCT",
                       f"5% of the {c.n_text} flows per point took longer than this.")
    log_ms_axis(ax)
    c.lines(ax, c.by_size(c.req, "fct_ms", 0.95))
    ax.set_ylabel("95th percentile FCT (ms, log scale)")
    c.legend(fig)
    c.save(fig, "fct_p95")


def plot_fct_cdf(c):
    cols = min(4, len(c.sizes))
    rows = -(-len(c.sizes) // cols)
    fig, axes = c.figure("FCT distribution for every flow size",
                         f"Share of the {c.n_text} flows that finished within the time on the x axis.",
                         size=(max(7.2, 2.6 * cols), 1.3 + 2.2 * rows), nrows=rows, ncols=cols, sharey=True, squeeze=False)
    for i, (ax, size) in enumerate(zip(axes.flat, c.sizes)):
        for a in c.algorithms:
            fct = np.sort(c.req.loc[(c.req["size"] == size) & (c.req["algorithm"] == a), "fct_ms"])
            if len(fct):
                ax.step(np.r_[fct[0], fct], np.r_[0, np.arange(1, len(fct) + 1) / len(fct)], where="post",
                        lw=1.8, color=c.style[a]["color"])
        ax.set_title(size_label(size), fontsize=10, loc="left")
        ax.set_ylim(0, 1.02)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.0%}"))
        ax.locator_params(axis="x", nbins=4)
        if i + cols >= len(c.sizes):                # the lowest panel of each column
            ax.set_xlabel("FCT (ms)")
    for ax in axes.flat[len(c.sizes):]:
        ax.set_visible(False)
    fig.supylabel("Share of flows", fontsize=10)
    c.legend(fig)
    c.save(fig, "fct_cdf")


def plot_goodput(c):
    goodput = c.req.assign(goodput=c.req["size"] * 8 / (c.req["fct_ms"] * 1000))
    fig, ax = c.figure("Goodput by flow size",
                       f"Flow size divided by FCT. Median of {c.n_text} flows per point.")
    ax.set_ylim(0, c.rate * 1.1)
    c.lines(ax, c.by_size(goodput, "goodput", 0.5))
    c.reference(ax, c.rate, "bottleneck rate")
    ax.set_ylabel("Goodput (Mbit/s)")
    c.legend(fig)
    c.save(fig, "goodput_vs_size")


def plot_loss(c):
    if c.stats is None:
        print("  loss_vs_size, queue_vs_size, cwnd_over_time skipped: no server log, or several requests per connection")
        return
    sums = c.stats.groupby(["size", "algorithm"])[["packets_lost", "packets_sent"]].sum()
    loss = (sums["packets_lost"] / sums["packets_sent"] * 100).unstack().reindex(columns=c.algorithms)
    fig, ax = c.figure("Packet loss by flow size",
                       "Packets the sender counted as lost, out of all packets it sent.")
    ax.set_ylim(0, max(1, np.nanmax(loss.values) * 1.12))
    c.lines(ax, loss)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}%"))
    ax.set_ylabel("Lost packets")
    c.legend(fig)
    c.save(fig, "loss_vs_size")


def plot_queue(c):
    if c.stats is None:
        return
    fig, ax = c.figure("Queueing delay by flow size",
                       "Highest minus lowest RTT of a connection. Line: median. Whiskers: 10th to 90th percentile.")
    median, low, high = (c.by_size(c.stats, "queue_ms", q) for q in (0.5, 0.1, 0.9))
    full = c.buffer * 8 / (c.rate * 1000)           # time to empty a full buffer
    ax.set_ylim(0, max(full, np.nanmax(high.values)) * 1.12)
    c.lines(ax, median, low, high)
    c.reference(ax, full, "full buffer")
    ax.set_ylabel("Queueing delay (ms)")
    c.legend(fig)
    c.save(fig, "queue_vs_size")


def plot_cwnd(c, size):
    if c.cc is None:
        return
    size = size or max(c.cc["size"])
    cc = c.cc[(c.cc["size"] == size) & (c.cc["cnx_time_us"] <= c.cc["fct_cnx_us"])
              & ~(c.cc["state"] > 14)]              # 14 = ready; above, the connection is closing
    if cc.empty:
        print(f"  cwnd_over_time skipped: no connection with one request of {size} bytes")
        return
    fig, ax = c.figure(f"Congestion window of a {size_label(size)} flow",
                       "Median over all connections, from the start of the connection until half of them are finished.")
    grid = np.arange(0, cc["cnx_time_us"].max() + 1, 2000)
    top = 0
    step = max(len(c.algorithms), len(grid) // 12)  # markers of different algorithms at different times
    for k, a in enumerate(c.algorithms):
        curves = []
        for _, one in cc[cc["algorithm"] == a].groupby(["run_id", "cnx_id"]):
            t, w = one["cnx_time_us"].to_numpy(), one["cwin"].to_numpy(dtype=float)
            i = np.searchsorted(t, grid, side="right") - 1
            curve = np.where(i >= 0, w[np.maximum(i, 0)], np.nan)
            curve[grid > t[-1]] = np.nan
            curves.append(curve)
        if not curves:
            continue
        curves = np.array(curves)
        enough = np.sum(~np.isnan(curves), axis=0) >= max(1, len(curves) / 2)
        line = np.full(len(grid), np.nan)
        line[enough] = np.nanmedian(curves[:, enough], axis=0) / 1000
        top = max(top, np.nanmax(line))
        ax.plot(grid / 1000, line, lw=1.8, color=c.style[a]["color"], marker=c.style[a]["marker"],
                markevery=(step * k // len(c.algorithms), step), ms=6, mec="white", mew=1)
    references = [(c.bdp / 1000, "BDP"), ((c.bdp + c.buffer) / 1000, "BDP + buffer")]
    for y, text in references:
        if y < top * 1.5:
            c.reference(ax, y, text)
            top = max(top, y)
    ax.set_ylim(0, top * 1.12)
    ax.set_xlim(left=0)
    ax.grid(False, axis="x")
    ax.set_xlabel("Time since the start of the connection (ms)")
    ax.set_ylabel("Congestion window (KB)")
    c.legend(fig)
    c.save(fig, "cwnd_over_time")


def write_summary(c):
    grouped = c.req.groupby(["size", "algorithm"])["fct_ms"]
    table = grouped.agg(flows="size", fct_mean_ms="mean", fct_median_ms="median", fct_std_ms="std",
                        fct_min_ms="min", fct_max_ms="max")
    for q in (0.10, 0.25, 0.75, 0.90, 0.95):
        table[f"fct_p{q * 100:.0f}_ms"] = grouped.quantile(q)
    table["ttfb_median_ms"] = c.req.groupby(["size", "algorithm"])["ttfb_us"].median() / 1000
    table["goodput_median_mbit"] = table.index.get_level_values("size") * 8 / (table["fct_median_ms"] * 1000)
    if c.stats is not None:
        sums = c.stats.groupby(["size", "algorithm"])[["packets_sent", "packets_lost"]].sum()
        table["loss_percent"] = sums["packets_lost"] / sums["packets_sent"] * 100
        table["queue_median_ms"] = c.stats.groupby(["size", "algorithm"])["queue_ms"].median()
    c.out.mkdir(parents=True, exist_ok=True)
    table.round(3).to_csv(c.out / "summary.csv")
    print("  summary.csv")


def main():
    ap = argparse.ArgumentParser(description="Plots that compare the congestion control algorithms of a campaign")
    ap.add_argument("folder", type=Path, help="campaign folder, e.g. ../results/one_connection")
    ap.add_argument("--out", type=Path, help="where to write the plots (default: <folder>/plots)")
    ap.add_argument("--format", nargs="+", default=["png", "pdf"], choices=["png", "pdf", "svg"],
                    help="file formats (default: png pdf)")
    ap.add_argument("--baseline", default="cubic", help="algorithm that fct_vs_baseline compares with (default cubic)")
    ap.add_argument("--fct", choices=["request", "connection"], default="request",
                    help="measure the FCT from the request (default) or from the connection start (with the handshake)")
    ap.add_argument("--cwnd-size", type=int, help="flow size in bytes for cwnd_over_time (default: the largest)")
    ap.add_argument("--include-invalid", action="store_true", help="also use runs that the runner marked invalid")
    ap.add_argument("--no-title", action="store_true", help="no titles in the plots (for figures with a LaTeX caption)")
    args = ap.parse_args()

    if not args.folder.is_dir():
        sys.exit(f"{args.folder} is not a folder")
    folders = find_campaigns(args.folder.resolve())
    if not folders:
        sys.exit(f"No results found in {args.folder} (no <run_id>/manifest.json)")
    nb_plotted = 0
    for folder in folders:
        print(folder)
        loaded = load_campaign(folder, args.include_invalid)
        if loaded is None:
            continue
        c = Campaign(folder, *loaded, args)
        plot_fct_vs_size(c)
        plot_fct_vs_baseline(c, args.baseline)
        plot_fct_p95(c)
        plot_fct_cdf(c)
        plot_goodput(c)
        plot_loss(c)
        plot_queue(c)
        plot_cwnd(c, args.cwnd_size)
        write_summary(c)
        print(f"  -> {c.out}")
        nb_plotted += 1
    return 0 if nb_plotted else 1


if __name__ == "__main__":
    sys.exit(main())
