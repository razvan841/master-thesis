# The spurious loss bug in picoquic's Cubic

**In one sentence:** when a packet that Cubic counted as lost turns out to be only late, picoquic tries to undo the window cut, but it either undoes nothing (in congestion avoidance) or undoes too much (in slow start).

| | |
|---|---|
| Where | `cubic_correct_spurious` in `picoquic/cubic.c`, and the code that saves the state for it |
| Original code | upstream commit `0cd55f29`, where this fork started. Line numbers below refer to it |
| Still in upstream? | Yes: the same function is in upstream's `master` on 14 December 2026 |
| Fixed in | `cubic.c` and `wip.c` (commit `e0cc54e1`), and `picocubic.c` |
| Test | `cc_spurious_undo`, in `picoquictest/congestion_test.c` |

## 1. Background: lost or late?

QUIC declares a packet lost when later packets are acknowledged and it is not. Sometimes that is wrong: the packet was only slow, and its acknowledgement arrives after all. This is a **spurious loss**, or a *late packet*.

By then, Cubic has already cut its window. If nothing was really lost, that cut was a mistake and the window should come back. RFC 9438, section 4.9.2, describes how. It is optional (MAY):
1. **Before** cutting, save the window and Cubic's other variables: `cwnd`, `ssthresh`, `W_max`, `K`, the start of the epoch, and `W_est` (called `W_reno` in picoquic).
2. When the loss turns out to be spurious, restore them, unless the window has already grown back.

If the loss was real, the cut was right and it must stay.

## 2. What the original code does wrong

When the window is cut, `cubic_enter_recovery` saves four values: the start of the epoch, the state (slow start or congestion avoidance), `ssthresh` and the window. When a packet turns out to be late, `cubic_correct_spurious` uses them.

### Fault 1: in congestion avoidance, the undo restores nothing

The saved start of the epoch is overwritten during the same cut:

```c
/* cubic_enter_recovery */
162     cubic_state->previous_start_of_epoch = cubic_state->start_of_epoch;   /* saved ... */
        ...
        cubic_enter_avoidance(cubic_state, current_time);

/* cubic_enter_avoidance */
140     cubic_state->start_of_epoch = current_time;
141     cubic_state->previous_start_of_epoch = cubic_state->start_of_epoch;   /* ... and lost again */
```

The undo then computes the window from the Cubic curve, using that start of the epoch (line 232) and `W_last_max` (line 231). The comment says `W_last_max` is "the value before the recovery event", but lines 170 and 174 have just set it to the window at this cut. So the undo computes the curve that **starts at the cut**, which begins at 7/8 of the old window: the reduced window it already had.

**Example:** the window is 400,000 bytes and is cut to 349,640. All the "lost" packets then arrive. The window becomes 349,802 instead of 400,000.

### Fault 2: in slow start, one late packet cancels a cut that was right

In slow start the undo does work: it restores the saved window and sets `ssthresh` back to "unlimited". But it runs for **every** late packet, without asking whether the other losses were real.

That matters because slow start typically ends by overflowing the buffer, which loses many packets at once. If just one of them was only late, the sender goes back to slow start with the window that caused the overflow, and keeps growing.

**Example:** the window is 400,000 bytes, 40 packets are lost, and the window is cut to 305,729. One of the 40 turns out to be late; 39 are really gone. The window jumps back to 400,000, in slow start.

### Fault 3: it doesn't check what caused the cut

The only condition is `ssthresh != UINT64_MAX` (line 230): "the window was cut at some point". So a late packet also cancels a cut that had nothing to do with it, for example one caused by an ECN mark. An ECN mark is a real sign of congestion, whatever happens to other packets.

### A related gap

After a cut, Cubic ignores losses of packets sent before it, because they belong to the same event. The original undo doesn't reset this limit (`recovery_sequence`). In congestion avoidance, real losses among those packets would then be ignored after an undo. In the original this is hidden by fault 1, since the window never comes back anyway. I found it by reading the code, not by a failing test.

