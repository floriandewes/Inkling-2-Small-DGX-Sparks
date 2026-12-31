# Inkling-2-Small rank park and the prefill fixes

This file is the park, startup, and prefill-crash behavior on `main` of this checkout. Park behavior follows `patches/0110-rank-park.patch`, `patches/0123-rank-park-metrics.patch`, `scripts/park-peers.sh`, `scripts/config.sh`, and `start.sh`. Prefill behavior follows the patches and commits named below. After merging upstream patches `0090`–`0094` and `0107`–`0109`, the fork's own series was renumbered `0110`–`0123` so `patches/*.patch` still apply in Dockerfile glob order. Nothing here was measured by restarting a container for this document.

Ranks in the park map are spark-sgta (rank 0) and spark-s0 (rank 1). `TF_PARK_RANK_NODES` defaults to `0=spark-sgta,1=spark-s0`. `TF_PARK_NODES` defaults to `spark-sgta,spark-s0`. `scripts/config.sh` defaults `PORT` to `8889`. `start.sh` says a TP=2 start uses spark1 and spark2 and does not touch spark3 or spark4. `TP` is 2 or 4.

## Park commits on main

| Commit | Subject |
| --- | --- |
| `372e138` | Rank park: shed weights on both ranks and keep the NCCL group. |
| `bea78e6` | models boot parked and load on request. |
| `fa62174` | do not time the drafter or fill KV until parked weights load. |
| `da4ad20` | size no snapshot from a parked Inkling sequence. |
| `c3483ec` | init the decode graph cache on a parked boot. |
| `6801172` | park a resident idle recipe before this one loads weights. |
| `36dd068` | let the smoke test wait out the first parked weight load. |

`fa62174`, `da4ad20`, and `c3483ec` only edit `patches/0110-rank-park.patch` (formerly `0090-rank-park.patch`).

## Where the park code lives

- `patches/0110-rank-park.patch` adds the server park API and engine `shed` / `boot` / `restore`. The empty-holder fallback inside that patch's `holderName` is the string `glm`. `scripts/config.sh` still exports `TF_PARK_HOLDER` default `inkling`, so a start that sources config does not hit that fallback.
- `patches/0123-rank-park-metrics.patch` appends unauthenticated `tensorfold:parked` and `tensorfold:resident_mask` gauges to `GET /metrics` and `GET /v1/metrics`, and adds `"parked"` plus a masked `resident_mask` to `/admin/resident` and `/admin/park`.
- `scripts/config.sh` exports `TF_PARK_*`, the reserve, and `WEIGHTS_GIB`.
- `scripts/park-peers.sh` is the start-time handshake. The same file is in the GLM and DeepSeek checkouts.
- `start.sh` calls `park_peers` after the port check and worker weight prep, and before the MemAvailable check.

## Boot parked

`TF_PARK_BOOT` defaults to `0`. Weights load at boot. `POST /admin/park` sheds the named ranks and leaves the process up. `TF_PARK_AUTO` defaults to `1`. `TF_PARK_HOLDER` defaults to `inkling`. `TF_PARK_TOKEN` and `TF_PARK_PEERS` default to empty in `scripts/config.sh`.

`TF_PARK_WEIGHT_GIB` defaults to `WEIGHTS_GIB`, or `97` if that variable is unset at the export line. `WEIGHTS_GIB` is set earlier in the same file:

- NVFP4, TP=2: `163`. The comment says that does not fit a 121 GiB Spark; serve NVFP4 with `TP=4`.
- NVFP4, TP=4: `84`.
- Otherwise TP=2: `97` when `TF_INKLING2_DENSE_FP8` and `TF_INKLING2_HEAD_FP8` are both `1` (the defaults), else `101`.
- Otherwise (TP=4, not NVFP4): `58`.

`TENSORFOLD_MEMORY_RESERVE_GIB` defaults to `6` when `TP` is 2 and `9` otherwise. The comment says 9 GiB at TP=4 and 6 GiB at TP=2, where about 97 GiB of weights leave less room.

`boot` runs only when `TF_PARK_BOOT` is exactly `1`. The rank logs that it booted parked and that weights stay on disk until a completion. `shed` frees weights and leaves the process up. `restore` loads the checkpoint when a completion needs the ranks.

`start.sh` sets `SMOKE_TIMEOUT` to `2700` seconds unless it is already set. The comment says the process is already listening on a parked boot, and the smoke completion is what loads the weights, about twenty minutes the first time. The smoke `curl` uses that timeout.

The memory gate in `start.sh` is integer GiB of `MemAvailable` on rank 0 (`awk` of `/proc/meminfo`) against `MEM_NEED_GIB` or `mem_need_gib`. It is not the GLM/DeepSeek "MemAvailable plus per-CPU parked pages" count. A short rank dies with `MEM_CHECK=0 starts anyway` in the message. `MEM_CHECK=0` warns instead of dying. Worker ranks are checked by `tp4_check_worker_memory`.

