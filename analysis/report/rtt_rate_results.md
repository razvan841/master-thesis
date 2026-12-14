# Cold-start flow completion time over 25 networks: testbed and simulator

Analysis of the `rtt_rate` campaigns in `server_results/` (testbed runs of 3–4 December 2026, simulator runs of 4 December 2026). Every figure and number below comes from [`../rtt_rate_report.py`](../rtt_rate_report.py), run as:

```sh
cd analysis
python rtt_rate_report.py ../server_results report
```

## Summary

1. **`wip` is the only algorithm that beats cubic.** Over the 250 combinations of network and flow size, its median FCT is 5% lower on average (geometric mean), and up to 27% lower (1 MB at 200 Mbit/s and 50 ms). It gains only on flows that need several round trips, mostly at RTTs up to 50 ms.
2. **`wip` pays for it with loss.** It retransmits 3.7 times as many packets as cubic, and per run it makes the bottleneck drop 15.8% of the packets against 7.0% for cubic. For a few large flows at long RTTs it is up to 20% slower.
3. **Flows below 2 BDP never lose a packet**, whatever the algorithm. Their FCT depends only on how fast the sender ramps up. The buffer holds 1 BDP, so these flows never fill both the link and the buffer.
4. **picoquic's first round trip matters as much as the growth rate:**
   - **Pacing of the first window:** at RTTs up to 50 ms, cubic paces the first window over most of the RTT, which adds about 0.35 RTT to every short flow.
   - **Window jump at long RTTs:** from 100 ms on, a rule based on the bandwidth estimate enlarges the window right after the handshake. Flows up to 20 KB then finish in 1 RTT, and `wip`'s advantage disappears for flows up to 100 KB.
5. **picoquic's `bbr` starts very slowly.** Its first pacing rate is computed with the default RTT of 250 ms, so from 50 ms RTT on it sends the first data at 170 kB/s (1.4 Mbit/s), whatever the link. Flows of 10–20 KB take 0.25 to 1.1 RTT more than with cubic, and on average `bbr` is 1.2 to 1.6 times slower than cubic at every flow size. `fast` is about as slow. `bbr1` and `newreno` are within 10% of cubic.
6. **The testbed is very repeatable.** The six flows of a measurement point vary by 0.2% (median coefficient of variation). That is small enough to resolve differences of a few percent.
7. **The simulator is 5.6% faster than the testbed (median), with the largest gap at 50 ms RTT.** It reproduces which algorithm is faster or slower, but not by how much:
   - **Agreement:** 67% of the points are within 10% of the testbed.
   - **The 50 ms gap:** at 50 ms the simulator is up to 35% faster (median over rates and algorithms). Its window right after the handshake is about 3 times the testbed's.
   - **Size of the effects:** it exaggerates the penalty of `bbr` and `fast`, and understates the gain of `wip`.

## 1. What was measured

| | |
|---|---|
| Networks | 25: rate 10, 20, 50, 100, 200 Mbit/s × RTT 10, 20, 50, 100, 200 ms. Drop-tail buffer of 1 BDP (at least 3 packets) |
| Algorithms | `cubic`, `wip`, `newreno`, `bbr`, `bbr1`, `fast` |
| Flows | 10, 20, 50, 100, 250, 500 KB and 1, 2, 3, 5 MB. Each size twice per run, every flow on a new connection (cold start), 1 s apart |
| Repetitions | 3 runs per algorithm and network, in a random order within each repetition |
| Totals | 450 runs and 9,000 flows per platform. All runs valid, all requests successful |
| Code | thesis `3d18bec`, picoquic fork `e0cc54e1`, on both platforms |

The algorithms, as built from this picoquic version:

