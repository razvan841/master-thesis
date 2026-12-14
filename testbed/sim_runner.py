#!/usr/bin/env python3
"""
Campaigns on the picoquic network simulator (pico_sim), stored like the testbed's results.

The campaign files of runner.py (campaigns/*.yml) run unchanged: same algorithms, repetitions,
network, workload and run IDs. Instead of real machines, every connection of wip_client
becomes one pico_sim simulation: the real picoquic code, in virtual time, over one emulated
bottleneck link. Simulations are fast and run in parallel.

Usage, from testbed/, wherever pico_sim runs (Linux, WSL, or Docker: local/docker-compose.yml):

    python3 sim_runner.py plan campaigns/check-connection.yml                 list the runs, do nothing
    python3 sim_runner.py run  campaigns/check-connection.yml [more.yml ...]  run them (runs already done are skipped)
        --jobs N            simulations in parallel (default: number of CPUs)
        --repetitions N     override the campaign's repetitions
        --rerun-invalid     run again the runs marked invalid

    In Docker:  cd local && docker compose run --rm sim run campaigns/check-connection.yml

Sweeps: network.rate_mbit, rtt_ms and buffer_bdp may be lists. Every combination becomes its
own campaign, named <name>__<rate>M_<rtt>ms_<bdp>bdp.

Results go to results/sim/<campaign>/, with the files and columns of the testbed:
    campaign.yml, simulator.json, runs.csv
    <run_id>/manifest.json
    <run_id>/client/client_req.csv     the columns of wip_client --req-log
    <run_id>/server/server_cc.csv      the columns of wip_server --cc-log, every logging.sample_us
    <run_id>/sim/                      the pico_sim spec of each connection and its output
The manifest names the folders ("receiver": "client", "sender": "server"), as it names the
hosts on the testbed, so one analysis script reads both.

How a campaign maps to pico_sim:
    rate_mbit    data_rate_in_gbps (pico_sim divides it by 1.024^2; compensated here)
    rtt_ms       latency, rtt_ms / 2 in each direction
    buffer_bdp   queue_delay_max = buffer_bdp x rtt_ms, drop-tail, at least 3 packets
    workload     each connection is a quicperf scenario with the same response sizes,
                 sequential or parallel; gap_ms only spaces the connections on the time axis
    (client)     flow_control_max: the flow control limits of wip_client, 64 MiB
The request and response times come from the client's qlog, the congestion control state
from the server's qlog.
"""

import argparse
import concurrent.futures
import copy
import csv
import heapq
import itertools
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

from runner import REPO_DIR, append_runs_csv, expand_campaigns, load_campaign, log, plan_runs, runner_version, utc_now

RESULTS_DIR = REPO_DIR / "results" / "sim"
DEFAULT_PICO_SIM = REPO_DIR / "build" / "picoquic" / "pico_sim"
PICOQUIC_DIR = REPO_DIR / "picoquic"                # pico_sim finds its test certificates here
# flow_control_max: as CLIENT_FLOW_CONTROL_MAX in apps/wip_client.c, so that only congestion control limits the server.
SIM_DEFAULTS = {"request_bytes": 32, "jitter_us": 0, "flow_control_max": 64 * 1024 * 1024}
MIN_QUEUE_BYTES = 3 * 1514                          # as runner.bottleneck_commands
SPEC_LINE_MAX = 1000                                # pico_sim reads spec lines of at most 1023 characters
SIM_TIMEOUT_S = 600                                 # wall time for one simulation

# The columns of wip_client --req-log and wip_server --cc-log.
REQ_FIELDS = ["label", "cnx_index", "cnx_id", "req_index", "stream_id", "path", "expected_bytes", "body_bytes",
              "status", "ok", "t_cnx_start", "t_handshake", "t_ready", "t_request", "t_first_byte", "t_last_byte",
              "ttfb_us", "fct_req_us", "fct_cnx_us", "error"]