## 3. The fix

The same code is used in `cubic.c`, `wip.c` and `picocubic.c`. Line numbers are those of `picocubic.c`.

| Step | Function | What it does |
|---|---|---|
| 1. Save | `cubic_save_undo` (175) | Copies **all** variables into a separate record (`undo`) before the cut changes anything. Nothing else writes to it, so it cannot be overwritten (fault 1). The record is valid only if losses caused the cut (fault 3) |
| 2. Count | `cubic_count_loss_for_undo` (198) | Counts the losses that belong to this cut. An ECN mark makes the record invalid (fault 3) |
| 3. Undo | `cubic_correct_spurious` (286) | Each late packet lowers the count. Only when **all** counted losses were late is the state restored (fault 2), once, and only if the window is still smaller than before the cut. `recovery_sequence` is restored too, so a later real loss cuts the window again |

`picocubic` keeps its own cut of 7/8. The fix only changes what happens when packets turn out to be late. After it, `cubic` and `picocubic` differ only in how much they cut.

**Two choices to know about:**
- **The fix is stricter than the RFC.** The RFC speaks of "the" lost packet and doesn't say what to do with several. Waiting until all of them are late is the cautious choice: as long as one loss was real, the cut stays.
- **The first two losses are not counted.** picoquic ignores isolated losses: in the test, the third consecutive loss triggers the cut. Counting starts at that one, so the two before it have no say in the undo. If only those two were real, the cut is undone, which matches picoquic's rule that two losses alone don't justify a cut.

## 4. Check it yourself

The test calls the algorithms directly with a fixed series of events, so the result is the same every time. Run this in WSL or Linux, in the `picoquic` folder of this repository. The build goes to `~/picoquic-check`, outside the repository; delete it when you are done.

**1. Build and run the test with the fix:**
```sh
cmake -S . -B ~/picoquic-check -DCMAKE_BUILD_TYPE=Release -DPICOQUIC_FETCH_PTLS=ON
cmake --build ~/picoquic-check -j "$(nproc)" --target picoquic_ct
~/picoquic-check/picoquic_ct -S . cc_spurious_undo
```
It prints 15 result lines (5 cases for each of `cubic`, `picocubic` and `wip`). All end in `ok`, followed by `Success.`

**2. Put the old `picocubic.c` back, and watch it fail:**
```sh
cp picoquic/picocubic.c ~/picocubic_fixed.c                          # keep the fixed file
git show 45c6d46f:picoquic/picocubic.c > picoquic/picocubic.c        # picoquic's original logic
cmake --build ~/picoquic-check -j "$(nproc)" --target picoquic_ct
~/picoquic-check/picoquic_ct -S . cc_spurious_undo                  # four lines say WRONG
mv ~/picocubic_fixed.c picoquic/picocubic.c                          # put the fix back
```

**What you should see for `picocubic`** (window in bytes; the window before the cut is always 400,000):

| Case | After the cut | Should become | Original | Fixed |
|---|---|---|---|---|
| 1. All losses were late, congestion avoidance | 349,640 | 400,000 | 349,802 ✗ | 400,000 ✓ |
| 2. All losses were late, slow start | 305,729 | 400,000 | 400,000 ✓ | 400,000 ✓ |
| 3. 40 losses, 1 of them late, slow start | 305,729 | 305,729 | 400,000 ✗ | 305,729 ✓ |
| 4. Cut by an ECN mark, another packet is late | 305,729 | 305,729 | 400,000 ✗ | 305,729 ✓ |
| 5. As case 1, followed by real losses | 349,640 | 400,000, then cut again | 349,802 ✗ | correct ✓ |

With upstream's own `cubic.c` in place of the fork's, `cubic` gives exactly the numbers of the "Original" column. The bug is therefore picoquic's, and not introduced by copying the file.