| Name | What it is |
|---|---|
| `cubic` | picoquic's Cubic with HyStart, **plus two changes of this fork**: windows are cut by 0.7 (RFC 9438; upstream uses 3/4 and 7/8), and a cut caused by spurious losses is undone. So it is not stock picoquic Cubic |
| `wip` | The forked `cubic` with one difference: in slow start the window grows **4 times per RTT instead of 2** |
| `newreno` | picoquic's NewReno. Same slow start as cubic, plus a larger minimum window at RTTs above 100 ms |
| `bbr` | picoquic's BBRv3 |
| `bbr1` | picoquic's BBRv1 |
| `fast` | picoquic's experimental delay-based algorithm (`fastcc.c`) |

`cubic`, `wip` and `newreno` share a picoquic rule that matters for short flows: in slow start, the window is raised to at least *peak bandwidth estimate × smoothed RTT / 2* (`picoquic_cc_update_target_cwin_estimation`).

Terms used below:
- **FCT:** from the moment the request is sent to the last byte of the response. The handshake is not included.
- **Ideal FCT:** 1 RTT (request and first byte) plus size / rate (the link at full speed).
- **Extra RTTs:** (FCT − ideal) / RTT, the time lost to congestion control, in round trips.
- **RTTs spent:** (FCT − size / rate) / RTT, the round trips needed beyond the transmission time.
- **BDP:** rate × RTT. "Flow size / BDP" says how many BDPs a flow is.

## 2. Measurement quality

- **Validity:** all 900 runs passed every check of the runners (RTT, socket and capture drops, clean exits, all requests successful).
- **RTT:** on the testbed, ping measured the configured RTT plus 0.50 ms (standard deviation 0.02 ms). That is the base RTT of the testbed, added to every network. At 10 ms it is 5% of the RTT.
- **Repeatability:** the six flows of a point (3 runs × 2) vary very little:

  | Coefficient of variation of the 6 flows | median | 90th percentile | 99th percentile |
  |---|---|---|---|
  | Testbed | 0.21% | 1.4% | 7.8% |
  | Simulator | 0.00% | 0.19% | 2.7% |

  Only 7 of the 1,500 testbed points vary by more than 10%, all with `fast`, `bbr` or `bbr1`; four of them are at 10 Mbit/s.
- **Order of the flows:** the time to the first byte is 1 RTT + 0.98 ms for every algorithm. The handshake and request are the same for all; the differences start with the response.
- **Packet captures:** they miss about 4% of the packets (median 874 per run on the bottleneck side, at most 7.6%), even though tcpdump reports 0 drops by the kernel. The likely cause is that tcpdump is stopped before it has written its last buffer. The runner's capture check only looks at kernel drops, so it misses this. This analysis does not use the captures. Fix before relying on them: start tcpdump with `--immediate-mode`, or wait a second before stopping it.

## 3. Overall comparison

![FCT of every algorithm relative to cubic, by flow size](figures/fig1_overview_vs_cubic.png)

FCT relative to cubic: geometric mean over the 25 networks of the median FCT ratio. Below 1 is faster.

| Flow size | wip | newreno | bbr | bbr1 | fast |
|---|---|---|---|---|---|
| 10 KB | 1.00 | 1.00 | 1.43 | 1.09 | 1.21 |
| 20 KB | 1.00 | 1.00 | 1.60 | 1.06 | 1.36 |
| 50 KB | **0.93** | 1.00 | 1.56 | 1.05 | 1.37 |
| 100 KB | **0.92** | 1.01 | 1.50 | 1.04 | 1.39 |
| 250 KB | **0.90** | 1.00 | 1.47 | 1.02 | 1.42 |
| 500 KB | **0.90** | 0.99 | 1.41 | 1.01 | 1.37 |
| 1 MB | **0.93** | 0.99 | 1.34 | 1.01 | 1.35 |
| 2 MB | 0.96 | 1.01 | 1.25 | 1.01 | 1.30 |
| 3 MB | 0.99 | 1.01 | 1.25 | 1.02 | 1.34 |
| 5 MB | 0.98 | 1.01 | 1.18 | 1.01 | 1.27 |