CC_FIELDS = ["label", "time_us", "cnx_time_us", "cnx_id", "state", "cc_algo",
             "cwin", "bytes_in_transit", "smoothed_rtt_us", "rtt_min_us", "rtt_sample_us", "rtt_variant_us",
             "pacing_rate_Bps", "bandwidth_estimate_Bps", "peak_bandwidth_estimate_Bps",
             "bytes_sent", "packets_sent", "packets_lost", "timer_losses", "spurious_losses",
             "slow_start_exited", "cc_state", "cc_param"]


# ---------------------------------------------------------------- campaign -> pico_sim

def network_variants(c):
    """One campaign per combination of the network values (a sweep), or the campaign itself."""
    keys = ("rate_mbit", "rtt_ms", "buffer_bdp")
    if not any(isinstance(c["network"][k], list) for k in keys):
        return [c]
    values = [v if isinstance(v, list) else [v] for v in (c["network"][k] for k in keys)]
    variants = []
    for rate, rtt, bdp in itertools.product(*values):
        v = copy.deepcopy(c)
        v["network"].update({"rate_mbit": rate, "rtt_ms": rtt, "buffer_bdp": bdp})
        v["name"] = f"{c['name']}__{rate:g}M_{rtt:g}ms_{bdp:g}bdp"
        variants.append(v)
    return variants


def link_params(net):
    rate, rtt, bdp = float(net["rate_mbit"]), float(net["rtt_ms"]), float(net["buffer_bdp"])
    if rate <= 0 or rtt <= 0 or bdp < 0:
        raise ValueError(f"invalid network {net}")
    return {
        # pico_sim's link sends at data_rate / 1.024^2 ("binary units"); this gives exactly rate_mbit.
        "data_rate_in_gbps": f"{rate / 1000 * 1.024 * 1.024:.9f}",
        "latency_us": max(1, round(rtt * 500)),
        # Bytes * 8 / (Mbit/s) = microseconds.
        "queue_delay_max_us": max(round(bdp * rtt * 1000), math.ceil(MIN_QUEUE_BYTES * 8 / rate)),
    }


def quicperf_scenario(sizes, parallel, request_bytes):
    """One batch stream per response: stream r<i> asks for sizes[i]. Sequential streams
    start when the previous one is complete, as wip_client does without --parallel."""
    parts = []
    for i, size in enumerate(sizes):
        after = f"=r{i - 1}:" if i > 0 and not parallel else ""
        parts.append(f"=r{i}:{after}*1:{request_bytes}:{size};")
    return "".join(parts)


def spec_text(algorithm, link, sim, scenario, qlog_dir, target_us):
    lines = [
        f"main_cc_algo: {algorithm}",
        f"main_scenario_text: {scenario}",
        "main_start_time: 0",
        f"main_target_time: {target_us}",
        "nb_connections: 1",
        f"data_rate_in_gbps: {link['data_rate_in_gbps']}",
        f"latency: {link['latency_us']}",
        f"queue_delay_max: {link['queue_delay_max_us']}",
        f"flow_control_max: {int(sim['flow_control_max'])}",
        f"qlog_dir: {qlog_dir}",
    ]
    if int(sim["jitter_us"]) > 0:
        lines.append(f"jitter: {int(sim['jitter_us'])}")
    if any(len(line) > SPEC_LINE_MAX for line in lines):
        raise ValueError("too many requests on one connection for a pico_sim spec file: lower workload.per_cnx")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- qlogs

def read_qlog(path):
    with open(path) as f:
        trace = json.load(f)["traces"][0]
    return trace["events"], trace.get("description") or path.name.split(".")[0]


