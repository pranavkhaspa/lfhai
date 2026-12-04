# Core - How Models Are Split, Aggregated, and Run Across Machines

This document explains, in detail, why a single model can be separated across machines and how it can be aggregated and executed on a pool of heterogeneous hardware. It covers the general ML-inference parallelism techniques, then grounds them in how **lfhai** actually does it (llama.cpp's RPC backend, per-tensor placement over a private LAN), with the concrete commands, planner logic, and fallback behavior used by this repository.

All diagrams live in `diagrams/` next to this file (SVG + PNG rendered from the `.mmd` Mermaid sources).

---

## 1. The Math: Why a Model Can Be Split

Every transformer layer is a matrix multiplication (plus elementwise ops). For one layer:

```
Y = X · W
```

where `X` is the input activation and `W` is the weight matrix. Matrix multiplication is **linear**, which means:

- Split `W` into two halves `W1` and `W2`.
- Compute the partial products `P1 = X·W1` and `P2 = X·W2` in parallel.
- `Y = P1 + P2` - the partial results are simply added back together.

Because the full product is the sum of the partial products, the work can be distributed and the answers aggregated. This linearity is the foundation of all the parallelism schemes below.

![How the math of splitting works](diagrams/math-of-splitting.png)

> The same idea generalizes: any layer's weights can be partitioned, the partitions computed separately, and the results combined. What differs between schemes is *what* gets partitioned, *how* it is partitioned, and *how much communication* that requires.

---

## 2. General Model Parallelism Techniques

These are the standard techniques for running models that do not fit on a single device. They are not mutually exclusive; production systems (e.g. Megatron-LM) combine several.

![The four main parallelism schemes](diagrams/parallelism-schemes.png)

### 2.1 Data Parallelism

- **Replicate** the full model on every machine.
- **Split the batch**: each machine processes a different shard of the input data.
- Each machine produces a gradient (or loss) for its shard; an **all-reduce** averages the gradients so all replicas stay in sync.

**Best for:** large batches, many identical GPUs.
**Limitation:** the *entire* model must fit on one machine. It scales throughput, not model size.

### 2.2 Tensor Parallelism

- **Split the weights of every layer** across all machines (e.g. each machine holds half of every layer's weights).
- Every layer runs in parallel across all machines, and after each layer the partial results are combined with an **all-reduce**.

**Best for:** very large models on a small number of high-end GPUs with a fast interconnect (NVLink, InfiniBand).
**Limitation:** every layer requires a collective communication step, so it is sensitive to interconnect latency/bandwidth. It is less natural across slow network links (LAN/WiFi).

### 2.3 Pipeline Parallelism

- **Split the layer stack into stages**: machine 1 runs layers 1..N/2, machine 2 runs layers N/2+1..N, etc.
- The hidden state (and KV cache) is passed from one stage to the next, like a pipeline.
- Each machine only needs enough memory for its own slice of layers.

**Best for:** when the model fits in memory across machines but not on one.
**Limitation:** latency is the sum of all stage latencies unless you overlap stages with micro-batching. Idle time is possible.

### 2.4 Expert Parallelism

- Applies only to **Mixture-of-Experts (MoE)** models, where each layer has many "experts" (small sub-networks) and only a few are active per token.
- Different experts are placed on different machines.
- An **all-to-all** communication step routes each token's activation to the machines holding the experts it needs.

**Best for:** MoE models where only a fraction of parameters are active per token.
**Limitation:** only active experts compute; routing and all-to-all add communication.

### 2.5 ZeRO / FSDP (Optimizer State Sharding)

- A different axis from the above: instead of (or in addition to) sharding the model, you **shard the optimizer state and gradients** across machines.
- Each machine holds a full (or sharded) copy of the *parameters*, but only a shard of the optimizer state.
- This reduces per-machine memory for **training**, so the same model can be trained on fewer, larger machines.

**Best for:** large-scale training. Inference only needs the weights, so ZeRO is mostly a training technique.

### 2.6 Collective Communication Primitives

Most of these schemes rely on a small set of collective operations. Understanding them is key to understanding the communication cost:

| Primitive | Meaning | Used by |
|---|---|---|
| **All-reduce** | Every machine sends its value; every machine receives the reduced (e.g. summed/averaged) result. | Data parallelism (gradients), tensor parallelism (layer outputs) |
| **Reduce-scatter** | Reduce then scatter the shards. | ZeRO/FSDP gradient handling |
| **Broadcast** | One machine's value sent to all. | Model init, weight sync |
| **All-to-all** | Every machine sends a different shard to every other machine. | Expert parallelism (token routing) |
| **All-gather** | Every machine sends its shard; every machine receives the full concatenation. | ZeRO/FSDP parameter gathering, tensor parallelism variants |
| **Point-to-point** | One machine sends to exactly one other machine. | Pipeline parallelism (stage-to-stage), lfhai's RPC model |

The practical rule: **data/tensor/pipeline parallelism each trade compute for communication**, and the interconnect must be fast enough that communication doesn't dominate.

---

## 3. How lfhai Actually Does It: llama.cpp RPC Pooling

lfhai takes a different, more consumer-friendly approach than Megatron-style tensor parallelism. Instead of slicing every layer's weights across all machines and doing an all-reduce every layer, it uses **llama.cpp's RPC backend** to perform **per-tensor placement**: each individual tensor (a layer's weights, a KV cache block) is assigned to exactly one machine, and the compute for that tensor is performed on the machine that holds it. The coordinator (running `llama-server`) streams weights to the right endpoint and sends activations over the LAN.

This is best described as **memory/compute pooling across heterogeneous consumer hardware**, not Megatron-style tensor parallelism.

### 3.1 The Architecture

The coordinator holds the GGUF file and runs `llama-server` pointed at a list of RPC endpoints. Each worker runs a `ggml-rpc-server` that exposes a chunk of its RAM/VRAM to the pool.

![lfhai RPC architecture](diagrams/lfhai-architecture.png)

Key points:

- The **coordinator** must hold the GGUF file (e.g. a 70B Q4_K_M quantized model ≈ 40 GiB).
- Each **worker** exposes free RAM/VRAM via `ggml-rpc-server`.
- The coordinator runs `llama-server` with `--rpc <host:port>,<host:port>` so that weights, layer compute, and the KV cache are distributed across the pool.
- The pool is restricted to a **trusted private LAN** (llama.cpp RPC is unencrypted and unauthenticated by default).

### 3.2 The Worker Side: Exposing RAM/VRAM

On each worker, `lfh worker start --rpc-cpu` and/or `--rpc-gpu` spawns a `ggml-rpc-server` process. The worker advertises a bounded amount of memory via the `--mem` flag.

Example worker command (from the repository's worker configuration):

```bash
ggml-rpc-server --host 192.168.1.11 --port 50053 --mem 1536 --cache
```

- `--mem 1536` means the worker advertises up to **1536 MiB** of tensor capacity to the pool.
- `--cache` means the worker keeps the KV cache in memory.
- The RPC server stores tensors and performs operations (such as matmuls) on behalf of the remote coordinator.

Relevant worker configuration (from `lfhai/worker.py`):

| Variable | Default | Meaning |
|---|---|---|
| `llamacpp_rpc_bin` | `ggml-rpc-server` | The RPC server binary (falls back to `rpc-server` if not found) |
| `rpc_bind_host` | `127.0.0.1` | Host the RPC server binds to (must be reachable over the LAN to pool) |
| `rpc_port` | `50052` | CPU RPC port |
| `rpc_cpu_memory_mb` | `0` | CPU memory to advertise (0 = auto) |
| `rpc_gpu_port` | `50052` | GPU RPC port |
| `rpc_gpu_memory_mb` | `0` | GPU memory to advertise (0 = auto) |
| `rpc_no_comm` | `True` | When true, forces plain TCP RPC (see `GGML_RPC_NO_COMM` below) |
| `fit_target_mib` | `0` | Per-worker fit target |

### 3.3 The Coordinator Side: Loading and Serving

The coordinator runs llama.cpp's server against the pool:

```bash
llama-server -m model.gguf --host 127.0.0.1 --port <port> \
  --rpc 192.168.1.11:50053,192.168.1.12:50052 \
  --fit-target <Mib>
```

What llama.cpp then does:

1. **Tensor placement** - assigns each tensor to one of the RPC endpoints.
2. **Weight streaming** - streams the weight bytes for a tensor to the endpoint that holds it.
3. **Remote compute** - when a layer needs to run, the activation is sent to the machine that holds that tensor's weights, the matmul is computed there, and the result is sent back.
4. **KV cache distribution** - the KV cache is also distributed across RPC endpoints.

`--fit-target` controls the **total allowed memory across the pool**. It tells llama.cpp how much total memory the distributed model is allowed to use.

### 3.4 The Inference Data Flow

During inference, a token's activation travels from stage to stage. Each stage's weights live on the machine that was assigned them.

![Inference data flow through the RPC pool](diagrams/inference-dataflow.png)

- The hidden state (and KV cache) is passed between the machines that hold successive layers.
- Each machine does its local matmul for the layers it holds, then forwards the result.

### 3.5 The Planner: Capacity Checks and Placement

`lfhai/planner.py` decides whether and how a model can be placed on the cluster. Its logic:

1. **Estimate the model's resident bytes** from the GGUF metadata (`read_gguf_info` → `estimated_runtime_bytes`), falling back to the advertised size, then to name-based estimation (regex over the model name).
2. **Sum the advertised RPC capacity** of all workers (`rpc_capacity_bytes`).
3. **Require pool capacity ≥ model_size × 1.18** (the `1.18` is the `SINGLE_NODE_HEADROOM` constant - a safety margin).
4. **Select the coordinator** (GPU-first, then most RPC capacity).
5. **Build an `ExecutionPlan`** with `members` as `(endpoint, memory_bytes)` pairs.

![Planner decision flow](diagrams/planner.png)

If the pool capacity is insufficient, the planner raises `PlanningError` ("cannot be placed on the current cluster").

### 3.6 Fallback / Degradation Behavior

`_get_or_start_llama_server` is resilient:

- It **retries with fewer peers** using `_llama_fallback_endpoints`.
- If the full endpoint list fails, it **disables `--fit-target`** and retries.

This lets the system degrade gracefully (use a smaller subset of the pool) rather than failing outright.

### 3.7 Communication Mode: `GGML_RPC_NO_COMM=1`

`GGML_RPC_NO_COMM=1` forces **plain TCP RPC** rather than shared-memory/NCCL-style communication. This is the right mode for a multi-machine LAN where the machines do not share memory and may not have high-speed interconnects. (The worker's `rpc_no_comm` default is `True`.)

---

## 4. lfhai vs. Megatron-Style Tensor Parallelism

| Dimension | Megatron-style Tensor Parallelism | lfhai (llama.cpp RPC) |
|---|---|---|
| **What is split** | Each layer's weights are sliced across all machines | Each whole tensor is placed on one machine |
| **Communication per layer** | All-reduce every layer | Point-to-point LAN (activation to the machine holding the weights) |
| **Best hardware** | High-end multi-GPU nodes with fast interconnects (NVLink/IB) | Heterogeneous consumer hardware (laptops, old desktops, mixed CPU/GPU) |
| **Interconnect requirement** | Very fast | Plain LAN is OK (TCP RPC) |
| **Complexity** | High (collectives, sharding) | Lower (per-tensor placement, no collectives) |
| **Memory model** | All machines hold a shard of every layer | Each machine holds specific tensors; the rest are remote |

lfhai is optimized for the "many cheap, mismatched machines" scenario. Megatron-style TP is optimized for the "few expensive machines with fast interconnect" scenario.

---

## 5. The Key Trade-off

The fundamental trade-off is **memory pooling vs. latency**:

- **Memory pooling** (lfhai's approach) lets you run models much larger than any single machine can hold, by spreading weights and KV cache across the pool.
- **Cost:** each layer's activation must travel to the machine holding that layer's weights and back. That adds network latency on top of compute.

So:

- If the pool is on a fast LAN and the model would otherwise not fit, lfhai's approach pays off.
- If the interconnect is slow (e.g. Wi-Fi) and the model is small, a single node may actually be faster despite less memory.

This is why the planner includes the `1.18` headroom and why the system can degrade to fewer endpoints: it is balancing "can it fit?" against "is it fast enough to be worth it?".

---

## 6. Reference: The Quick-Start Commands

For context, the end-to-end flow (from the README):

```bash
# On the coordinator:
git clone https://github.com/pranavkhaspa/lfhai.git
cd lfhai
pip install -e .
lfh controller
lfh token create

# On each worker (run the printed command):
lfh node join <token>
lfh worker start

# Back on the coordinator:
lfh chat llama3 "What is the capital of France?"
lfh status
```

For cross-device 70B-class models, the coordinator must have llama.cpp built with RPC support (`-DGGML_RPC=ON`), providing `llama-server` and `rpc-server`/`ggml-rpc-server`, plus a quantized GGUF copy of the model. The combined advertised RPC capacity must be ≥ the GGUF runtime estimate.

---

## Appendix: Diagram Sources

Mermaid sources (renderable by any Mermaid tool):

- `diagrams/math-of-splitting.mmd` → `diagrams/math-of-splitting.svg` / `.png`
- `diagrams/parallelism-schemes.mmd` → `diagrams/parallelism-schemes.svg` / `.png`
- `diagrams/lfhai-architecture.mmd` → `diagrams/lfhai-architecture.svg` / `.png`
- `diagrams/inference-dataflow.mmd` → `diagrams/inference-dataflow.svg` / `.png`
- `diagrams/planner.mmd` → `diagrams/planner.svg` / `.png`
