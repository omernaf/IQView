# Detailed Design: Blind OFDM Detector & Synchronizer Plugin (v2)

## 0. Decisions so far (from your answers)

| Topic | Decision |
|---|---|
| Scope | **Every Rect** in the active scope gets processed. Each one is resized in place (same pattern as *Snap to Burst*). |
| Phase | The plugin tries for absolute phase alignment. It searches for **Zadoff‑Chu (ZC) symbols**, and if it finds any it uses them for equalization and phase alignment. Otherwise it falls back to blind correction. |
| Modulation | Auto-detected (BPSK … 256‑QAM), with a manual override. |
| Bits | Taken from all active carriers, symbol by symbol (each symbol's carriers from low to high frequency). ZC/reference symbols are left out. |
| Variable CP | Must work (LTE-style longer first CP). Timing is refined per symbol, not forced onto a fixed grid. |
| Test data | Nothing permanent. A temporary scratch generator is used and then deleted. |
| Debug | Lag correlation, CP-sync with shaded symbols, carrier power, ZC coherence, plus the constellation. |

## 1. Files & integration

- **New:** `iqview/plugins/builtin/ofdm_detector.py`
- **Edit:** `iqview/plugins/builtin/__init__.py`, which imports the new module and adds it to `BUILTIN_MODULES` (after `fsk_demodulator`).
- Module constants:
  - `PLUGIN_NAME = "OFDM Detector"`, `PLUGIN_CATEGORY = "Demodulation"`
  - `PLUGIN_NEEDS_WIDEBAND_IQ = False`. IQ is pulled per box with `info.extract_iq()`.
  - `PLUGIN_DOC` gives the full Markdown description of the algorithm, mapping conventions and outputs.
- Only NumPy and SciPy. No Qt in the DSP code. Cancellation is checked with `info.is_cancelled()` / `info.progress()` between stages and inside the per-symbol loops. There is no bare `except:`.

## 2. Pipeline overview

```mermaid
flowchart TD
    S0["Stage 0 · Extract box + margin, DDC, FFT-resample"] --> S1
    S1["Stage 1 · Tu from lag autocorrelation (fractional)"] --> S2
    S2["Stage 2 · Resample so Tu = Nfft_p samples, fractional CFO from CP phase"] --> S3
    S3["Stage 3 · Ts / CP length, symbol grid, per-symbol timing (variable CP)"] --> S4
    S4["Stage 4 · Burst time bounds & symbol count"] --> S5
    S5["Stage 5 · FFT grid, active carriers, OBW, Nfft, freq bounds"] --> S6
    S6["Stage 6 · Zadoff-Chu symbol search + root/length estimation"] --> S7
    S7{"ZC found?"} -->|yes| S8a["Stage 7a · ZC channel estimate, absolute phase, interpolate in time"]
    S7 -->|no| S8b["Stage 7b · Blind M-th power channel phase (one global ambiguity)"]
    S8a --> S9
    S8b --> S9
    S9["Stage 8 · Per-symbol CPE + timing-slope tracking (decision directed)"] --> S10
    S10["Stage 9 · Modulation classification, EVM, Gray demap → bits"] --> S11
    S11["Stage 10 · Update Rect, iq, metadata, label, hover (+ debug plots)"]
```

Each stage can **fail gracefully**. If Stage 1/3 fail, the box is left unchanged and gets a note in the log. If the plugin syncs but can't demodulate, the box still gets its bounds and timing parameters, just without bits.

---

## 3. Stage details

### Stage 0 — Extraction & pre-conditioning
1. Box `(t0, t1, f0, f1)`. A search margin `m = search_margin_pct` (default 10 %) widens it in time and frequency, so a box drawn slightly too small still covers the whole burst. The window is clipped to `[0, file_duration]`.
2. `x = info.extract_iq(t0 − m_t, t1 + m_t)` returns raw wideband samples with `norm_db` already applied by the reader.
3. **FFT-domain DDC.** One FFT of the segment, then:
   - shift by `f_box_center − fc` (done as an integer bin shift plus a time-domain fine mix),
   - keep `±(bw_box·(1+2m))/2` with a soft raised-cosine edge,
   - IFFT at a shorter length. The output rate `fw ≈ 1.25 × search bandwidth` can be any value, not only a ratio of `fs`.
   - This is zero-phase (no causal filtering), which meets the DSP invariant.
4. Output is `y[n]` at rate `fw`, with its absolute start time `t_y0`.

### Stage 1 — Useful symbol time `Tu` (CP lag correlation)
1. **Autocorrelation for all lags via FFT:** `r(L) = IFFT(|FFT(y, 2N)|²)`, then normalized:
   `ρ(L) = |r(L)| / (r(0) · (N−L)/N)`.
2. **Lag search range:**
   - `L_min = max(8, min_carriers · fw / bw_search)`. This rules out the main lobe of the band-limited autocorrelation and short preamble repetitions (e.g. the 802.11 STF).
   - `L_max = min(N/3, max_fft · fw / bw_search)`, so at least about 3 symbols have to fit in the window.
3. **Detection:** peak `L*` of `ρ`. It must pass `ρ(L*) / median(ρ[L_min:L_max]) ≥ detect_threshold` (default 4). If it fails: "no OFDM signature" and the box is skipped.
4. **Fractional refinement:** `r(τ) = Σ_k P[k]·e^{j2πkτ/M}` can be evaluated at any real `τ` in O(M) from the power spectrum `P` that has already been computed. A golden-section search on `|r(τ)|` over `[L*−1, L*+1]` gives `Tu = τ*/fw`, accurate to about 10⁻⁵ relative. That is enough for 2048-point FFTs, where an edge-carrier ICI error under 0.01 bin is needed.

### Stage 2 — Resample to the symbol grid + fractional CFO
1. Provisional oversampled FFT size: `Nfft_p = next_pow2(Tu · fw)`.
2. FFT-resample the whole segment to `fr = Nfft_p / Tu` (output length `round(N·fr/fw)`, with the true achieved rate recomputed). After this, **one useful symbol is ≈ exactly `Nfft_p` samples**, so the CP lag becomes an integer.
3. Fractional CFO comes from the phase of the CP correlation at the exact lag:
   `ε_f = −∠r(Nfft_p) / (2π Tu)`, which is in `(−Δf/2, Δf/2]`. It is mixed out of `y_r`. The integer-carrier part of the CFO can't be seen at this point. Stage 5 handles it with the DC null / band centre, and Stage 6 with ZC.

### Stage 3 — Symbol period, CP length, per-symbol timing
1. `c[n] = y_r[n] · conj(y_r[n+Nfft_p])`. Inside a CP this is coherent, everywhere else it averages out.
2. **Ts:** smooth `Re{c}` with a short moving average and take its autocorrelation. The strongest peak in `(Nfft_p, 2·Nfft_p]` is the symbol period `Ts_samp`, refined parabolically. `Ncp = Ts_samp − Nfft_p`.
3. **Timing metric (van de Beek / Schmidl–Cox style):**
   `P[n] = Σ_{k<Ncp} c[n+k]`, and `Γ[n] = |P[n]| / √(E₁[n]·E₂[n])` (normalized to 0…1). Each symbol's CP start shows up as a triangular peak.
4. **Coarse grid:** fold `|P|` modulo `Ts_samp`. The peak phase gives the grid offset, and the slots are `s_i = φ + i·Ts`.
5. **Per-symbol refinement (handles variable CP / LTE):** search `|P|` within `±(Ncp/2 + 4)` samples of each predicted slot and take a parabolic peak. This gives a fractional start `ŝ_i`, and the next prediction is made from `ŝ_i`. A longer CP gives a plateau in `|P|`, so the plateau centre is used. Any timing error left over stays inside the CP and is removed in Stage 8.
6. **Final Ts:** a linear fit of `ŝ_i` against `i` gives the precise mean Ts. Symbols whose fit residual is larger than about Ncp/4 are reported as long-CP symbols (`cp_pattern` in the metadata).

### Stage 4 — Burst time bounds & number of symbols
1. A slot counts as a valid OFDM symbol if `Γ(ŝ_i) ≥ γ_thr`, where `γ_thr = max(cp_corr_threshold, min(0.6, 2/√Ncp))`. The second term protects against the noise floor of short-CP metrics.
2. Valid slots form a **run**. Gaps of up to 2 slots are allowed inside a run if their energy is within 6 dB of the run median. This keeps ZC or preamble symbols whose CP doesn't correlate well. The **longest run** is taken.
3. **Energy extension (bounds only):** the run is extended outward one Ts-chunk at a time while chunk energy is more than 6 dB above the noise floor (estimated from the quietest chunks in the margin). This pulls non-CP preambles such as the WiFi STF into the box, but they are not demodulated.
4. Results:
   - `t_start` / `t_end`: the extended run edges, converted back to absolute file time.
   - `n_symbols`: the number of slots in the run.
   - `t_sym[i]`: the start of each symbol, kept for the debug plot.

### Stage 5 — FFT grid, active carriers, Nfft, frequency bounds
1. **FFT window per symbol:**
   - it starts at `u_i = ŝ_i + Ncp − b`, where the backoff `b = clamp(Ncp/4, 1, 8)` keeps the window inside the CP, away from ISI,
   - the window is `round(u_i)`, with the fractional part `δ_i` corrected afterwards,
   - correction: `Y[i,k] = FFT(·)[k] · e^{+j2πk(b+δ_i)/Nfft_p}`, using signed, fft-shifted `k`.
2. **Active-carrier mask:** `P̄_k` is the mean power per bin over all run symbols.
   - Noise level is the 10th percentile, which is safe because the margin and oversampling always leave empty bins. Signal level is the median of the top half.
   - A bin is active if `P̄_k` is above the midpoint (in dB) of those two levels **and** more than 3 dB above noise.
   - Span `[k_lo, k_hi]`, with `N_span = k_hi − k_lo + 1`. `N_active` is the number of active bins, and the nulls inside the span (DC, gaps) are listed.
3. **FFT size (your rule):** `Nfft = 2^ceil(log2(N_span + 1))`, i.e. the next power of two strictly larger than the carrier count. Examples: 802.11a 53 → 64, LTE‑20 1201 → 2048, DVB‑T 2k 1705 → 2048. Also reported:
   - `Ncp_nfft = round(Tcp · Nfft · Δf)`, e.g. 16 / 144 / 160, which makes it easy to recognize a standard,
   - `fs_nominal = Nfft · Δf`, e.g. 20 MHz or 30.72 MHz.
   - The demodulation keeps working on the oversampled `Nfft_p` grid. The empty bins don't matter, and this avoids resampling a second time.
4. **OBW:** the 99 % OBW (`obw_percent`) of the time-trimmed burst, computed with Welch and `RBW ≤ Δf/2`. It is reported, and `OBW/Δf` is used as a cross-check / fallback carrier count if the grid mask fails.
5. **Frequency bounds:** `f_lo/hi = f_box_center + ε_f + (k_lo − ½)Δf … (k_hi + ½)Δf`, i.e. the Rect edges sit half a carrier spacing outside the outer carriers. The centre of the span (or the DC null, if there is one) gives the integer CFO estimate relative to the box centre.

### Stage 6 — Zadoff-Chu symbol detection & parameter estimation
**Model:** on a ZC symbol, a stretch of carriers (k ∈ segment) carries
`Y[k] = H[k] · A · exp(−jπ u (m)(m+1)/N_zc)`, `m = k − k_a + q`.
The second difference of its phase is constant: `−2πu/N_zc`. This model also covers:
- even-length ZC (an `n²` phase differs only by a linear term),
- cyclically extended ZC (DMRS-style, `N_zc` < segment length), because the formula is periodic modulo N for odd N,
- punctured DC (LTE PSS), because the sequence index runs straight across the DC carrier.

1. **Chirp statistic per symbol:** for each triple of non-null active carriers,
   `z_k = Y[k+2] · conj(Y[k+1])² · Y[k]`. Its phase is the 2nd difference, and a smooth channel cancels to first order.
2. **Local coherence:** a sliding mean of `z_k/|z_k|` over 16 carriers. Data symbols give about `1/√16`, a ZC segment about 1. Segments with coherence ≥ `zc_coherence` (default 0.7) and at least 12 carriers are ZC candidates. This covers ZC on the whole band and on a sub-band (e.g. LTE PSS on the centre 62 of 1200).
3. **Reject trivial chirps:** constant symbols or plain linear phase (e.g. repeated BPSK pilots, unmodulated carriers) give an angle of about 0 and are rejected. The amplitude must also be flat (CV of `|Y|` < 0.35).
4. **Precise chirp rate `c = u/N_zc mod 1` (coarse-to-fine unwrapping):**
   - lag-D second differences: `z_k^(D) = Y[k+2D]·conj(Y[k+D])²·Y[k]`, with phase `−2πcD²`,
   - D = 1, 2, 4, 8, … up to segment/4. Each step uses the previous estimate to unwrap, so precision grows like D².
5. **Find `(N_zc, u)`:**
   - Candidate lengths: primes in `[0.5·L, 2·L]`, `L`, `L±1`, and the standard lengths {63, 139, 839} (LTE/NR PSS, PRACH).
   - For each `N`: `u = round(c·N) mod N`, with `gcd(u,N) = 1` and `u ≠ 0`. The score is the root-mismatch `|c·N − u|`.
   - **Validation:** coherent fit `|Σ Y[k]·conj(X_{N,u}[k]) · e^{−jθ̂k}| / Σ|Y|` (the best linear phase θ̂ comes from the ratio's lag‑1 phase). The best score wins: the smallest N among near-ties, primes preferred.
6. **Cyclic shift / index `q`:**
   - `q` can't be told apart from a timing delay (it is only a linear phase term). It is fixed by assuming the residual delay after Stage 5 compensation is about 0: `q ≡ −s·N/(2πu) (mod N)` via the modular inverse of `u`, where `s` is the leftover slope.
   - This pins the absolute sequence index, and so the absolute constant phase.
7. **Output per ZC symbol:** symbol index, carrier segment `[k_a, k_b]`, `N_zc`, `u`, `q`, coherence, fit quality, and SNR (from the fit residual). Several ZC symbols are supported (e.g. PSS in several frames, DMRS in every slot).

### Stage 7a — Equalization with ZC (when found)
1. `H_zc[k] = Y_zc[k] / X[k]` on the segment, smoothed with a short moving average of complex values (3–5 carriers).
2. **Carriers outside a sub-band ZC** (e.g. PSS covers only 62 of 1200): fit `|H|` (mean) and phase `a + b·k` (constant + delay) on the segment and extend it to every active carrier. Stage 8's per-carrier DD refinement then fixes the extrapolated carriers.
3. **Several ZC symbols:** `H` is interpolated linearly in time between the ZC symbols on either side of each data symbol (nearest one at the edges). This follows phase drift from residual CFO or sampling-clock offset.
4. Result: absolute phase alignment with **no rotation ambiguity**, as long as data and ZC share the TX phase reference. `phase_ref = "zadoff-chu"`.

### Stage 7b — Blind equalization (no ZC)
1. Modulation family pre-check on raw `Y`. Per-carrier M-th-power coherence `|Σ_i (Y/|Y|)^M|/n` for M = 2, 4, 8 picks the power used for phase estimation (QAM uses M = 4).
2. Per carrier: `A_k = Σ_i Y[i,k]^M / |Y[i,k]|^{M−2}` (weighted).
3. **Unwrap `∠A_k` across carriers, then divide by M.** Because the channel is continuous in frequency, the per-carrier ambiguity becomes **one global** ambiguity of 2π/M.
4. `|H_k|` = RMS of `|Y[i,k]|` over symbols.
5. `phase_ref = "blind"`, and the metadata flags `phase_ambiguity_deg = 360/M`.

### Stage 8 — Per-symbol tracking (both paths)
For each data symbol `i`, `z = Y[i,:]/H` on the active carriers, then 2 iterations of:
- hard decisions `d` for the current modulation guess, error `e_k = z_k·conj(d_k)`,
- timing slope `β_i = ∠Σ e_{k+1}·conj(e_k)` and CPE `α_i = ∠Σ e_k·e^{−jβ_i k}`,
- rotate: `z_k ← z_k · e^{−j(α_i + β_i k)}`.

Then **per-carrier DD refinement:** `H_k ← H_k · mean_i(z_ik·conj(d_ik))`, 1 iteration. This fixes channels extrapolated from a sub-band ZC and blind amplitude errors.

### Stage 9 — Modulation classification, EVM, demapping
1. Data REs: active carriers × data symbols (ZC symbols and nulls excluded). Normalized to unit mean power, with a gain re-fit per candidate (LS, 2 iterations).
2. Candidates: BPSK, QPSK, 8PSK, 16QAM, 64QAM, 256QAM (or the user's choice).
3. **Score:** Gaussian-mixture log-likelihood with σ² = that candidate's EVM². The highest LL wins. This avoids the "denser constellation always has lower EVM" bias. EVM is reported in %, plus `mer_db`.
4. Bits are written only if `EVM ≤ max_evm_pct` (default 30 %). Otherwise the metadata still gets the full sync parameters, plus `demod_status = "EVM too high"`.
5. **Mapping conventions** (written down in `PLUGIN_DOC`):
   - square QAM: the I half-bits come first, then the Q half-bits, each PAM axis Gray-coded MSB first, with levels in ascending order,
   - BPSK: sign of I (− → 0),
   - 8PSK: Gray code on the phase index.
6. Bit order: symbol 0 carriers k_lo→k_hi, then symbol 1, and so on. Pilots aren't known, so they are demapped like data. That is the "all active carriers" choice.

### Stage 10 — Overlay update
- `points`: resized to `(t_start, f_lo)–(t_end, f_hi)`.
- `iq` / `fs`: FFT-DDC of the burst, centred on the new box, `fs = new bandwidth` (the same convention as `get_samples()`), so downstream plugins (CRC, FEC, …) see consistent data.
- `metadata` (adds to the existing dict, deep-copied):

| Key | Meaning |
|---|---|
| `ofdm_detected` | bool |
| `tu_us`, `tcp_us`, `ts_us`, `cp_ratio`, `cp_pattern` | timing |
| `subcarrier_spacing_hz`, `nfft`, `ncp_nfft`, `fs_nominal_hz` | numerology |
| `n_symbols`, `n_data_symbols`, `n_active_carriers`, `n_span_carriers`, `null_carriers` | structure |
| `obw_hz`, `fc_hz`, `cfo_frac_hz`, `cfo_int_carriers` | frequency |
| `cp_corr_peak`, `snr_est_db` | quality |
| `zc_symbols` | list of {index, N_zc, u, q, carriers, coherence} |
| `phase_ref`, `phase_ambiguity_deg` | alignment |
| `modulation`, `evm_pct`, `mer_db`, `demod_status` | demod |
| `bits`, `hex`, `num_bits`, `bits_per_symbol_row` | payload |

- `display_str`: e.g. `OFDM 64/16 Δf=312.5k 20sym 16QAM ZC(u=25)`
- `hover_str`: a summary line plus `Bits:` / `Hex:` previews through `format_hover_bits` (truncated to `max_hover_bits`).
- `result.update(o.id, …)`, then a summary in `result.log`. A warning is shown if no box synced.

---

## 4. Debug mode (`debug_plots = True`, first 3 synced boxes)
All plots go into one plugin tab, **"OFDM Debug"**, as F-key sub-plots:

| Sub-plot | Content | Regions |
|---|---|---|
| `B#n Lag Corr` | ρ(L) against lag (µs) | detected Tu ± resolution |
| `B#n CP Sync` | traces: normalized metric Γ[n] and |y| (time, ms) | per symbol: CP (orange), useful part (blue), ZC symbols (magenta), energy-extended preamble (grey) |
| `B#n Carriers` | mean carrier power (dB) against frequency offset (kHz) | active span (green), nulls (red), ZC sub-band (magenta) |
| `B#n ZC / Sym` | per-symbol ZC coherence, Γ peak and EVM against symbol index | detection threshold band |

The **constellation** opens as a native Scatter tab (`result.open_constellation`) with all equalized data REs, only if Stage 9 was reached. A second scatter of the raw (un-equalized) ZC symbol is added if one was found, to sanity-check the phase alignment.

## 5. Parameters

| Key | Type | Default | Notes |
|---|---|---|---|
| `search_margin_pct` | float | 10 | how far the box is widened for the search |
| `min_carriers` | int | 16 | lower bound for the Tu search |
| `max_fft` | int | 8192 | upper bound for the Tu search |
| `detect_threshold` | float | 4.0 | ρ peak / median |
| `cp_corr_threshold` | float | 0.3 | Γ needed for a valid symbol |
| `extend_with_energy` | bool | True | include non-CP preamble in the time bounds |
| `obw_percent` | float | 99 | OBW report |
| `zc_search` | bool | True | Stage 6 on/off |
| `zc_coherence` | float | 0.7 | ZC segment threshold |
| `modulation` | choice | Auto | Auto / BPSK / QPSK / 8PSK / 16QAM / 64QAM / 256QAM |
| `max_evm_pct` | float | 30 | bits gate |
| `max_hover_bits` | int | 64 | tooltip |
| `debug_plots` | bool | False | section 4 |

All tooltips follow the existing parameter schema conventions.

## 6. Verification plan (scratch, deleted afterwards)
A temporary script `scratch_ofdm_test.py` builds signals in memory, builds a `PluginContext` with `extract_iq_cb` and a mock Rect, runs `run()`, checks the results, and is then **deleted**.

| Case | Signal | Checks |
|---|---|---|
| A | 802.11a-like: Nfft 64, CP 16, 52 carriers + DC null, 16QAM, 30 symbols, fs = 25 Msps (not a multiple of Δf), CFO 37 kHz, SNR 25 dB | Tu, Tcp, Nfft = 64, N_sym, bounds within ½ symbol, blind demod with BER 0 up to the rotation ambiguity |
| B | LTE-like: Nfft 2048 @ 30.72 M, 1200 carriers, CP 160/144 pattern, QPSK, PSS ZC (u=25, N=63) on the centre 62 carriers in symbol 6 | variable CP tolerated, ZC found with u = 25 / N = 63, **BER 0 with absolute phase** |
| C | Nfft 256, CP 1/8, 64QAM, full-band ZC (prime N=211) in symbols 0 and 10, sampling-clock offset 20 ppm | several ZC symbols, time-interpolated H, 64QAM picked |
| D | Box drawn 30 % too wide plus noise-only box | bounds snap tight; the noise box gives "no OFDM" and is left unchanged |
| E | Low SNR (8 dB) QPSK | sync still works, EVM gate behaves |

Runtime target: under 2 s per box for Case B (about 140 symbols × 2048 points).

## 7. Risks & mitigations
- **Repetitive preambles** (STF, LTF) can give strong lag peaks. Mitigated by `L_min`, by picking the peak with the best CP-shaped periodicity, and by the user being able to raise `min_carriers`.
- **Partially loaded carriers** (LTE with unallocated RBs) end up in the global mask with low power. Their REs will demap to noise bits. This follows your "all active carriers" choice, and `n_active_carriers` makes it visible.
- **Sampling-clock drift** on long bursts: per-symbol timing (Stage 3) plus slope tracking (Stage 8) handles it.
- **Picking the exact ZC length is ambiguous** for long sequences seen only partly. The chirp rate is still exact, so equalization works either way. The reported `(N_zc, u)` is the best rational fit, labelled with its fit quality.
- **Non-ZC known pilots** (scattered pilots in DVB, LTE CRS) are not used in v1. They could be added later with the same equalizer interface.