- **`newreno`** behaves like cubic: the two share their slow start, and short flows rarely leave it.
- **`bbr1`** is within 1–9% of cubic. It is slower only for short flows at 10–20 ms RTT.
- **`bbr` and `fast`** are slower at every size. Their penalty is largest for flows of 20–500 KB, which is where the thesis wants to improve. The spread over the networks is wide: from about cubic's FCT up to 2–3 times it.

## 4. How many round trips a flow needs

![RTTs spent per flow at 100 Mbit/s, one panel per RTT, with a slow start model](figures/fig2_rtts_per_flow.png)

A simple model explains most of the picture. Slow start sends a 15 KB window and multiplies it every round trip: by 2 for cubic, by 4 for `wip`. The number of round trips needed to send a flow is then a step function of its size (gray steps).

- **At RTTs of 10–50 ms**, below 1 BDP, the measurements follow the model: cubic stays within about half an RTT of it. At 50 ms RTT (all rates):

  | Flow size | 10 KB | 20 KB | 50 KB | 100 KB | 250 KB | 500 KB | 1 MB |
  |---|---|---|---|---|---|---|---|
  | cubic, measured | 1.37 | 1.97 | 2.89 | 3.63 | 4.78 | 5.65 | 6.52 |
  | model ×2 | 1 | 2 | 3 | 3 | 5 | 6 | 7 |
  | wip, measured | 1.37 | 1.97 | 2.46 | 2.98 | 3.58 | 4.08 | 4.52 |
  | model ×4 | 1 | 2 | 2 | 3 | 3 | 4 | 4 |

  `wip` saves half a round at 50 KB, more than one from 250 KB, and two at 1 MB. Flows up to 20 KB fit in the first two windows of either algorithm, so `wip` cannot help them.
- **At RTTs of 100–200 ms**, cubic needs far fewer rounds than the model: 2.35 RTT for 1 MB at 200 ms, where the model says 7. The window is then not driven by slow start but by the bandwidth-estimate rule (section 5). For flows up to 1 MB, `wip` brings no gain there.
- **Above 1 BDP** (shaded band), flows fill the link and the buffer and lose packets. How each algorithm recovers then sets the FCT.
- **`bbr` and `fast`** need one to three more rounds than cubic at every size.

## 5. The first round trip after the handshake

![Pacing rate when the handshake completes, and the window a quarter RTT later](figures/fig4_first_round_trip.png)

Three picoquic mechanisms decide how fast a flow starts. None of them is the growth factor that `wip` changes.

**1. The first window is paced.** When the handshake completes, cubic paces at about 1.25 × window / RTT (376 kB/s at 50 ms). The 15 KB initial window therefore leaves over about 0.8 RTT instead of at once. Even a 10 KB flow, which fits in the initial window, loses time:

| Extra RTTs, 10 KB flow | 10 ms | 20 ms | 50 ms | 100 ms | 200 ms |
|---|---|---|---|---|---|
| cubic, wip, newreno | 0.32 | 0.37 | 0.37 | 0.01 | 0.00 |
| bbr | 1.18 | 1.02 | 1.00 | 0.50 | 0.25 |
| bbr1 | 0.92 | 0.53 | 0.37 | 0.01 | 0.00 |
| fast | 0.43 | 0.46 | 0.47 | 0.47 | 0.46 |

At RTTs up to 50 ms, every flow of cubic, `wip` and `newreno` loses about 0.35 RTT this way. For a 10 KB flow that is a quarter of its FCT, and no growth factor can win it back.

**2. Above 100 ms, the window jumps right after the handshake.** In slow start, cubic raises its window to at least *peak bandwidth estimate × RTT / 2*. The first estimate comes from the handshake packets, not from the link. It is about 590 kB/s on every network (326 kB/s at 10 ms RTT), whether the link carries 10 or 200 Mbit/s.
- **Up to 50 ms**, half of 590 kB/s × RTT is below the 15 KB initial window, so nothing happens.
- **At 100 ms** the window jumps to about 30 KB, and **at 200 ms** to about 59 KB (right panel; the gray curve is the formula). The pacing rate rises with it.

