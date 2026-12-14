# How `wip_server` and `wip_client` work

This file explains the code in this folder, function by function, and which parts of picoquic each function uses. How to build and run the programs, and what the log columns mean, is in the main [README](../README.md#testbed-programs-wip_server-and-wip_client).

| File | Content |
|---|---|
| `wip_common.h`, `wip_common.c` | Helpers used by both programs |
| `wip_server.c` | HTTP/3 server with a fixed congestion control algorithm and a congestion control logger |
| `wip_client.c` | HTTP/3 client that downloads a list of documents and times every request |
| `CMakeLists.txt` | Builds picoquic from `../picoquic` and links both programs against it |

## The picoquic model

A picoquic program has three parts:

1. **A QUIC context** (`picoquic_quic_t`). It holds the settings shared by all connections (certificate, default congestion control algorithm, logging) and the list of connections.
2. **A callback per connection.** picoquic calls it for every event on the connection: handshake done, data arrived on a stream, stream finished, connection closed. The application never reads packets itself; it reacts to these events.
3. **A packet loop** (`picoquic_packet_loop_v2`, in `picoquic/sockloop.c`). It owns the UDP socket and repeats three steps:
   - wait for a packet or for the next timer;
   - give the received packets to picoquic, which may call the connection callbacks;
   - ask picoquic for packets to send, and send them.

   Between the steps the loop calls an optional **loop callback**. This is where the application gets control back, to take samples or to stop the loop.

Both programs follow this model. The server uses picoquic's own HTTP/3 server callback (`h3zero_callback`). The client has its own callback, so that it can timestamp every request.

## `wip_common.c`

The header defines `WIP_DEFAULT_PORT` (4433) and `wip_long_opt_t`, which describes a long option: name, whether it takes a value, and the value found.

| Function | What it does | picoquic |
|---|---|---|
| `wip_extract_long_options` | Takes the `--name [value]` options out of `argv`, because picoquic's option parser only knows single letters (`-G`, `-p`, ...). Every option found in the given list gets its value, or `"1"` for a flag such as `--parallel`. Everything else is moved to the front of `argv`, so that `getopt` then sees only picoquic's options and the positional arguments. Returns the new `argc`, or -1 for an unknown long option or a missing value. | none |
| `wip_cid_to_hex` | Writes a connection ID as lowercase hex, e.g. `e1c6b8b987bedb11`. picoquic names its qlog and binlog files the same way, so rows of the client log, the server log and the qlog files can be matched by this ID. | the `picoquic_connection_id_t` type (`id[]`, `id_len`) |
| `wip_open_csv` | Opens a CSV file for appending and writes the header line if the file is empty, so several runs can append to the same file. | none |
| `wip_print_cc_algorithms` | Prints the names of the registered algorithms. Used when `-G` is missing or wrong. | the registry filled by `picoquic_register_all_congestion_control_algorithms()`: `picoquic_congestion_control_algorithms[]` and `picoquic_nb_congestion_control_algorithms` |
| `wip_sleep_ms` | Sleeps between client connections. If a signal interrupts the sleep, it sleeps the time that is left. | none |

## `wip_server.c`

### Data

- `cc_log_header`: the column names of the `--cc-log` file.
- `server_ctx_t`: the state of the logger:
  - the CSV file and the `--label` text;
  - the sampling interval and the time of the next sample;
  - the time of the next flush to disk;
  - the number of samples written.
- `stop_requested`: set by the signal handler, read by the loop callback.

### `handle_signal`

Called on SIGINT (Ctrl-C) or SIGTERM (`kill`, which the runner uses). It only sets `stop_requested = 1`. A signal handler cannot safely do more, so the loop callback does the actual shutdown.

### `server_sample_connections`

Writes one row per open connection to the congestion control log:

1. Loops over the connections with `picoquic_get_first_cnx(quic)` and `picoquic_get_next_cnx(cnx)`.
2. Reads the state with `picoquic_get_cnx_state(cnx)`. It skips connections that are disconnected or have no path.
3. Takes the default path, `cnx->path[0]`, an internal structure from `picoquic_internal.h`. There is only one path because multipath is not used.
4. Calls `picoquic_get_default_path_quality(cnx, &quality)` (public API, `quicctx.c`). It fills a `picoquic_path_quality_t` with:
   - `cwin` and `bytes_in_transit`;
   - the RTTs: `rtt` (smoothed), `rtt_min`, `rtt_sample`, `rtt_variant`;
   - `pacing_rate`;
   - `bytes_sent` and the number of packets `sent`;
   - `lost`, `timer_losses` and `spurious_losses`.
5. Reads three internal path fields that the public API does not give:
   - `bandwidth_estimate`;
   - `peak_bandwidth_estimate`;
   - `is_ssthresh_initialized`, which is set once the algorithm has left slow start.
6. Asks the algorithm for its own state with `cnx->congestion_alg->alg_observe(path, &cc_state, &cc_param)`.
   - Every algorithm implements `alg_observe`, and picoquic's performance log uses it the same way.
   - For `cubic` and `wip`, `cc_state` is 0, 1 or 2 (slow start, recovery, congestion avoidance) and `cc_param` is W_max.
   - It is only called when the algorithm state exists, because `wip_observe` would crash on a null state.
7. Writes the row. The time since the connection started comes from `picoquic_get_cnx_start_time(cnx)`, and the connection ID from `picoquic_get_logging_cnxid(cnx)`.
8. Flushes the file at most once per second. Writes stay cheap, and at most one second of data is lost if the program crashes.

### `server_loop_cb`

The packet loop calls this function at every step, with `cb_mode` saying which step it is:

- `picoquic_packet_loop_ready`: the socket is open. It sets `options->do_time_check = 1`, which asks the loop to call back with a time check before every wait. It then prints `Server ready.`, which the runner waits for.
- `picoquic_packet_loop_time_check`: the loop is about to wait `delta_t` microseconds, until the next picoquic timer. The callback shortens the wait:
  - to the time of the next sample, while connections are open, so that samples are taken on time even when no packets arrive;
  - to at most 100 ms in any case, so that a stop request is seen quickly.
- All other steps (`after_receive`, `after_send`, ...): nothing specific.

After the step-specific part, the callback takes a sample if one is due. If a signal arrived, it returns `PICOQUIC_NO_ERROR_TERMINATE_PACKET_LOOP`, which makes `picoquic_packet_loop_v2` return cleanly.

### `usage`

Prints the server's own options, then picoquic's standard options with `picoquic_config_usage_file(stderr)` (`config.c`).

### `main`

1. **Setup**:
   - `picoquic_register_all_congestion_control_algorithms()` fills the algorithm registry (newreno, cubic, bbr, ..., wip).
   - `picoquic_config_init(&config)` gives every field of `picoquic_quic_config_t` its default value.
2. **Command line**:
   - `wip_extract_long_options` takes out `--cc`, `--cc-log`, `--sample-us`, `--label` and `--help`.
   - `picoquic_config_option_letters` builds the `getopt` string of all picoquic options.
   - `getopt` reads them, and `picoquic_config_command_line` stores each one in `config`. This is how `-G`, `-p`, `-c`, `-k`, `-w`, `-F`, `-q`, `-b`, `-0`, ... reach `config`.
3. **Algorithm check**:
   - `--cc` is stored with `picoquic_config_set_option(&config, picoquic_option_CC_ALGO, ...)`.
   - The program stops if no algorithm was given, or if `picoquic_get_congestion_algorithm(name)` does not find it. Without this check, picoquic would silently use BBR.
4. **Own options**: sampling interval, label, and the congestion control CSV (`wip_open_csv`).
5. **Defaults**:
   - port 4433;
   - if `-c`/`-k` were not given, picoquic's test certificate and key, set with `picoquic_config_set_option(..., picoquic_option_CERT / picoquic_option_KEY, ...)`. The path comes from `WIP_PICOQUIC_DIR`, which CMake compiles in.
6. **QUIC context**: `picoquic_server_set_context(&qserver, &config, now, NULL, &file_param, picoquic_demo_server_callback_select_alpn)` (`sockloop.c`). It does four things:
   - creates the context with `picoquic_create_and_configure` (`config.c`): certificate and key, default algorithm from `-G`, idle timeout, MTU, ...;
   - installs the ALPN selection function;
   - turns on unique log file names;
   - sets up the `-F` performance log with `picoquic_perflog_setup`.

   `file_param` (a `picohttp_server_parameters_t` whose `web_folder` is the `-w` directory) becomes the default callback context.
7. **ALPN selection**: TLS calls `picoquic_demo_server_callback_select_alpn` (`picohttp/demoserver.c`) when it reads a client's ClientHello. It sets the connection's callback from the ALPN the client offers:
   - `h3`: `h3zero_callback`, picoquic's HTTP/3 server;
   - `hq-interop`: the HTTP/0.9 server;
   - `perf`: quicperf.

   This is where all the HTTP work happens, without any code in `wip_server.c`. For `GET /<N>`, `h3zero_server_parse_path` (picohttp) finds a number and the server sends N generated bytes. Otherwise it looks for the file in `web_folder`, and answers 404 if there is none.
8. **Logs**, each only if its option was given:
   - `picoquic_set_qlog` (`loglib/qlog_fns.c`);
   - `picoquic_set_binlog` (`picoquic/logwriter.c`);
   - `picoquic_set_textlog` (`picoquic/logger.c`).
9. **Loop**: installs `handle_signal`, fills `picoquic_packet_loop_param_t` (port, address family 0 = IPv4 and IPv6, socket buffer size, GSO on or off), and calls `picoquic_packet_loop_v2(qserver, &param, server_loop_cb, &server_ctx)`. It returns only when the loop callback asks to stop.
10. **Shutdown**:
    - `picoquic_free(qserver)` deletes the remaining connections, which writes their `-F` lines. Our fix in `performance_log.c` also saves the lines still queued.
    - The CSV is closed and `picoquic_config_clear` frees the configuration strings.
    - It prints `Server exit, ret = 0`, which the runner checks.

## `wip_client.c`

### Data

- `client_request_t`, one request:
  - `path` and `expected_bytes` (N for `/N`, -1 otherwise);
  - `stream_id`;
  - `stream_state`, the HTTP/3 parser state, which also holds the response status;
  - the timestamps `t_request`, `t_first_byte` and `t_last_byte`;
  - `body_bytes`, an `error` text, and the flags `is_started`, `is_done` and `flow_opened`.
- `client_cnx_ctx_t`, one connection:
  - the `picoquic_cnx_t*` and its slice of the request list;
  - counters of started and finished requests, and the parallel or sequential mode;
  - whether HTTP/3 was initialized;
  - `t_start`, `t_handshake` and `t_ready`;
  - the timeout and the reason the connection ended.

  This is the callback context, which picoquic passes back with every event.
- `client_run_t`, the whole program run: configuration, server address, SNI, label, CSV file, parallel flag, timeout and number of failed requests.

### Small helpers

- `handle_signal`: as in the server.
- `expected_size_of_path`: `"/12345"` gives 12345, anything else -1. Used to check that the right number of bytes arrived.
- `client_find_request`: finds the request on a stream. A fallback for events where picoquic does not pass the request pointer.

### `client_send_request`

Sends one GET:

1. `picoquic_get_next_local_stream_id(cnx, 0)` gives the next stream the client may open: 0, 4, 8, ... The 0 means bidirectional.
2. `h3zero_client_create_stream_request(buffer, ..., path, ..., 0, cnx->sni, &len)` (`picohttp/h3zero_client.c`) encodes the HTTP/3 HEADERS frame: method GET, the path, and `:authority` set to the SNI. The 0 means there is no POST body.
3. `picoquic_current_time()` gives `t_request` (wall clock, in µs).
4. `picoquic_add_to_stream_with_ctx(cnx, stream_id, buffer, len, 1, req)` queues the frame on the stream.
   - `1` sets FIN: the request side of the stream is complete.
   - `req` becomes the stream's application context, so picoquic passes this pointer (`v_stream_ctx`) with every later event on the stream.

   The packet loop sends the data in its next send step.

### `client_start_requests`

On the first call only, `h3zero_protocol_init(cnx)` (`picohttp/h3zero_common.c`) opens the client's HTTP/3 control stream, which carries the SETTINGS frame, and its QPACK encoder and decoder streams. HTTP/3 requires these unidirectional streams.

It then sends requests with `client_send_request`: all at once with `--parallel`, otherwise one at a time, only when no request is in progress.

### `client_finish_request`

1. Marks the request as done, records `t_last_byte`, and keeps the first error if there is one.
2. Calls `picoquic_unlink_app_stream_ctx(cnx, stream_id)`, so that picoquic no longer refers to the request.
3. If every request is done, calls `picoquic_close(cnx, 0)`: a normal close, CONNECTION_CLOSE with error code 0.
4. Otherwise, in sequential mode, starts the next request.

### `client_callback`

The connection's event handler:

- `picoquic_callback_stream_data` / `picoquic_callback_stream_fin`: response bytes arrived; `fin` means it's the end of the stream.
  - Streams without a request are ignored. These are the server's control and QPACK streams, which a minimal client does not need.
  - The first bytes set `t_first_byte`. They are the HEADERS frame, so the TTFB includes the response headers.
  - The bytes go to `h3zero_parse_data_stream(bytes, end, &req->stream_state, &available_data, &error)` (`h3zero_common.c`), an incremental parser that keeps its state across calls:
    - it reads the frame headers;
    - it decodes the HEADERS frame, which sets `stream_state.header.status` (e.g. 200);
    - for body data, it returns the data and its length (`available_data`), which is added to `body_bytes`;
    - for malformed HTTP/3 it returns NULL. The request then ends with "HTTP/3 parse error" and the connection is closed with the error code.
  - On the first body data of a response of 1 MiB or more, if the handshake is confirmed, `picoquic_open_flow_control(cnx, stream_id, length)` raises the stream's flow control limit to the whole response size, as picoquic's demo client does. This only matters above 64 MiB: below, the limits set in `client_run_connection` are already high enough.
  - On `fin`, `client_finish_request` records `t_last_byte`.
- `picoquic_callback_stream_reset` / `picoquic_callback_stop_sending`: the server aborted the stream, and the request ends with an error.
- `picoquic_callback_almost_ready`: the client finished its side of the handshake and has the 1-RTT keys, the earliest moment a request can be sent. Records `t_handshake` and starts the requests.
- `picoquic_callback_ready`: the server confirmed the handshake (HANDSHAKE_DONE).
  - Records `t_ready`, and `t_handshake` if it is still 0.
  - Calls `client_start_requests`, which does nothing if the requests are already out.
- `picoquic_callback_close` / `application_close` / `stateless_reset`: the server closed the connection, which becomes the end reason.

### `client_loop_cb`

- `picoquic_packet_loop_ready` turns on time checks.
- `picoquic_packet_loop_time_check` limits every wait to 100 ms, so that the timeout and Ctrl-C are seen.
- After every step, it returns `PICOQUIC_NO_ERROR_TERMINATE_PACKET_LOOP` when one of these holds:
  - `picoquic_get_cnx_state` is past `picoquic_state_disconnecting`. Our CONNECTION_CLOSE was sent, or the server closed the connection. The client does not wait for the closing period to end, which saves time and does not change any measured value;
  - the connection timeout expired;
  - a signal arrived.

### `request_is_ok`

A request is correct when all of these hold:
- it finished without an error;
- the status is 200;
- for `/N` paths, exactly N body bytes arrived.

### `client_log_requests`

For every request of the connection:
- computes the TTFB, the FCT from the request, and the FCT from the start of the connection (handshake included);
- writes the CSV row and prints a one-line summary;
- counts the failures.

### `client_run_connection`

Runs one connection, from start to finish:

1. `picoquic_create_and_configure(config, NULL, NULL, now, NULL)` creates a **new QUIC context for every connection**. This guarantees a cold start: no session ticket, cached RTT or congestion window carries over from an earlier connection. No default callback is given, because the callback is set on the connection.
2. `picoquic_set_null_verifier(quic)` turns off certificate checking, unless `-t` gave a root certificate. The testbed server uses a self-signed test certificate.
3. `picoquic_set_default_tp_value` raises the flow control limits the client gives the server to 64 MiB (`CLIENT_FLOW_CONTROL_MAX`), for the connection (`initial_max_data`) and for each stream (`initial_max_stream_data_bidi_local`). This is far above the largest flow and 2 BDP, so only congestion control limits the server. With picoquic's defaults (1 MiB and 2 MiB), 2 MB flows waited for flow control on large-BDP paths. `-Z` still sets the connection limit.
4. Logs, if asked for: `picoquic_set_qlog`, `picoquic_set_binlog`, `picoquic_set_textlog` and `picoquic_perflog_setup`.
5. The connection:
   - records `t_start`;
   - `picoquic_create_cnx(quic, null_cid, null_cid, server_addr, t_start, version, sni, "h3", 1)` creates a client connection. The `1` means client mode, the null IDs let picoquic pick random connection IDs, and `"h3"` is the ALPN offered;
   - `picoquic_set_callback(cnx, client_callback, &ctx)` attaches the event handler;
   - `picoquic_get_logging_cnxid` gives the ID used in the logs;
   - `picoquic_start_client_cnx(cnx)` prepares the first Initial packet, which carries the TLS ClientHello.
6. `picoquic_packet_loop_v2(quic, &param, client_loop_cb, &ctx)` opens a UDP socket on an ephemeral port and runs until the loop callback stops it. The Initial goes out in the first send step.
7. Afterwards:
   - unfinished requests get the end reason (e.g. "timeout");
   - transport errors are printed with `picoquic_get_local_error`, `picoquic_get_remote_error` and `picoquic_error_name`;
   - `client_log_requests` writes the results.
8. Clean-up:
   - `picoquic_free(quic)` deletes the connection, which writes its `-F` line;
   - `h3zero_delete_data_stream_state` frees what the HTTP/3 parser allocated.

### `split_list`

Splits `"10000,100000"` into separate strings. It copies the text with `picoquic_string_duplicate` (`picoquic_utils.h`) first.

### `main`

1. Setup and command line as in the server: register the algorithms, `picoquic_config_init`, long options, `getopt` with `picoquic_config_command_line`. The positional arguments are the server name and an optional port.
2. `--cc`/`-G` are optional on the client: its algorithm hardly matters, since only the server sends data. A name that does not exist is still rejected.
3. Builds the request list: `--sizes` becomes paths (`10000` gives `/10000`), `--paths` are used as given, and the list is repeated `--repeat` times.
4. `picoquic_get_server_address(name, port, &addr, &is_name)` (`picoquic/picosocks.c`) accepts an IP address or a host name. The SNI is, in order of preference:
   - `-n` if given;
   - the host name;
   - picoquic's test name `PICOQUIC_TEST_SNI`.
5. Takes `--per-cnx` requests at a time (all of them with 0) and calls `client_run_connection` for each group, with `wip_sleep_ms(--gap-ms)` between connections.
6. Prints the totals, frees everything and returns 0 only if every request was correct. The runner checks this exit code.

## One cold-start request, step by step

1. **Client.** `client_run_connection` creates a context and a connection. `picoquic_start_client_cnx` prepares the Initial, and the packet loop sends it.
2. **Server.**
   - The packet loop receives the Initial.
   - During the TLS handshake, `picoquic_demo_server_callback_select_alpn` picks `h3` and attaches `h3zero_callback`.
   - From then on, `server_loop_cb` samples the connection every `--sample-us`.
3. **Client.** `picoquic_callback_almost_ready` calls `client_start_requests`:
   - `h3zero_protocol_init` opens the HTTP/3 streams;
   - `client_send_request` sends `GET /1000000` and records `t_request`.
4. **Server.** `h3zero_callback` parses the GET, finds the number 1000000 and sends 1,000,000 generated bytes. How fast is decided by picoquic's sender, using the `-G` algorithm.
5. **Client.**
   - `picoquic_callback_stream_data` events pass through `h3zero_parse_data_stream`: `t_first_byte` is set and the body bytes are counted.
   - On `picoquic_callback_stream_fin`, `client_finish_request` records `t_last_byte` and calls `picoquic_close`.
6. **Client.**
   - The loop callback sees the closing state and stops the loop.
   - `client_log_requests` writes the row.
   - `picoquic_free` writes the `-F` line.
7. **Server.** The connection closes and is deleted. Its `-F` line is written then, or at shutdown.

## The parts of picoquic used

| Part of picoquic | Functions and fields | Used by |
|---|---|---|
| Core API (`picoquic.h`, mostly `quicctx.c`) | `picoquic_get_first_cnx`, `picoquic_get_next_cnx`, `picoquic_get_cnx_state`, `picoquic_get_default_path_quality`, `picoquic_get_cnx_start_time`, `picoquic_get_logging_cnxid`, `picoquic_create_cnx`, `picoquic_set_callback`, `picoquic_start_client_cnx`, `picoquic_get_next_local_stream_id`, `picoquic_add_to_stream_with_ctx`, `picoquic_unlink_app_stream_ctx`, `picoquic_open_flow_control`, `picoquic_close`, `picoquic_get_local_error`, `picoquic_get_remote_error`, `picoquic_error_name`, `picoquic_set_null_verifier`, `picoquic_set_default_tp_value`, `picoquic_free`, `picoquic_current_time`, `picoquic_get_congestion_algorithm` | both |
| Internal structures (`picoquic_internal.h`) | `cnx->path[0]`, `cnx->nb_paths`, `cnx->congestion_alg` (`congestion_algorithm_id`, `alg_observe`), `path->congestion_alg_state`, `path->bandwidth_estimate`, `path->peak_bandwidth_estimate`, `path->is_ssthresh_initialized`, `cnx->sni`, `cnx->cnx_state` | mostly the server |
| Algorithm registry (`register_all_cc_algorithms.c`) | `picoquic_register_all_congestion_control_algorithms`, `picoquic_congestion_control_algorithms[]`, `picoquic_nb_congestion_control_algorithms` | both |
| Configuration (`config.c`) | `picoquic_config_init`, `picoquic_config_option_letters`, `picoquic_config_command_line`, `picoquic_config_set_option`, `picoquic_config_usage_file`, `picoquic_config_clear`, `picoquic_create_and_configure` | both |
| Packet loop (`sockloop.c`) | `picoquic_packet_loop_v2`, `picoquic_server_set_context` | both / server |
| Sockets (`picosocks.c`) | `picoquic_get_server_address` | client |
| Demo server (`picohttp/demoserver.c`) | `picoquic_demo_server_callback_select_alpn`, which attaches `h3zero_callback` | server |
| HTTP/3 (`picohttp/h3zero*.c`) | `h3zero_protocol_init`, `h3zero_client_create_stream_request`, `h3zero_parse_data_stream`, `h3zero_delete_data_stream_state`; inside picoquic on the server, `h3zero_callback` and `h3zero_server_parse_path` | both |
| Logging | `picoquic_set_qlog` (`loglib/qlog_fns.c`), `picoquic_set_binlog` (`logwriter.c`), `picoquic_set_textlog` (`logger.c`), `picoquic_perflog_setup` (`performance_log.c`) | both |
| Utilities (`picoquic_utils.h`) | `picoquic_string_duplicate`, `PICOQUIC_TEST_SNI` | client |