## Admin API

From `patches/0110-rank-park.patch` and `patches/0123-rank-park-metrics.patch`, same routes as the other two recipes:

| Method | Path | Behavior |
| --- | --- | --- |
| GET | `/admin/resident` | `resident_mask`, `parked`, `generating`, `lock` |
| POST | `/admin/park` | Shed named nodes. |
| POST | `/admin/unpark` | Reload named nodes. |
| POST | `/admin/lock` | Acquire the holder lock. |
| POST | `/admin/unlock` | Release it. |
| GET | `/metrics` and `/v1/metrics` | Unauthenticated Prometheus text, including park gauges even while parked. |

Empty `TF_PARK_TOKEN`: `404` `unknown path`. Bad or missing bearer token: `401` `park token required`.

`GET /admin/resident` body: `{"resident_mask":N,"parked":true|false,"generating":N,"lock":true|false}`. `resident_mask` is masked to the configured ranks (`raw & need`), so a parked recipe reports `0` rather than leftover high bits.

`POST /admin/park` parses the first JSON string array as node names and maps them with `TF_PARK_RANK_NODES`. No nodes array: `400`. Unknown node: `400`. Bad map: `500`.

If `generating` is not 0, or `prepare` already holds an admit, or another holder has the lock, the handler sends `503`, `Retry-After: 5`, and `{"error":{"message":"the sparks are busy; retry","type":"server_error"}}`. It does not shed. The same holder may nest. A lock older than four hours is stale.

Success body: `{"ok":true,"mask":N,"resident_mask":N,"parked":true|false,"mem_available":N}` (`mem_available` is bytes from `MemAvailable`). A failed `runPark` is `500`; the process stays up.

`GET /metrics` and `GET /v1/metrics` stay `200` while parked and end with:

```
# HELP tensorfold:parked 1 when model weights are parked (shed from GPU), 0 when resident.
# TYPE tensorfold:parked gauge
tensorfold:parked 0
# HELP tensorfold:resident_mask Bitmask of resident TP ranks (0 when parked).
# TYPE tensorfold:resident_mask gauge
tensorfold:resident_mask 1
```

## How start parks a resident idle peer

`park_peers` uses `127.0.0.1` and this list. It skips a peer whose name equals `TF_PARK_HOLDER` or whose port equals `PORT`. Inkling therefore skips 8889 when `PORT` is 8889.

| Name | Port |
| --- | --- |
| glm | 8888 |
| inkling | 8889 |
| deepseek | 8890 |
| qwen | 8891 |

`DRY_RUN=1` or `DRY=1` only logs. `/health` other than HTTP 200 within 3 seconds means the peer is skipped. If health is 200 and `TF_PARK_TOKEN` is empty, start fails. The token is never printed.

Then `GET /admin/resident` (bearer token, 15 second cap):

- `404`: up, but no park API. Start fails.
- `401`: token rejected. Start fails.
- Other non-200: sleep 5 seconds, retry until `TF_PARK_WAIT_S` (default `3600`).
- `resident_mask` 0 and `generating` 0: already parked.
- `generating` not 0: log that it is serving a request, sleep 5 seconds, read resident again. No park POST while a request is generating.
- Else `POST /admin/park` with `{"nodes":["spark-sgta","spark-s0"],"holder":"<TF_PARK_HOLDER>"}` (600 second cap). One call names both ranks.

HTTP `503` on that POST: sleep the `Retry-After` value, or 5 seconds if the header is missing, and retry. HTTP `200` must come back with `resident_mask` `0`. Anything else fails the start. Other status codes sleep 5 seconds. After `TF_PARK_WAIT_S`, start fails.

`mem_need_gib` runs after the handshake, not before.

## How a completion waits, and the 503 it returns

`rank_park.prepare` runs before admission on a text POST. Any error is HTTP `503`, `Retry-After: 5`, and `{"error":{"message":"model ranks are parked or the sparks are busy; retry","type":"server_error"}}`. The admin `503` text is `the sparks are busy; retry`, also with `Retry-After: 5`.

If the token is empty or `TF_PARK_NODES` is empty, the enabled path is off. If `TF_PARK_AUTO` is not `"0"` and `TF_PARK_BOOT` is `"1"`, missing ranks are loaded only when `generating` is 0. If `generating` is not 0, the result is `error.Busy` and the chat `503`. Peers are not called on this branch.

If park is enabled, `generating != 0` is that same chat `503`. Otherwise the process takes the lock. Missing ranks with auto-load (`TF_PARK_AUTO` not `"0"`) POST `/admin/park` to each comma-separated URL in `TF_PARK_PEERS`, then reload the missing ranks. Auto-load off and ranks missing is `error.Parked` and the chat `503`. A peer that is down is logged and skipped. Peer `409` and `503` retry up to 100 times with a fixed 3 second sleep. That client does not parse `Retry-After`. The shell handshake does. The peer POST timeout in the patch is 1800 seconds.