This is why flows up to 20 KB finish in 1 RTT at 100–200 ms. It is also why `wip` gains nothing there for flows up to 100 KB: both algorithms start from the jumped window. `newreno` has the same rule. At 200 ms it also starts from twice the initial window, through its long-RTT rule, which is why its first pacing rate is higher (left panel).

**3. `bbr` paces the first data at 170 kB/s on every network.** `BBRInitPacingRate` (`bbr.c`) uses the default RTT of 250 ms (`PICOQUIC_INITIAL_RTT`) when no RTT has been measured yet, which is the case when the connection is created. 2.77 × 15,360 B / 0.25 s = 170,189 B/s, exactly the value logged from 50 ms RTT on. At 10–20 ms the first rate is higher (about 365 kB/s), but still below cubic's. The first window then takes up to one more RTT. This is an implementation choice of picoquic's BBR, not of BBR itself: keep it in mind if `bbr` is used as a baseline.

## 6. `wip` against `cubic`, network by network

![wip compared with cubic on the testbed, for every network and flow size](figures/fig3_wip_vs_cubic_testbed.png)

Change of the median FCT. Rows: rate; columns: RTT. Blue: `wip` is faster.

- **Where it helps:** mostly flows of 50 KB to 1 MB at RTTs of 10–50 ms and rates of 50 Mbit/s or more, by 12–27%. The largest gains are at 50 ms and 100–200 Mbit/s: −25% for 500 KB, −27% for 1 MB at 200 Mbit/s. At 100–200 ms, `wip` still gains up to 11% on some flows of 250 KB to 1 MB.
- **Where it changes nothing, or little:**
  - **10 and 20 KB:** these flows fit in the first two windows.
  - **RTTs of 100–200 ms, flows up to 100 KB:** both algorithms start from the window jump of section 5.
  - **At 10 Mbit/s,** most flows are several BDPs and limited by the link, so the changes are small.
- **Where it hurts:** some large flows at long RTTs, for different reasons:
  - **3 MB at 50 Mbit/s and 200 ms (2.4 BDP), +20%:** `wip` fills the whole buffer. Its highest RTT is 400 ms against 305 ms for cubic, with only 12–15 lost packets.
  - **2 MB at 50 Mbit/s and 100 ms (3.2 BDP), +15%:** in two of the three runs, `wip` loses about 70 packets per flow. In the third it loses none and is faster than cubic.
  - **3 MB at 200 Mbit/s and 200 ms (0.6 BDP), +12%:** neither algorithm loses a packet or leaves slow start. Yet `wip`'s window stays smaller than cubic's (2.5–3.2 MB against 3.1–3.4 MB). These logs don't show why. The interaction between ×4 growth and the bandwidth-estimate rule of section 5 is the first place to look.
- **How certain:** in 116 of the 250 points, all 6 `wip` flows are faster than all 6 cubic flows. In 19, all are slower. Over flows below 3 BDP, `wip` is 5.7% faster on average (geometric mean, 155 points).

The simulator gives the same pattern with smaller gains at 50 ms ([figure](figures/fig3_wip_vs_cubic_sim.png)), because its cubic already gets the window jump there (section 8).

## 7. What the flows cost the network

![Retransmitted packets and queueing delay by flow size in BDPs](figures/fig5_loss_and_queue.png)

**Loss starts at 2 BDP.** No connection of any algorithm retransmitted a packet while the flow was smaller than 2 BDP. Between 2 and 3 BDP, only `wip` did (a third of its connections). From 3 to 10 BDP, 63–95% of the connections did, depending on the algorithm, and above 10 BDP all of them. With a 1 BDP buffer, a flow below 2 BDP cannot fill the link and the buffer, whatever the window does.

**`wip` loses much more.** Totals over all testbed connections:

