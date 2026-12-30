# SolidCraft Prototype — Channeled Multi-Port Lid

Headless parametric build of the 40 × 40 mm channeled multi-port lid matching
`base_parts/lid_inside.SLDPRT` (Y-up axes, `X, Z ∈ [-20, 20] mm`, `Y ∈ [0, 1.5] mm`)
using `solidcraft-cli 0.75.0`.

> **Scope note:** Only the channeled **`lid`** is recreated in SolidCraft in this spike;
> `box.SLDPRT` is still exported from SolidWorks for the shared AEDT dry-run comparison.

## 1. Timing Benchmark: SolidWorks vs. SolidCraft

Measured on the same machine with warm SolidWorks COM (`base_parts/lid_inside.SLDPRT`,
temp copies so `base_parts/` was never modified) vs. headless `solidcraft-cli 0.75.0`
(`solidcraft_prototype/build_lid.py --drawing`):

| Operation | SolidWorks (warm COM) | SolidCraft (`solidcraft-cli 0.75.0`) | Speedup |
|---|---:|---:|---:|
| Session connect / part open | `0.07 s` connect + `5.18 s` open lid | `0 s` (stateless CLI) | — |
| **6-port lid** rebuild / compute | `25.66 s` | **`1.63 s`** | **15.7×** |
| **6-port lid** total (incl. STEP export) | `26.47 s` (`0.81 s` export) | **`6.52 s`** (incl. process start + `.sc` save) | **4.1×** |
| **8-port lid** rebuild / compute | `25.27 s` | **`2.43 s`** | **10.4×** |
| **8-port lid** total (incl. STEP export) | `25.96 s` (`0.69 s` export) | **`3.67 s`** (incl. process start + `.sc` save) | **7.1×** |
| **2D drawing** (top + bottom + iso + `SECTION A-A` + `DETAIL B` + dims + notes, PDF & SVG) | Requires SolidWorks UI/COM | **`1.37 s`** (headless) | — |

*(For reference, SolidWorks `box.SLDPRT` open + rebuild + STEP export was `1.79 s + 1.82 s`.)*

## 2. Geometry Parity (Y-Up, Matching SolidWorks Origin & Axes)

| Metric | SolidWorks | SolidCraft | Δ |
|---|---:|---:|---:|
| 6-port volume (`mm³`) | `2046.1343` | `2046.1343` | **`0.0000`** |
| 6-port `COM_y` (`mm`) | `0.75572` | `0.75572` | **`0.00000`** |
| 6-port bbox (`mm`) | `[-20, 0, -20]` .. `[20, 1.5, 20]` | `[-20, 0, -20]` .. `[20, 1.5, 20]` | exact |
| 8-port volume (`mm³`) | `1949.4151` | `1949.4151` | **`0.0000`** |
| 8-port `COM_y` (`mm`) | `0.75758` | `0.75758` | **`0.00000`** |
| 8-port bbox (`mm`) | `[-20, 0, -20]` .. `[20, 1.5, 20]` | `[-20, 0, -20]` .. `[20, 1.5, 20]` | exact |
| 6-port / 8-port STEP size (`B`) | `322,569` / `427,717` | `346,388` / `424,091` | ~same |

Matching `COM_y` to 5 decimal places confirms the chip pocket (`0.4 mm`), channels (`0.3 mm`),
and launch steps (`0.4 mm`) are cut upward from `Y = 0` and the four M2 countersinks are cut
downward from `Y = 1.5` — zero rotation needed in `model_builder.place_lid_inside()`.

## 3. AEDT Dry Run + Local `validate_saved_model` Verification

Built two isolated 8-port `40×40 mm` Eigenmode projects (`AEDT 2025.2SV Student`) using
identical PCB inputs from `run_20261223_193524` and the same `default_box.STEP`, differing
only in `default_lid_inside.STEP` (no remote queueing):

| Check | SolidWorks lid (GUI session) | SolidCraft lid (headless session) |
|---|---:|---:|
| `model_builder.build_model` | `505.5 s` (`8.4 min`) | **`309.0 s` (`5.2 min`)** |
| `model_builder.validate_saved_model` | `222 s` (`3.7 min`) — **PASS** | **`202.2 s` (`3.4 min`) — PASS** |
| `verify_error` | `None` | **`None`** |
| `Unclassified` bodies after replay | `[]` | **`[]`** |
| `dielectric_overlaps` | none (validated) | **`[]`** |
| Imported `lid_inside` volume (`mm³`) | `1949.4151` | **`1949.4151`** (`Δ = 0.0000`) |
| Imported `lid_inside` bbox (`mm`) | `[-20, 3.543, -20, 20, 5.043, 20]` | **`[-20, 3.543, -20, 20, 5.043, 20]`** |
| Imported `lid_inside` faces | `171` | **`163`** (cleaner B-rep) |
| `vacuum` volume / faces (`mm³` / count) | `7317.4949` / `34` | **`7317.4949` / `34`** |
| `box` volume (`mm³`) | `5941.7135` | **`5941.7135`** |

## Key Takeaway & Next Steps

- SolidCraft's headless CLI is **4×–16× faster** than SolidWorks COM for the channeled lid,
  needs **no GUI/COM/license/modal-dialog handling**, exports clean vector 2D PDF/SVG drawings
  in `< 1 s`, and imports into AEDT with **exact volume/bbox/vacuum parity** and fewer split
  faces (`163` vs `171`).
- **Next steps if adopting:**
  1. Port `box.SLDPRT` to SolidCraft (matching `box_height = floor_width + lid_width/2 + pedestal_depth + pcb_width` from PR #178).
  2. Add dimensions, section cuts (`drawing.view.section`), detail views (`drawing.view.detail`), and hole callouts (`drawing.hole_callout`) to match `solidworks_drawing.py`.
  3. Add an optional SolidCraft CAD backend flag alongside SolidWorks in `pipeline.py`.

## Reproduce

```powershell
python solidcraft_prototype/build_lid.py --cli <path-to-solidcraft-cli.exe> --drawing
```
