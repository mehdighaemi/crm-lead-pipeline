# Prompt / asset log — CRM Lead Pipeline

No AI image, video or TTS generation was used for this project.
Diagram and cover are built with code (`docs/build_assets.py`, Pillow):
- tool: Python 3.12.3 + Pillow, local execution
- prompt / negative prompt / seed / model: NOT APPLICABLE (no generation)
- inputs: box/arrow layout constants in the script; no reference images

| Output | Bytes | SHA-256 |
|---|---:|---|
| docs/architecture.png | 53294 | e7cd4e76a77fc8b6c206f959dbe64971fc5a257264b56c08106336d649f9672d |
| docs/architecture.svg | 8034 | 4d77bf9f715c705f5ed1aee65a651af74ecc026a4fd975bcef87de387487788e |
| docs/cover.png | 55540 | 37c8490a2899a6a6e4b4df78f94d72dfc673efe6844937e2cdca7fdd1564e766 |

## Regeneration 2026-12-24 (GitHub wave-1 wording audit)
- Reason: replace over-apologetic "spec sample / mock-proven" asset wording with
  "reference implementation / contract-tested"; evidence status unchanged.
- Tool: Python + Pillow via `docs/build_assets.py`; prompt / negative prompt /
  seed / model: NOT APPLICABLE (code-drawn, no generation).
- Outputs: architecture.png 52502 B sha256 dc8e9089850b42cedaf847be5a2361870d4bba9d0b7f162b520fac57dec6e30d;
  architecture.svg 8045 B sha256 b86e427247fe0e0b272bb6096e562fd6c5ce3cc02f6dae912ea17c5e2976ea95;
  cover.png 55322 B sha256 6a5334da03d192e19b8014560d299f4098a5cf709bd67605fd82737e2a87ad30.