| | cubic | wip | newreno | bbr | bbr1 | fast |
|---|---|---|---|---|---|---|
| Packets sent | 1,414,294 | 1,700,102 | 1,380,329 | 1,298,729 | 1,380,756 | 1,312,715 |
| Retransmitted | 94,656 | **348,805** | 74,734 | 12,053 | 74,597 | 26,997 |
| Share | 6.7% | **20.5%** | 5.4% | 0.9% | 5.4% | 2.1% |
| Spurious retransmissions | 798 | 16,536 | 0 | 0 | 0 | 0 |

For flows of 10–30 BDP, `wip` retransmits a third of its packets (median), against a tenth for cubic. Multiplying the window by 4 also multiplies the last overshoot before the first loss by 4. `wip`'s 16,536 spurious retransmissions suggest that its long bursts of loss also trigger false loss detections. The fork's undo logic is there to correct exactly that.

**Queueing:** once a flow is larger than about 5 BDP, every algorithm fills the buffer, so the queue adds about 1 RTT. `bbr` included. Between 1 and 3 BDP, `wip` builds twice the queue of cubic (0.50 against 0.24 RTT).

![Packets dropped at the bottleneck per run, for every network](figures/fig6_bottleneck_drops.png)

The bottleneck's own counter shows the same thing per run (all 20 flows together). It drops a median of 15.8% of the packets for `wip`, 7.0% for cubic, 5.2% for `newreno` and `bbr1`, 1.7% for `fast` and 0.9% for `bbr`. `wip` reaches 31–34% on some networks. At 200 Mbit/s and RTTs of 100–200 ms, all flows are at most 2 BDP and nothing is dropped.

## 8. Link use of the large flows

Goodput (size / FCT) of the 5 MB flows, divided by the link rate. Median over the networks:

| | cubic | wip | newreno | bbr | bbr1 | fast |
|---|---|---|---|---|---|---|
| All networks | 0.78 | 0.82 | 0.78 | 0.74 | 0.77 | 0.73 |
| Where 5 MB is at least 10 BDP | 0.88 | 0.89 | 0.86 | 0.85 | 0.87 | 0.82 |

On high-BDP networks a 5 MB flow is only a few BDPs, so even an ideal sender cannot use the link well: at 200 Mbit/s and 200 ms, 5 MB is 1 BDP. The per-network values are in the script's output.

## 9. Simulator against testbed

![Median FCT of every point, simulator against testbed](figures/fig7_sim_vs_testbed.png)

- **Size of the gap:** the simulator's median FCT is 5.6% below the testbed's (median over all points). 67% of the points are within 10%, 85% within 25%, and 5% of them are more than 34% faster in the simulator.
- **Per algorithm:** `bbr` (0.99) and `fast` (0.98) match best; `cubic`, `wip` and `newreno` are at 0.93; `bbr1` at 0.90.

![Simulator FCT / testbed FCT by RTT and flow size](figures/fig8_sim_over_testbed.png)

**The gap is largest at 50 ms RTT** (median 0.90, down to 0.65 for 20 KB). It is also large at single points of 100 and 200 ms: 0.57 for 50 KB at 100 ms, 0.61 for 100 KB at 200 ms. The reason is the window jump of section 5. Right after the handshake, the simulator's cubic window is about 3 times the testbed's, which points to a first bandwidth estimate about 3 times higher:

| Largest cubic window in the first 1.25 RTT (median) | 10 ms | 20 ms | 50 ms | 100 ms | 200 ms |
|---|---|---|---|---|---|
| Testbed | 15.4 KB | 15.4 KB | 15.4 KB | 30.0 KB | 59.1 KB |
| Simulator | 15.4 KB | 19.5 KB | 48.3 KB | 96.4 KB | 192.5 KB |

At 50 ms the simulator crosses the 15 KB initial window and the testbed does not. That is the biggest qualitative difference between the two platforms. The likely cause is that the simulator has no processing time, so the first ACKs arrive perfectly spaced. This was already seen in the earlier Docker comparison.