def parse_client(events, nb_streams):
    """For each request stream (0, 4, 8, ...): when the request left, and when the first
    byte and the complete response (all bytes up to the FIN) arrived."""
    streams = {4 * k: {"t_request": None, "t_first": None, "t_last": None, "contig": 0, "final": None, "pending": []}
               for k in range(nb_streams)}
    t_ready = None
    t_end = 0
    for ev in events:
        t, name, data = ev[0], ev[2], ev[-1]
        t_end = t
        if name == "packet_sent":
            for f in data.get("frames", ()):
                if f.get("frame_type") == "stream" and f.get("id") in streams and streams[f["id"]]["t_request"] is None:
                    streams[f["id"]]["t_request"] = t
        elif name == "packet_received":
            for f in data.get("frames", ()):
                kind = f.get("frame_type")
                if kind == "handshake_done" and t_ready is None:
                    t_ready = t
                elif kind == "stream" and f.get("id") in streams:
                    s = streams[f["id"]]
                    start, length = f.get("offset", 0), f.get("length", 0)
                    if length > 0 and s["t_first"] is None:
                        s["t_first"] = t
                    if f.get("fin"):
                        s["final"] = start + length
                    # Contiguous bytes received so far, also when frames arrive out of order.
                    if start + length > s["contig"]:
                        heapq.heappush(s["pending"], (start, start + length))
                        while s["pending"] and s["pending"][0][0] <= s["contig"]:
                            s["contig"] = max(s["contig"], heapq.heappop(s["pending"])[1])
                    if s["t_last"] is None and s["final"] is not None and s["contig"] >= s["final"]:
                        s["t_last"] = t
    return streams, t_ready, t_end


def parse_server(events, sample_us):
    """The server's congestion controller, sampled every sample_us from the first event,
    like wip_server --cc-log. qlog only writes the values that changed; the others carry over."""
    # qlog writes congestion_state_updated when the state differs from its last value, which
    # starts at 0: until the first such event, the state is 0 (slow start for cubic and wip).
    m = {"cwnd": None, "bytes_in_flight": None, "smoothed_rtt": None, "min_rtt": None,
         "latest_rtt": None, "pacing_rate": None, "cc_state": 0, "cc_param": None}
    totals = {"bytes_sent": 0, "packets_sent": 0, "packets_lost": 0, "timer_losses": 0}
    samples = []
    if not events:
        return samples, totals
    t_start = events[0][0]
    next_sample = t_start

    def sample(ts):
        samples.append({
            "t": ts, "cnx_time_us": ts - t_start,
            "cwin": m["cwnd"], "bytes_in_transit": m["bytes_in_flight"], "smoothed_rtt_us": m["smoothed_rtt"],
            "rtt_min_us": m["min_rtt"], "rtt_sample_us": m["latest_rtt"],
            "pacing_rate_Bps": None if m["pacing_rate"] is None else m["pacing_rate"] // 8,
            "bytes_sent": totals["bytes_sent"], "packets_sent": totals["packets_sent"],
            "packets_lost": totals["packets_lost"], "timer_losses": totals["timer_losses"],
            "cc_state": m["cc_state"], "cc_param": m["cc_param"],
        })

    for ev in events:
        t, name, data = ev[0], ev[2], ev[-1]
        while next_sample < t:
            sample(next_sample)
            next_sample += sample_us
        if name == "metrics_updated":
            for k in ("cwnd", "bytes_in_flight", "smoothed_rtt", "min_rtt", "latest_rtt", "pacing_rate"):
                if k in data:
                    m[k] = int(data[k])
        elif name == "congestion_state_updated":
            m["cc_state"], m["cc_param"] = int(data["new"]), int(data["cc_param"])
        elif name == "datagram_sent":
            totals["bytes_sent"] += int(data.get("byte_length", 0))
        elif name == "packet_sent":
            totals["packets_sent"] += 1
        elif name == "packet_lost":
            totals["packets_lost"] += 1
            totals["timer_losses"] += data.get("trigger") == "timer"
    while next_sample <= events[-1][0]:
        sample(next_sample)
        next_sample += sample_us
    return samples, totals


# ---------------------------------------------------------------- one run