## llmodem on gold

llmodem is not in this repo. On gold, `/home/fd/llmodem` commit `91eb844d52062667ed163832d2924a877721fc4e` (`Keep a busy Inkling or Qwen request on the model that was asked for.`) makes `_spark_park_endpoint` true for a base URL that contains `:8888`, `:8889`, `:8890`, or `:8891`. `_PARK_WAIT_S` is `600.0`.

`_forward` turns HTTP `503` from those endpoints into `_UpstreamBusy` and reads `Retry-After` (default 5). The proxy retries that same model. Sleep is `min(15, max(1, Retry-After))`, cut so the total wait stays within 600 seconds. It logs `park wait: <endpoint> still busy for <model>`. At 600 seconds, or after content has already been sent on the stream, it stops waiting and does not switch model (`_park_still_busy`). A `503` from any other upstream is still a failover.

`_gated_spark` uses the same port test. A second Spark chat waits on one lock until the Spark call already in flight returns. It is not sent upstream and it is not moved to another model. No time left under `_PARK_WAIT_S` takes the still-busy path.

## Prefill commits on main

These are the prefill changes after the rank-park work. `most` in `prefillChunk` is still capped with `most = @min(most, 16)` in the engine the 16-row patches edit. A short prompt was already a call of at most 16 rows.

| Commit | Subject | Patch |
| --- | --- | --- |
| `e8a08e5` | keep one K order in prompt GEMMs so a long prefill cannot lose the CUDA context. | `0111-cublaslt-one-k-order.patch` |
| `8f2a42d` | name the one-K log counter so it does not shadow the heuristic count. | follows `0111` |
| `91c00be` | keep a wide prompt off cuBLASLt so the CUDA context survives it. | `0112-wide-prompt-off-cublas.patch` |
| `76adde5` | tile a wide prompt GEMM into 16-row strips so cuBLASLt cannot drop the context. | `0113-tile-prompt-gemm.patch` |
| `4001ffb` | keep a wide prompt's router and drafter off cuBLASLt so the prefill cannot drop the context. | `0114-wide-prompt-off-cublas-router.patch` |
| `498ddad` | run a tall prompt's projections as 16-row decode strips so cuBLASLt is not launched twice. | `0115-tall-prompt-q8-strips.patch` |
| `4a35446` | finish each 16-row prompt GEMM before the next strip reuses its workspace. | `0116-sync-prompt-gemm-strips.patch` |
| `726ce38` | prefill a long prompt in 16-row calls so the K/V GEMM cannot drop the context. | `0117-prefill-16-rows.patch` |
| `8dd16c5` | keep a long drafter absorb off cuBLASLt and name the prefill call that faults. | `0118-name-prefill-fault.patch` |
| `ddcaf06` | prefill tokens past 2048 one row at a time. | `0119-long-prefill-one-row.patch` |
| `0a05d1b` | Size the prompt tap buffer for a 4096-row pass on a parked boot. | `0120-tap-copy.patch` |
| `0dd3cea` | Prefill long prompts in 16-row steps again. | `0121-prefill-sixteen-rows.patch` |

`0119` (formerly `0099`) replaced the step inside `prefillChunk` with `n = if (at >= 2048) 1 else @min(end - at, most)`. The comment in that patch says a 16-row call completed tokens 0..2988 and then the synchronize at token 2989 was an illegal address. One row was the call a short prompt already finished on. The same patch logs the page-table row when that synchronize fails.

`0120` (formerly `0101`) is the tap-buffer change, not a memcpy replacement of the tap kernel. `prepareTaps` used to allocate `e.pass_rows * tapRowBytes`. On a parked boot the drafter opens before `materialize` sets `pass_rows`, and the default is `prompt_rows` (2048). The patch comment says a 4096-row pass then stores past that buffer (illegal address, and the other rank stays at 100%). While `e.shell` is still true it allocates `wide_rows` instead, which that comment calls the 4096-row pass. After the shell is gone it uses `e.pass_rows`. The prompt tap descriptor passed into the forward sets `cap` to `taps_p.len`. `tap` in `forward.zig` returns `error.Inkling2Rows` and logs `tap OOB` when `cap` is set and `(row0 + n) * row_bytes` is past `cap`. `row_bytes` is `tap_layers.len * hidden * 2`. Decode taps leave `cap` at 0, so that check does not run for them.

`0121` (formerly `0102`) puts the step back to `n = @min(end - at, most)`. It does not raise the `most = @min(most, 16)` cap. The patch comment says one row past 2048 left a long prompt in prefill for many minutes with no token, and every other request was told the ranks were busy. That busy answer is the chat `503` from `rank_park.prepare` while `generating` is not 0.