**How the effects compare.** For each network and flow size, compare an algorithm's FCT relative to cubic on both platforms. The table gives how well these ratios correlate between the platforms, and the average ratio on each:

| Algorithm | Correlation | Testbed (geometric mean) | Simulator |
|---|---|---|---|
| wip | 0.67 | 0.950 | 0.964 |
| bbr | 0.83 | 1.393 | 1.546 |
| fast | 0.88 | 1.334 | 1.461 |

- **Direction:** the simulator reproduces which algorithm is faster.
- **Size:** it exaggerates the penalty of `bbr` and `fast` by about a third, and shows a smaller gain for `wip`. Most of `wip`'s gain is at 50 ms, which is exactly where the simulator's cubic is too fast.

**Use the simulator to try ideas quickly and to see which way they go. Use the testbed for every number that goes into the thesis.** The simulator's window jump at 50 ms is the first thing to keep in mind when its results look better than expected.

## 10. What this means for the thesis

These are observations from the data, not tested designs.

- **For flows up to 2 BDP**, which never lose packets here, FCT is a matter of how much data goes out per round trip. Three things limit that today, in order of the time they cost:
  - **The slow-start growth factor:** up to one or two rounds for flows of 50 KB to 1 MB. `wip` shows the size of that gain: up to 27%.
  - **Pacing the first window over the RTT:** about 0.35 RTT on every flow at RTTs up to 50 ms, including the shortest flows, where no growth factor helps.
  - **The bandwidth-estimate rule:** it already gives a large first window at long RTTs, but only from 100 ms on, and with an estimate taken from the handshake rather than the link.
- **A faster ramp-up has a price**, once flows pass 2 BDP: the overshoot. `wip`'s ×4 triples the retransmissions and drops, and makes some long-RTT flows slower. A design that grows faster needs a way to stop before it overshoots the buffer.
- **`bbr` is a weak baseline here**, for a reason unrelated to BBR's design (its first pacing rate uses a 250 ms default RTT). Say so if it appears in comparisons, or fix the initial rate first.

## 11. Limits of these results

- **Only one flow at a time**, with 1 s of idle time between flows: no competing traffic, no fairness.
- **One buffer size (1 BDP), drop-tail.** Smaller buffers would make the overshoot cost appear earlier; larger buffers, later.
- **6 flows per point.** That is enough given the low variation, but percentiles beyond the median are not meaningful.
- **`cubic` and `wip` are the fork's versions** (multiplier 0.7, undo of spurious cuts). They are not upstream picoquic Cubic.
- **The FCT starts when the request is sent.** With the handshake, every value would be 1 RTT higher, and the relative gains smaller.
- **The testbed adds 0.5 ms of base RTT.**
- **The simulator uses quicperf**, not HTTP/3. Its requests and responses differ by a few bytes.

## 12. Suggested next steps

1. **Fix the packet captures** (`--immediate-mode`), and make the runner compare captured with received packets. Then the captures can measure queueing per packet.
2. **Repeat the grid with buffers of 0.5 and 2 BDP**, to see how the overshoot cost of `wip` moves.
3. **Measure the effect of the initial pacing:** send the first window unpaced, or paced at the link rate, on the testbed. The potential gain is up to 0.35 RTT per short flow.
4. **Add HyStart-like exits or overshoot control to `wip`,** and check whether the loss cost falls while the gain for flows below 2 BDP stays.
5. **Optionally, fix `bbr`'s initial pacing rate** to use the handshake RTT, so that it is a fair baseline.

## Files

- [`medians.csv`](medians.csv): one row per platform, network, algorithm and flow size, with the median, minimum and maximum FCT, TTFB, extra RTTs, retransmission share and queueing delay.
- [`figures/`](figures/): all figures above.
- [`../rtt_rate_report.py`](../rtt_rate_report.py): regenerates the figures and the table, and prints the numbers quoted here.