def simulate_connection(pico_sim, algorithm, link, sim, sizes, parallel, target_us, work_dir):
    qlog_dir = work_dir / "qlog"
    qlog_dir.mkdir(parents=True)
    spec = spec_text(algorithm, link, sim, quicperf_scenario(sizes, parallel, int(sim["request_bytes"])),
                     qlog_dir, target_us)
    (work_dir / "spec.txt").write_text(spec)
    r = {"spec": spec, "client_qlog": None, "server_qlog": None}
    try:
        p = subprocess.run([str(pico_sim), "-S", str(PICOQUIC_DIR), str(work_dir / "spec.txt")],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
                           timeout=SIM_TIMEOUT_S)
        r["returncode"], r["output"] = p.returncode, p.stdout
    except subprocess.TimeoutExpired:
        r["returncode"], r["output"] = -1, f"pico_sim did not finish in {SIM_TIMEOUT_S} s\n"
    clients, servers = sorted(qlog_dir.glob("*.client.qlog")), sorted(qlog_dir.glob("*.server.qlog"))
    if len(clients) == 1 and len(servers) == 1:
        r["client_qlog"], r["server_qlog"] = clients[0], servers[0]
    return r


def run_one_sim(task):
    """Simulate every connection of one run and write its files. Returns the manifest."""
    c, run, out_dir, pico_sim = task["campaign"], task["run"], Path(task["out_dir"]), task["pico_sim"]
    w, logging_cfg = c["workload"], c["logging"]
    sim = {**SIM_DEFAULTS, **(c.get("sim") or {})}
    link = link_params(c["network"])
    t0 = time.time()
    manifest = {
        "run_id": run["run_id"], "campaign": c["name"], "algorithm": run["algorithm"], "rep": run["rep"],
        "platform": "pico_sim", "sender": "server", "router": None, "receiver": "client",
        "network": c["network"], "workload": w, "logging": logging_cfg,
        "sim": {**sim, **link, "pico_sim": str(pico_sim)},
        "versions": task["versions"], "runner_commit": task["versions"].get("thesis_commit"),
        "start_utc": utc_now(),
    }

    # The requests of wip_client, in the same order, grouped into connections.
    sizes = [int(s) for s in w["sizes"]] * int(w["repeat"])
    per_cnx = int(w["per_cnx"]) or len(sizes)
    groups = [sizes[i:i + per_cnx] for i in range(0, len(sizes), per_cnx)]
    target_us = int(c["client_timeout_s"]) * 1_000_000
    gap_us = int(w["gap_ms"]) * 1000
    sample_us = int(logging_cfg["sample_us"])

    for sub in ("client", "server", "sim"):
        (out_dir / sub).mkdir(parents=True, exist_ok=True)
    req_rows, cc_rows, outputs = [], [], []
    returncodes, packets_lost = [], 0
    base = 0            # start of the connection on the run's time axis, in simulated microseconds
    req_index = 0
    with tempfile.TemporaryDirectory(prefix="sim_") as tmp:
        for cnx_index, group in enumerate(groups):
            work = Path(tmp) / f"cnx_{cnx_index:03d}"
            work.mkdir()
            r = simulate_connection(pico_sim, run["algorithm"], link, sim, group, bool(w["parallel"]), target_us, work)
            (out_dir / "sim" / f"cnx_{cnx_index:03d}.spec.txt").write_text(r["spec"])
            outputs.append(f"--- connection {cnx_index}: exit code {r['returncode']}\n{r['output']}")
            returncodes.append(r["returncode"])

            streams, t_ready, t_end, cnx_id = {}, None, 0, ""
            if r["client_qlog"] is not None:
                events, cnx_id = read_qlog(r["client_qlog"])
                streams, t_ready, t_end = parse_client(events, len(group))
                samples, totals = parse_server(read_qlog(r["server_qlog"])[0], sample_us)
                packets_lost += totals["packets_lost"]
                for s in samples:
                    t = s.pop("t")
                    cc_rows.append({**s, "label": run["run_id"], "time_us": base + t, "cnx_id": cnx_id,
                                    "cc_algo": run["algorithm"]})
                if logging_cfg["qlog"]:
                    for side, path in (("client", r["client_qlog"]), ("server", r["server_qlog"])):
                        (out_dir / side / "qlog").mkdir(exist_ok=True)
                        shutil.copy(path, out_dir / side / "qlog" / path.name)

            def at(t):
                return base + t if t is not None else 0
            # quicperf sends its first request as soon as the client has the 1-RTT keys, as
            # wip_client does: that moment is the connection's t_handshake.
            t_handshake = (streams.get(0) or {}).get("t_request")
            for k, size in enumerate(group):
                s = streams.get(4 * k) or {"t_request": None, "t_first": None, "t_last": None, "contig": 0, "final": None}
                complete = s["t_last"] is not None and s["final"] == size
                ok = r["returncode"] == 0 and complete
                if ok:
                    error = ""
                elif r["client_qlog"] is None:
                    error = "pico_sim wrote no qlog"
                elif not complete:
                    error = "response incomplete"
                else:
                    error = f"pico_sim exit code {r['returncode']}"
                req_rows.append({
                    "label": run["run_id"], "cnx_index": cnx_index, "cnx_id": cnx_id, "req_index": req_index,
                    "stream_id": 4 * k, "path": f"/{size}", "expected_bytes": size,
                    "body_bytes": min(s["contig"], size), "status": 0, "ok": int(ok),
                    "t_cnx_start": base,
                    "t_handshake": at(t_handshake), "t_ready": at(t_ready), "t_request": at(s["t_request"]),
                    "t_first_byte": at(s["t_first"]), "t_last_byte": at(s["t_last"]),
                    "ttfb_us": s["t_first"] - s["t_request"] if s["t_first"] is not None and s["t_request"] is not None else 0,
                    "fct_req_us": s["t_last"] - s["t_request"] if ok else 0,
                    "fct_cnx_us": s["t_last"] if ok else 0,
                    "error": error,
                })
                req_index += 1
            base += t_end + gap_us

    with open(out_dir / "client" / "client_req.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=REQ_FIELDS)
        writer.writeheader()
        writer.writerows(req_rows)
    with open(out_dir / "server" / "server_cc.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CC_FIELDS)
        writer.writeheader()
        writer.writerows(cc_rows)
    (out_dir / "sim" / "pico_sim.out").write_text("".join(outputs))

    ok_rows = [r for r in req_rows if r["ok"]]
    checks = {
        "pico_sim_ok": all(rc == 0 for rc in returncodes),
        "all_requests_ok": len(ok_rows) == len(sizes),
    }
    manifest.update({
        "end_utc": utc_now(),
        "wall_time_s": round(time.time() - t0, 3),
        "connections": len(groups),
        "simulated_time_us": base - gap_us,
        "requests_expected": len(sizes),
        "requests_ok": len(ok_rows),
        "median_fct_ms": round(statistics.median(r["fct_req_us"] for r in ok_rows) / 1000, 3) if ok_rows else None,
        "packets_lost": packets_lost,
        "bottleneck_counters": None,
        "checks": checks,
        "valid": all(checks.values()),
        "status": "done",
    })
    return manifest


# ---------------------------------------------------------------- commands

def git_commit(path):
    p = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, universal_newlines=True)
    return p.stdout.strip()


def load_variants(paths, repetitions=None):
    """(campaign file, campaign, as in the file?) for every campaign and every sweep combination."""
    variants = []
    for path in expand_campaigns(paths):
        c = load_campaign(path)
        for v in network_variants(c):
            if repetitions is not None:
                v["repetitions"] = repetitions
            link_params(v["network"])        # fails early on an invalid network
            variants.append((path, v, v is c and repetitions is None))
    return variants


def cmd_plan(args):
    for _, c, _ in load_variants(args.campaigns, args.repetitions):
        runs = plan_runs(c)
        print(f"Campaign {c['name']}: {len(runs)} runs, network {c['network']}, link {link_params(c['network'])}")
        for r in runs:
            done = (args.results / c["name"] / r["run_id"] / "manifest.json").exists()
            print(f"  {r['run_id']}{'   (done)' if done else ''}")
    return 0


def cmd_run(args):
    pico_sim = Path(args.pico_sim)
    if not (pico_sim.is_file() and os.access(pico_sim, os.X_OK)):
        sys.exit(f"pico_sim not found at {pico_sim}. Build it (README, 'Building'), "
                 f"or run this in Docker: cd local && docker compose run --rm sim run ...")
    variants = load_variants(args.campaigns, args.repetitions)
    versions = {"thesis_commit": git_commit(REPO_DIR), "picoquic_commit": git_commit(PICOQUIC_DIR)}

    tasks = []
    for path, c, as_in_file in variants:
        camp_dir = args.results / c["name"]
        camp_dir.mkdir(parents=True, exist_ok=True)
        if as_in_file:
            shutil.copy(path, camp_dir / "campaign.yml")
        else:
            (camp_dir / "campaign.yml").write_text(yaml.safe_dump(c, sort_keys=False))
        (camp_dir / "simulator.json").write_text(json.dumps(
            {"versions": versions, "runner_commit": runner_version(), "pico_sim": str(pico_sim),
             "link": link_params(c["network"]), "sim": {**SIM_DEFAULTS, **(c.get("sim") or {})}}, indent=2))
        for run in plan_runs(c):
            out_dir = camp_dir / run["run_id"]
            manifest_path = out_dir / "manifest.json"
            if manifest_path.exists():
                old = json.loads(manifest_path.read_text())
                if old.get("valid") or not args.rerun_invalid:
                    continue
            if out_dir.exists():
                # An invalid run that is redone, or a run interrupted before its manifest was written.
                shutil.rmtree(out_dir)
            tasks.append({"campaign": c, "run": run, "out_dir": str(out_dir), "camp_dir": str(camp_dir),
                          "pico_sim": str(pico_sim), "versions": versions})

    log(f"{len(tasks)} runs to simulate, {args.jobs} in parallel")
    nb_done = nb_invalid = 0
    pool = concurrent.futures.ProcessPoolExecutor(max_workers=args.jobs)
    try:
        futures = {pool.submit(run_one_sim, t): t for t in tasks}
        for fut in concurrent.futures.as_completed(futures):
            t = futures[fut]
            try:
                m = fut.result()
            except Exception as e:  # a bug or an unreadable qlog: record it, continue with the others
                m = {**t["run"], "campaign": t["campaign"]["name"], "platform": "pico_sim",
                     "status": "error", "valid": False, "error": f"{type(e).__name__}: {e}"}
            Path(t["out_dir"]).mkdir(parents=True, exist_ok=True)
            (Path(t["out_dir"]) / "manifest.json").write_text(json.dumps(m, indent=2))
            append_runs_csv(Path(t["camp_dir"]) / "runs.csv", m)
            nb_done += 1
            nb_invalid += 0 if m["valid"] else 1
            failed = [k for k, v in (m.get("checks") or {}).items() if not v]
            log(f"{nb_done}/{len(tasks)} {m['campaign']} {m['run_id']}: "
                f"{'valid' if m['valid'] else 'INVALID'}, {m.get('requests_ok')}/{m.get('requests_expected')} requests, "
                f"median FCT {m.get('median_fct_ms')} ms"
                + (f", failed: {' '.join(failed)}" if failed else "")
                + (f", error: {m['error']}" if m.get("error") else ""))
    except KeyboardInterrupt:
        log("Interrupted: unfinished runs are redone next time.")
        pool.shutdown(wait=False, cancel_futures=True)
        return 130
    pool.shutdown()
    log(f"{nb_done} runs simulated, {nb_invalid} invalid. Results in {args.results}")
    return 1 if nb_invalid else 0


def main():
    ap = argparse.ArgumentParser(description="Thesis campaigns on the picoquic simulator")
    ap.add_argument("--pico-sim", default=str(DEFAULT_PICO_SIM), help="path of the pico_sim binary")
    ap.add_argument("--results", type=Path, default=RESULTS_DIR, help="results folder (default results/sim)")
    sub = ap.add_subparsers(dest="command")
    for name, help_text in (("plan", "list the runs of the campaigns"), ("run", "run the campaigns")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("campaigns", nargs="+")
        p.add_argument("--repetitions", type=int, help="override the campaigns' repetitions")
        if name == "run":
            p.add_argument("--jobs", type=int, default=os.cpu_count() or 1, help="simulations in parallel")
            p.add_argument("--rerun-invalid", action="store_true", help="run again the runs marked invalid")
    args = ap.parse_args()
    if args.command == "plan":
        return cmd_plan(args)
    if args.command == "run":
        return cmd_run(args)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
