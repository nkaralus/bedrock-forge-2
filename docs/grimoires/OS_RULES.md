# Cross-OS runtime rules (Windows 11 <-> Ubuntu Linux)

`src/bedrock_forge_mcp/os_profile.py` detects the OS (`os.name == "nt"` -> Windows, otherwise Linux) and resolves every external path at run time.
No drive letters live in the code. Every input is injectable, so both platforms are unit-tested on one machine.

## Path resolution
| Setting | Order |
|---|---|
| `models_dir` | `BEDROCK_FORGE_MODELS_DIR`, then `~/bedrock-settlement-runtime/tools/models`, then (Linux) `/mnt/c/Users/*/bedrock-settlement-runtime/tools/models` (or `BEDROCK_FORGE_WIN_HOME`) so dual boot shares the `.gguf` files without duplicating disk space |
| `mule_dir` | `BEDROCK_FORGE_MULE_REPO`, `~/mule-protocol`, then the `/mnt/c` scan on Linux |
| `telemetry_bus_dir` | `BEDROCK_FORGE_SUBNETBUS_DIR`, `~/engine-telemetry-bus`, then the `/mnt/c` scan on Linux |
| `llama_server_bin` | `BEDROCK_FORGE_LLAMA_SERVER`; Windows `~/bedrock-settlement-runtime/tools/llama_vk/llama-server.exe`; Linux `tools/llama_bin/llama-server`, `~/llama.cpp/build/bin/llama-server`, then `PATH` |

A `.gguf` found under `/mnt/c` is flagged `shared_via_mnt` (shown in the workbench). Windows `.exe` binaries are never used on Linux.

## Windows 11
- PowerShell only: `tools/start_router_3b.ps1`, `tools/stop_llama.ps1`.
- Vulkan `llama_vk\llama-server.exe` with `-ngl 99`.
- Minecraft Bedrock playtest target enabled.
- Stop every `llama-server` before launching `Minecraft.Windows.exe` (`os_profile.enforce_llama_stop_before`, or `tools/stop_llama.ps1`).
- Heavy queue (`compile_30b_mule`) is consumed by the mule-protocol `-Mode overnight-26b`.

## Ubuntu Linux
- Bash/POSIX: `tools/start_router_3b.sh`.
- Vulkan/GPU `llama-server -ngl 99`.
- `clip_loader.py` MoE INT8 caching: the 11.84 tok/s fast path for 26B/30B Mule compiles; it consumes the `compile_30b_mule` queue.
- `cora-sentinel` (subnetbus) telemetry compatible; the Minecraft playtest target is off.

## `compile_30b_mule` (sixth router branch)
Complex multi-part rigs and world/scene compilations ("compile the whole village", "a rig with 20 parts", "30b", "overnight", ...) route to a
`compile_30b_mule` frame instead of running on the 3B. Slots: `scope` (`rig|scene|world`), `parts`, `executor` (`overnight-26b|clip_loader`, set by the OS, not the model).
The frame passes the subnetbus gates (target `%OutMuleQueue`), then one line is appended to `forge_30b_queue.jsonl` in the state directory.
The queue is only written here. A 26B/30B run drains it sequentially, never alongside the playtest or the 3B router.

## Workbench
The top bar shows the OS badge, the shared model path (and `[shared via /mnt]`), and the workers `:8082` router, `:8081` vision, `:8080` coder.

### One-click workers and VRAM (Milestone 1)
`os_profile.py` starts and stops the three workers itself, sequentially, on every OS (paths come from the profile: `models_dir`, `llama_server_bin`; no drive letters):

| Worker | Port | Model files in `models_dir` (glob fallback; env override) |
|---|---|---|
| `router_3b` | `:8082` | `qwen2.5-3b-instruct-q4_k_m.gguf` (`BEDROCK_FORGE_GGUF_ROUTER`); resident, never evicted by coder/vision calls |
| `vision_gemma` | `:8081` | promoted `gemma4-inspector-v1-Q8_0.gguf` + required `--mmproj mmproj-gemma4-inspector-v1-f16.gguf` from `mule-protocol/data/active_models.json` (`FORGE2_ACTIVE_MODELS`); glob fallback `gemma-4-E4B-it-Q4_0.gguf` + `mmproj-gemma-4-E4B-it-BF16.gguf` (`BEDROCK_FORGE_GGUF_VISION`, `BEDROCK_FORGE_GGUF_MMPROJ`) |
| `coder_14b` | `:8080` | promoted `qwen-forge-v1-Q4_K_M.gguf` from `active_models.json`; `reasoning` on the same port serves DeepSeek; glob fallback `qwen2.5-coder-14b.gguf` (`BEDROCK_FORGE_GGUF_CODER`) |

- `start_worker(name)`: checks the GGUF files and the binary first (a missing file returns `MISSING_GGUF` / `MISSING_BINARY` with the paths and a hint, and stops nothing); then stops EVERY
  other llama-server so two models never share the 12 GiB GPU; spawns detached and polls `/health` (`STARTED`, `ALREADY_RUNNING`, `TIMEOUT` - the half-loaded process is killed, `EXITED`).
  A running `Minecraft.Windows.exe` is reported as a warning.
- `stop_worker(name)`: stops only the llama-server listening on that port.
- `free_all_vram()`: stops every llama-server and, when InvokeAI answers on `:9090`, calls `POST /api/v2/models/empty_model_cache` (InvokeAI keeps running). Returns `FREE` or `PARTIAL`.
- `POST /api/workers/control` `{"action": "start" | "stop" | "free_all", "worker": "router_3b" | "vision_gemma" | "coder_14b"}`: one swap at a time (409 while another runs), 400 for an
  unknown action / worker, 200 with `ok` + `status` otherwise. `GET /api/os` lists each worker with `status` (`UP` / `DOWN` / `MISSING_GGUF`), `pid`, the resolved model paths and what is missing.
- The workbench top bar shows `:8082 router UP (PID n)` / `DOWN` / `MISSING GGUF` per worker with a Start / Stop button and a spinner while a model loads, and the amber
  **Free All VRAM (Playtest)** button, which toasts when the GPU is clear for Minecraft Bedrock.
