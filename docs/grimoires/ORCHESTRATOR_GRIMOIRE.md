
## 4-Tier Creative Control & Adversarial Gemma Visual Audit
- Always run `creative_audit_gate(geo_path, diffuse_png_path, preview_sheet_path, reference_image_path, asset_name, asset_class)` before packaging any new or rebuilt asset.
- Tier 2/3 deterministic pre-checks reject `< 12` cubes for airships (`< 8` for creatures/exosuits), floating disconnected parts (`gap > 16px`), flat diffuse textures (`stddev < 4.0`), or missing `*_mers.png` PBR maps.
- Call `forge_get_grimoire(role="art_director")` before sculpting or texturing any asset.
