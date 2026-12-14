# Cubic against BBR: basic statistics

Flow completion time (FCT) of `cubic` and `bbr` in the 25 `rtt_rate` campaigns. Testbed results unless stated otherwise; section 6 compares them with the simulator.

## Summary

- **`cubic` is faster almost everywhere.** A `bbr` flow takes 39% longer on average. In 233 of the 250 combinations of network and flow size, all `bbr` flows are slower than all `cubic` flows.
- **The difference is largest for small flows and long RTTs.** `bbr` takes 60% longer for 20 KB but 18% longer for 5 MB; 19% longer at 10 ms RTT but 85% longer at 200 ms.
- **`bbr` loses far fewer packets:** it retransmits 0.9% of its packets, `cubic` 6.7%.
- **The simulator matches the testbed well for `bbr`, less well for `cubic`.**

## 1. The data

| | |
|---|---|
| Networks | 25: rate 10, 20, 50, 100, 200 Mbit/s × RTT 10, 20, 50, 100, 200 ms. Buffer: 1 BDP |
| Flow sizes | 10, 20, 50, 100, 250, 500 KB and 1, 2, 3, 5 MB |
| Flows | 6 per algorithm, network and size (3 runs × 2). 1,500 per algorithm on the testbed, and as many in the simulator. All valid |
| `cubic` | This fork's version: the window is cut by 0.7, and cuts caused by late packets are undone |
| `bbr` | picoquic's BBRv3. (`bbr1`, the older BBRv1, is not included) |

- **FCT** runs from sending the request to receiving the last byte. The handshake is not included.
- **Noise is low.** The standard deviation of the 6 flows of one point is typically 0.2% of their mean, for both algorithms. In the worst case it is 9% for `cubic` and 15% for `bbr`.

## 2. Flow completion time by flow size

![Box plots of the FCT by flow size](figures/fig1_fct_boxes.png)

All 25 networks together, 150 flows per row and algorithm, in ms:

| Flow size | cubic mean | cubic median | cubic SD | cubic min – max | bbr mean | bbr median | bbr SD | bbr min – max |
|---|---|---|---|---|---|---|---|---|
| 10 KB | 84 | 70 | 67 | 15 – 208 | 114 | 102 | 83 | 22 – 252 |
| 20 KB | 96 | 102 | 65 | 22 – 216 | 169 | 141 | 133 | 32 – 402 |
| 50 KB | 142 | 153 | 82 | 32 – 253 | 247 | 201 | 188 | 44 – 569 |
| 100 KB | 196 | 193 | 127 | 41 – 436 | 328 | 254 | 255 | 55 – 771 |
| 250 KB | 263 | 259 | 140 | 54 – 603 | 447 | 323 | 336 | 69 – 1,035 |
| 500 KB | 361 | 318 | 189 | 66 – 805 | 570 | 465 | 395 | 81 – 1,261 |
| 1 MB | 529 | 443 | 320 | 88 – 1,378 | 757 | 785 | 492 | 103 – 2,074 |
| 2 MB | 859 | 729 | 580 | 129 – 2,158 | 1,083 | 912 | 669 | 145 – 2,537 |
| 3 MB | 1,158 | 774 | 868 | 172 – 3,083 | 1,404 | 1,295 | 909 | 188 – 3,381 |
| 5 MB | 1,798 | 1,078 | 1,454 | 257 – 4,757 | 2,031 | 1,937 | 1,454 | 274 – 5,066 |

The standard deviations (SD) are large because each row mixes 25 very different networks, not because the measurements are noisy.

## 3. Every network

![FCT against flow size, one panel per network](figures/fig2_fct_every_network.png)

- **Top left (slow link, short RTT):** both algorithms are close to the best possible FCT for all but the smallest flows. The link is the limit, so the algorithm hardly matters.
- **Bottom right (fast link, long RTT):** both are far from the best possible FCT, and `bbr` further than `cubic`. How fast the sender speeds up is the limit.
- **The peak of `bbr` at 10 Mbit/s, 10 ms, 50 KB** is real: it needs longer for 50 KB (112 ms) than for 100 KB (99 ms). In all 6 flows it loses two packets, and in the flow I looked at these were among the last ones, which took several RTTs to detect and resend.
- **The dip of `cubic` after 2 MB** at 200 Mbit/s and 200 ms is caused by the test client, not by `cubic`: see section 7.

## 4. How much slower `bbr` is

![FCT of bbr divided by FCT of cubic, by flow size and by network](figures/fig3_bbr_over_cubic.png)

Median FCT of `bbr` divided by that of `cubic`. The average is the geometric mean over the networks.

| Flow size | Average | Lowest | Highest | Networks where `bbr` is faster |
|---|---|---|---|---|
| 10 KB | 1.43 | 1.21 | 1.59 | 0 of 25 |
| 20 KB | 1.60 | 1.26 | 2.02 | 0 |
| 50 KB | 1.56 | 1.24 | 2.28 | 0 |
| 100 KB | 1.50 | 1.00 | 2.08 | 0 |
| 250 KB | 1.47 | 1.03 | 2.47 | 0 |
| 500 KB | 1.41 | 0.99 | 2.77 | 1 |
| 1 MB | 1.34 | 0.95 | 2.91 | 2 |
| 2 MB | 1.25 | 1.00 | 2.28 | 0 |
| 3 MB | 1.25 | 1.00 | 2.46 | 0 |
| 5 MB | 1.18 | 1.00 | 2.25 | 0 |
| **All** | **1.39** | 0.95 | 2.91 | 3 of 250 |

| RTT | 10 ms | 20 ms | 50 ms | 100 ms | 200 ms |
|---|---|---|---|---|---|
| Average ratio | 1.19 | 1.19 | 1.21 | 1.64 | 1.85 |

