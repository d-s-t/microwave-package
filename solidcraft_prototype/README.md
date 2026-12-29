# SolidCraft Prototype — Channeled Multi-Port Lid

Headless parametric build of the 40 × 40 mm channeled multi-port lid matching
`base_parts/lid_inside.SLDPRT` using `solidcraft-cli 0.75.0`.

## Benchmark Results (`solidcraft_prototype/build_lid.py --drawing`)

| Part | SolidCraft CLI compute | End-to-end (incl. STEP + `.sc`) | SolidCraft volume | SolidWorks target | Δ Volume | Bodies / Faces | STEP size |
|---|---:|---:|---:|---:|---:|---|---:|
| 40×40 6-port channeled lid | `1.52 s` (`2.30 s` cold) | `6.24 s` | `2046.1343 mm³` | `2046.1343 mm³` | **`0.0000 mm³`** | `1` / `121` | `346,651 B` |
| 40×40 8-port channeled lid | `2.37 s` | `6.79 s` | `1949.4151 mm³` | `1949.4151 mm³` | **`0.0000 mm³`** | `1` / `163` | `425,453 B` |

- Bounding box: `[-20.0000, -20.0000, 0.0000]` to `[20.0000, 20.0000, 1.5000]` mm (exact match).
- 2D Drawing (`drawing.create` + 3 `drawing.view.base` views: top, bottom, iso + `drawing.export` PDF): **`0.78 s`**, `156,521 B` (`out/lid_6port_drawing.pdf`).
- Note: `solidcraft-cli.exe` runs **completely headless** (even inside a locked sandbox, no GUI/COM/license/modal dialogs).

## Key Takeaway vs. SolidWorks

- **Geometry fidelity:** Exact (`0.0000 mm³` diff on both 6-port and 8-port channeled lids, zero boolean warnings).
- **Speed & reliability:** ~1.5–2.4 s compute per part with zero COM hangs, no equation-order bugs, and git-diffable JSON/Python scripts.
- **2D drawings:** Built-in headless PDF/SVG/DXF export works in < 1 s; full manufacturing drawings still need adding dimensions, section cuts (`drawing.view.section`), detail views (`drawing.view.detail`), and hole callouts (`drawing.hole_callout`) to match `solidworks_drawing.py`.
- **Next step if adopting:** Prototype `box` and a fully dimensioned 2D drawing PDF, then verify HFSS imports the SolidCraft `.STEP` cleanly alongside SolidWorks.

## Reproduce

```powershell
python solidcraft_prototype/build_lid.py --cli <path-to-solidcraft-cli.exe> --drawing
```