In cases 2 to 4 the window drops to about 0.76 of its size instead of 0.87, because on the first cut after slow start picoquic applies 7/8 twice. That is how the original works, and the fix doesn't touch it.

**3. To review the change itself:**
```sh
git diff 45c6d46f -- picoquic/picocubic.c
```

## 5. Does it matter in practice?

**On the testbed, fault 2 is the one that counts.** In the `rtt_rate` campaigns (with the fix in `cubic` and `wip`):

| | Connections | With late packets | Where all losses were late |
|---|---|---|---|
| `cubic` | 1,500 | 9 | 0 |
| `wip` | 1,500 | 36 | 0 |

Late packets are rare, and they always came together with real losses. For example, the 5 MB `cubic` flows at 200 Mbit/s and 20 ms had about 900 packets declared lost each, of which 96 to 154 were only late. If such a cut ends slow start, the original code cancels it. `wip` is affected more often because it overshoots further.

**In the simulator, the effect is small and goes both ways.** These are all the `picocubic` downloads I compared: median of 15 [fastest – slowest], in ms. Jitter is a random extra delay, which makes packets arrive out of order.

| Link | Download | Jitter | Original | Fixed | Change |
|---|---|---|---|---|---|
| 200 Mbit/s, 20 ms | 5 MB | none | 352 [352 – 353] | 352 [349 – 353] | 0% |
| 20 Mbit/s, 50 ms | 5 MB | none | 2,194 [2,156 – 2,205] | 2,182 [2,157 – 2,205] | −1% |
| 100 Mbit/s, 50 ms | 50 MB | none | 4,188 [4,181 – 4,189] | 4,188 [4,181 – 4,189] | 0% |
| 100 Mbit/s, 50 ms | 5 MB | 1 ms | 757 [707 – 799] | 791 [700 – 802] | **+4%** |
| 100 Mbit/s, 50 ms | 5 MB | 3 ms | 831 [753 – 857] | 831 [739 – 865] | 0% |
| 100 Mbit/s, 50 ms | 5 MB | 8 ms | 875 [797 – 991] | 855 [720 – 967] | −2% |
| 100 Mbit/s, 50 ms | 50 MB | 1 ms | 4,291 [4,221 – 4,378] | 4,250 [4,218 – 4,308] | −1% |
| 100 Mbit/s, 50 ms | 50 MB | 3 ms | 4,403 [4,323 – 4,432] | 4,315 [4,268 – 4,362] | −2% |
| 100 Mbit/s, 50 ms | 50 MB | 8 ms | 4,378 [4,300 – 5,135] | 4,364 [4,230 – 4,476] | 0% |
| 20 Mbit/s, 50 ms | 20 MB | 3 ms | 8,125 [8,049 – 8,179] | 8,077 [8,036 – 8,180] | −1% |
| 20 Mbit/s, 20 ms | 20 MB | 3 ms | 7,936 [7,930 – 7,962] | 7,929 [7,920 – 7,950] | 0% |

The ranges overlap in every row, and one row is slower with the fix. So the fix makes the algorithm correct, but these runs do not show that it makes downloads faster.

**What was not tested:** the original logic on the real servers. The testbed numbers above show that the situation occurs there, not how much time the bug would cost.

## 6. Consequences for the thesis

- **The existing `rtt_rate` results are not affected.** `cubic` and `wip` already had the fix, and `picocubic` was not part of them.
- **`picocubic` is no longer exactly picoquic's default.** It is the default plus this fix. Say so when using it as a baseline.
- **Comparing `cubic` with `picocubic`** now shows the effect of the cut alone (0.7 against 7/8).
- **The bug could be reported upstream**, with the test as evidence.

## References

- RFC 9438, *CUBIC for Fast and Long-Distance Networks*, section 4.9.2 (Spurious Fast Retransmits): https://www.rfc-editor.org/rfc/rfc9438.html#section-4.9.2
- picoquic's Cubic: https://github.com/private-octopus/picoquic/blob/master/picoquic/cubic.c