**Why the jump from 50 to 100 ms?** `cubic` starts much faster at long RTTs, and `bbr` does not. For the 1 MB flows (median):

| RTT | 10 ms | 20 ms | 50 ms | 100 ms | 200 ms |
|---|---|---|---|---|---|
| Sent in the first RTT, `cubic` | 32 KB | 20 KB | 20 KB | 34 KB | 63 KB |
| Sent in the first RTT, `bbr` | 10 KB | 13 KB | 13 KB | 22 KB | 23 KB |
| Window just after it, `cubic` | 24 KB | 22 KB | 21 KB | **193 KB** | **397 KB** |
| Window just after it, `bbr` | 21 KB | 21 KB | 21 KB | 24 KB | 27 KB |

- **`cubic`** (in picoquic) raises its window to match its estimate of the bandwidth. That only makes a difference at long RTTs.
- **`bbr`** starts at a fixed 170 kB/s from 50 ms RTT on, whatever the link, because picoquic computes this rate with a default RTT of 250 ms. It then speeds up step by step. At 100 and 200 ms, its FCT for flows up to 250 KB is the same on a 10 and a 200 Mbit/s link (within 2%).

So part of the difference comes from how picoquic implements the two algorithms, not from Cubic and BBR themselves.

## 5. Link use, packet loss and queueing

![Goodput in percent of the link rate, by flow size](figures/fig4_link_use.png)

![Retransmitted packets and queueing delay, by flow size](figures/fig5_loss_and_queue.png)

| Flow size | Link use, median | | Retransmitted packets | | Flows with loss | |
|---|---|---|---|---|---|---|
| | **cubic** | **bbr** | **cubic** | **bbr** | **cubic** | **bbr** |
| 10 KB | 3% | 2% | 0% | 0% | 0% | 0% |
| 20 KB | 4% | 3% | 0% | 0% | 0% | 0% |
| 50 KB | 8% | 5% | 0.6% | 0.2% | 4% | 4% |
| 100 KB | 10% | 8% | 2.2% | 0.8% | 12% | 12% |
| 250 KB | 21% | 15% | 3.5% | 1.0% | 24% | 24% |
| 500 KB | 32% | 25% | 4.0% | 0.9% | 40% | 37% |
| 1 MB | 48% | 40% | 6.4% | 1.0% | 55% | 44% |
| 2 MB | 63% | 56% | 6.4% | 1.1% | 62% | 60% |
| 3 MB | 70% | 64% | 7.3% | 1.2% | 76% | 76% |
| 5 MB | 78% | 74% | 7.1% | 0.7% | 88% | 76% |

- **Loss:** `bbr` retransmitted 12,053 of 1,298,729 packets (0.9%), `cubic` 94,656 of 1,414,294 (6.7%). Nearly as many `bbr` flows lose packets, but each loses far fewer.
- **Small flows don't lose packets.** With either algorithm, the smallest flow that lost a packet was 4 BDP.
- **Queueing:** both fill the buffer almost completely with large flows. `bbr` keeps the queue only slightly shorter.

## 6. Testbed and simulator

![Median FCT in the simulator against the testbed](figures/fig6_simulator.png)

| | `cubic` | `bbr` |
|---|---|---|
| Simulator FCT / testbed FCT, median | 0.93 | 0.99 |
| Points within 10% of the testbed | 60% | 95% |
| The same ratio at 50 ms RTT | 0.79 | 0.99 |

- **Same conclusion, larger difference:** in the simulator, `bbr` takes 55% longer than `cubic` on average, against 39% on the testbed.
- **The reason is `cubic`,** which is too fast in the simulator, mostly at 50 ms RTT. `bbr` is about equally fast on both.

## 7. Limits

- **The client's receive limit slows down some 2 MB flows of `cubic`.** The client first allows the server to send only 1 MiB (picoquic's default), and raises this limit while it receives. On fast links with a long RTT, `cubic` reaches it and has to stop, although its window would allow more.
  - **Affected on the testbed:** the 2 MB flows in 7 of the 25 networks, all with an RTT of 100 or 200 ms. They wait for 5 to 20% of their FCT, so `bbr`'s disadvantage at 2 MB is really somewhat larger than shown.
  - **Not affected:** `bbr`, and all other flow sizes. Flows up to 1 MB stay below the limit. For responses above 2 MiB, the client raises it right at the start.
  - **In the simulator,** the 3 and 5 MB flows of `cubic` are affected too, for up to 40% of their FCT.
- One flow at a time, without competing traffic. This says nothing about fairness.
- One buffer size (1 BDP). `cubic`'s loss depends on it.
- 6 flows per point: enough for medians, not for percentiles such as the 99th.

## Files

- `figures/network_*.png`: the FCT at one rate and RTT, for [10 Mbit/s, 10 ms](figures/network_010M_010ms.png), [10 Mbit/s, 200 ms](figures/network_010M_200ms.png), [50 Mbit/s, 50 ms](figures/network_050M_050ms.png), [200 Mbit/s, 10 ms](figures/network_200M_010ms.png) and [200 Mbit/s, 200 ms](figures/network_200M_200ms.png). For other networks, add for example `--networks 100/20 20/100` (rate/RTT) to the command below.
- [`by_size.csv`](by_size.csv): all statistics per flow size and algorithm, including quartiles and 95th percentile.
- [`by_network.csv`](by_network.csv): median FCT of both algorithms for each of the 250 combinations, on the testbed and in the simulator.
- [`../cubic_bbr_report.py`](../cubic_bbr_report.py) makes the graphs and prints the numbers:

```sh
cd analysis
python cubic_bbr_report.py ../server_results report_cubic_bbr
```
