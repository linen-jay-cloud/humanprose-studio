# Community Real-World Benchmarks

> **Help grow this open dataset!** Every real-world test point across new hardware tiers, operating systems, and academic disciplines helps calibrate our local dual-architecture gate and hardware quantization defaults.
>
> **How to contribute in 10 seconds (zero private text shared)**:
> 1. Run a draft in **HumanProse Studio**.
> 2. Click **📊 Share Metrics (反馈实测数据)** in the right pane footer — it generates a 100% prose-free metrics card.
> 3. Submit it via our [Benchmark Report Issue Form](https://github.com/linen-jay-cloud/humanprose-studio/issues/new?template=benchmark_report.yml) (with optional credit or anonymously).

---

## Verified Benchmark Log

| Date | Hardware & Tier | Document Category & Length | Mode | Local Vanguard (Before → After) | Local Tropa Human (Before → After) | Entity Lock | Runtime | Notes |
| :--- | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| 2026-12 | Apple Silicon 16 GB · `Balanced (Q4_K_M)` | Technical Microgrid Essay (375w, 10 short paras) | `standard 3x` | `100.0% → 0.7%` | `0.0% → 99.4%` | `0 err` | `~5m` | Continuous short-paragraph packing broke 10-para list cadence; body-only Tropa Human `98.0%`. |
| 2026-12 | Apple Silicon 16 GB · `Balanced (Q4_K_M)` | General Short Essay (288w, 6 short paras) | `standard 3x` | `100.0% → 0.0%` | `0.0% → 85.7%` | `0 err / 0 warn` | `~3.4m` | Auto-converged in Round 2 with Early-Stop; title cleanly preserved. |
| 2026-12 | Apple Silicon 16 GB · `Balanced (Q4_K_M)` | Multi-Section STEM Report (~680w, 5 sections) | `standard 3x` | `100.0% → 18.4%` | `0.0% → 96.8%` | `0 err` | `~3m` | Exact 1-to-1 section preservation; all SI units and numeric values intact. |
| 2026-12 | Apple Silicon 16 GB · `Balanced (Q4_K_M)` | Sensor Characterisation Lab Report (~770w, 5 sections, 40+ measurements) | `standard 3x` | `100.0% → Low` | `0.0% → High` | `0 err` | `~3–4m` | Dense real-world voltage/current/resistance measurements preserved without fabrication. |

---

## Known Edge Cases & Community Testing Priorities

We especially welcome community benchmarks on:
1. **8–12 GB Laptops (`Lite` tier: `Q2_K` / `Q3_K_M`)** — real runtime & memory headroom on M1/M2 8 GB MacBook Air and 8–12 GB Windows laptops.
2. **Windows + NVIDIA RTX GPUs (`8 GB / 12 GB / 16–24 GB VRAM`)** — CUDA detector speed vs CPU mode.
3. **24–64 GB `Pro` tier (`Q6_K` / `Q8_0`)** — prose naturalness delta over `Q4_K_M`.
4. **Long-form Humanities / Literature Reviews (1,500–4,000+ words)** — sliding-window seam stability.

### Known Limitation: Classifier Topic Prior on Ultra-Short Generic "AI in Education" Outlines
Controlled ablation tests showed that on ultra-short (~250–300w) zero-data outlines divided into 5 tiny 40-word textbook sections (`Abstract / 1. Intro / 2. Benefits / 3. Challenges / 4. Conclusion`) specifically about *"AI in Higher Education"*, `Tropa-Mini` exhibits a strong training-set topic prior even when `Vanguard` drops to `0.5%` and `Binoculars` reaches human perplexity (`1.12`). Merging micro-sections into continuous prose or adding concrete domain details resolves this cleanly.
