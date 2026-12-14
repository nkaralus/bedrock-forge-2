"""Marketplace Packaging & Distribution Bundle Builder (scripts/build_marketplace_bundle.py).

Requires verify_release_stamp(addon_path) from scripts/release_gate.py to pass first
(failing closed if unstamped or modified after stamping), and writes a clean distribution
bundle into dist/marketplace/<slug>_v<semver>/:
- <slug>_v<semver>.mcaddon (combined BP + RP archive)
- <slug>_BP_v<semver>.mcpack and <slug>_RP_v<semver>.mcpack (standalone split packs)
- STORE_LISTING_SPEC.json (custom block count, entity count, recipe count, min_engine_version, script modules)
- MEDIA_CHECKLIST.json (pack_icon.png 256x256+ check + showcase_output/ renders)
- SHA256SUMS.txt and RELEASE_NOTES.md (from release_manifest.json + git log)
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from bedrock_forge_2 import addon_rules, pack_resolver  # noqa: E402

FORBIDDEN_ARCHIVE_SUFFIXES = (".bak", ".tmp", ".part", ".swp")


def _load_script(name: str):
    p = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_bmb_{name}", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _zip_single_pack(pack_root: Path, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(pack_root.rglob("*")):
            if f.is_file() and ".git" not in f.parts and not f.name.endswith(FORBIDDEN_ARCHIVE_SUFFIXES):
                zf.write(f, f.relative_to(pack_root).as_posix())
    return out_path


def _extract_store_listing_spec(addon_path: Path, slug: str, semver: str, bp_root: Optional[Path], rp_root: Optional[Path]) -> Dict[str, Any]:
    blocks = len(list((bp_root / "blocks").rglob("*.json"))) if (bp_root and (bp_root / "blocks").is_dir()) else 0
    entities = len(list((bp_root / "entities").rglob("*.json"))) if (bp_root and (bp_root / "entities").is_dir()) else 0
    items = len(list((bp_root / "items").rglob("*.json"))) if (bp_root and (bp_root / "items").is_dir()) else 0
    recipes = len(list((bp_root / "recipes").rglob("*.json"))) if (bp_root and (bp_root / "recipes").is_dir()) else 0
    loot_tables = len(list((bp_root / "loot_tables").rglob("*.json"))) if (bp_root and (bp_root / "loot_tables").is_dir()) else 0

    min_engine_version = [1, 21, 0]
    script_modules: List[Dict[str, Any]] = []
    if bp_root and (bp_root / "manifest.json").is_file():
        try:
            bm = json.loads((bp_root / "manifest.json").read_text(encoding="utf-8"))
            min_engine_version = (bm.get("header") or {}).get("min_engine_version") or min_engine_version
            for dep in bm.get("dependencies") or []:
                if isinstance(dep, dict) and dep.get("module_name"):
                    script_modules.append({"module_name": dep["module_name"], "version": dep.get("version")})
        except Exception:
            pass

    return {
        "addon_name": addon_path.name,
        "slug": slug,
        "version": semver,
        "min_engine_version": min_engine_version,
        "custom_block_count": blocks,
        "entity_count": entities,
        "item_count": items,
        "custom_recipe_count": recipes,
        "loot_table_count": loot_tables,
        "script_modules": script_modules,
    }


def _render_showcase_renders(addon_path: Path, bundle_dir: Path, slug: str, rp_root: Optional[Path]) -> List[Dict[str, str]]:
    """Deterministically render 2x2 showcase PNGs into <bundle_dir>/showcase/ using render_sheet."""
    showcase_dir = bundle_dir / "showcase"
    showcase_dir.mkdir(parents=True, exist_ok=True)
    rendered: List[Path] = []

    if rp_root and (rp_root / "models").is_dir():
        candidates = sorted((rp_root / "models" / "entity").glob("*.geo.json")) if (rp_root / "models" / "entity").is_dir() else []
        if not candidates:
            candidates = sorted((rp_root / "models").rglob("*.geo.json"))
        try:
            from bedrock_forge_2 import render as bf2_render
            for gp in candidates[:3]:
                try:
                    model = json.loads(gp.read_text(encoding="utf-8"))
                    out_png = showcase_dir / f"{gp.stem.replace('.geo', '')}_som_2x2.png"
                    bf2_render.render_sheet(model, out_png)
                    if out_png.is_file():
                        rendered.append(out_png)
                except Exception:
                    continue
        except Exception:
            pass

    if not rendered:
        # Fallback deterministic 2x2 key-art sheet from RP pack_icon.png / textures
        from PIL import Image, ImageDraw
        sheet = Image.new("RGBA", (512, 512), (24, 30, 42, 255))
        icon_p = (rp_root / "pack_icon.png") if rp_root else None
        if icon_p and icon_p.is_file():
            try:
                with Image.open(icon_p) as im:
                    tile = im.convert("RGBA").resize((240, 240), Image.NEAREST)
                    for ox, oy in ((8, 8), (264, 8), (8, 264), (264, 264)):
                        sheet.paste(tile, (ox, oy))
            except Exception:
                pass
        draw = ImageDraw.Draw(sheet)
        draw.text((16, 12), f"{addon_path.name} Showcase 2x2", fill=(235, 240, 250, 255))
        out_png = showcase_dir / f"{slug}_showcase_2x2.png"
        sheet.save(out_png, format="PNG")
        rendered.append(out_png)

    return [
        {
            "path": f"showcase/{p.name}",
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
        }
        for p in sorted(rendered)
    ]


def _build_media_checklist(
    addon_path: Path,
    bp_root: Optional[Path],
    rp_root: Optional[Path],
    showcase_entries: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    icons: Dict[str, Any] = {}
    missing_items: List[str] = []
    for label, r in (("BP", bp_root), ("RP", rp_root)):
        if not r:
            continue
        icon_p = r / "pack_icon.png"
        if icon_p.is_file():
            w, h = 0, 0
            try:
                from PIL import Image
                with Image.open(icon_p) as im:
                    w, h = im.size
            except Exception:
                pass
            icons[label] = {"exists": True, "width": w, "height": h, "meets_256x256": (w >= 256 and h >= 256)}
        else:
            icons[label] = {"exists": False, "width": 0, "height": 0, "meets_256x256": False}
            missing_items.append(f"{label}/pack_icon.png")

    if showcase_entries is not None:
        showcase_files = showcase_entries
        if not showcase_entries:
            missing_items.append("showcase/*.png")
    else:
        raw_files: List[str] = []
        for base in (addon_path / "showcase_output", REPO_ROOT / "showcase_output"):
            if base.is_dir():
                raw_files.extend(p.relative_to(base.parent).as_posix() for p in sorted(base.rglob("*.png"))[:25])
        showcase_files = raw_files  # type: ignore[assignment]

    return {
        "pack_icons": icons,
        "showcase_renders_found": len(showcase_files),
        "showcase_files": showcase_files,
        "missing_items": missing_items,
    }


def _collect_git_log(addon_path: Path) -> List[str]:
    if not (addon_path / ".git").exists():
        return []
    tag_proc = subprocess.run(
        ["git", "tag", "--list", "pre-forge-patch-*", "--sort=-creatordate"],
        cwd=str(addon_path),
        capture_output=True,
        text=True,
        timeout=15,
    )
    tags = [ln.strip() for ln in tag_proc.stdout.splitlines() if ln.strip()]
    rev_range = f"{tags[0]}..HEAD" if tags else "-n 10"
    args = ["git", "log", "--oneline"] + ([rev_range] if tags else ["-n", "10"])
    proc = subprocess.run(args, cwd=str(addon_path), capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        return []
    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]


def build_marketplace_bundle(
    addon_path: Path,
    *,
    manifest_path: Optional[Path] = None,
    out_root: Optional[Path] = None,
    render_showcase: bool = False,
) -> Dict[str, Any]:
    addon_path = Path(addon_path)
    rg = _load_script("release_gate")
    mpath = Path(manifest_path) if manifest_path else rg.RELEASE_MANIFEST_PATH

    stamp_check = rg.verify_release_stamp(addon_path, manifest_path=mpath)
    if not stamp_check.get("valid"):
        return {
            "ok": False,
            "addon": addon_path.name,
            "error": f"release stamp verification failed: {stamp_check.get('reason')}",
            "stamp_check": stamp_check,
        }

    pairs = pack_resolver.resolve_pack_roots(addon_path)
    bp_root, rp_root = pairs[0] if pairs else (None, None)

    semver = "1.0.0"
    for r in (bp_root, rp_root):
        if r and (r / "manifest.json").is_file():
            try:
                ver = (json.loads((r / "manifest.json").read_text(encoding="utf-8")).get("header") or {}).get("version")
                if isinstance(ver, list) and len(ver) >= 3:
                    semver = f"{ver[0]}.{ver[1]}.{ver[2]}"
                    break
            except Exception:
                pass

    slug = re.sub(r"[^a-z0-9_-]+", "-", addon_path.name.lower()).strip("-") or "addon"
    rules = addon_rules.load_addon_rules(addon_path)
    bundle_dir = addon_rules.resolve_dist_dir(addon_path, Path(out_root) if out_root else None)

    canonical_name = str(rules.get("canonical_mcaddon_name") or f"{slug}_v{semver}.mcaddon")
    mcaddon_out = addon_rules.assert_path_contained(bundle_dir / canonical_name, bundle_dir, label="mcaddon")
    rg.build_mcaddon_from_addon(addon_path, mcaddon_out)
    versioned_mcaddon = addon_rules.assert_path_contained(bundle_dir / f"{slug}_v{semver}.mcaddon", bundle_dir, label="versioned_mcaddon")
    if versioned_mcaddon != mcaddon_out:
        rg.build_mcaddon_from_addon(addon_path, versioned_mcaddon)

    split_packs: List[str] = []
    if bp_root and bp_root.is_dir():
        bp_out = bundle_dir / f"{slug}_BP_v{semver}.mcpack"
        _zip_single_pack(bp_root, bp_out)
        split_packs.append(str(bp_out))
    if rp_root and rp_root.is_dir():
        rp_out = bundle_dir / f"{slug}_RP_v{semver}.mcpack"
        _zip_single_pack(rp_root, rp_out)
        split_packs.append(str(rp_out))

    store_spec = _extract_store_listing_spec(addon_path, slug, semver, bp_root, rp_root)
    store_path = bundle_dir / "STORE_LISTING_SPEC.json"
    store_path.write_text(json.dumps(store_spec, indent=2) + "\n", encoding="utf-8", newline="\n")

    showcase_entries = _render_showcase_renders(addon_path, bundle_dir, slug, rp_root) if render_showcase else None
    media_chk = _build_media_checklist(addon_path, bp_root, rp_root, showcase_entries=showcase_entries)
    media_path = bundle_dir / "MEDIA_CHECKLIST.json"
    media_path.write_text(json.dumps(media_chk, indent=2) + "\n", encoding="utf-8", newline="\n")

    rec = stamp_check["record"]
    commits = _collect_git_log(addon_path)
    notes_lines = [
        f"# Release Notes — {addon_path.name} v{semver}",
        "",
        f"- **Timestamp (UTC):** {rec.get('timestamp', '')}",
        f"- **Git Commit SHA:** `{rec.get('git_commit_sha', '')}`",
        f"- **Release Stamp `.mcaddon` SHA-256:** `{rec.get('mcaddon_sha256', '')}`",
        f"- **Battery Gate Fingerprint:** `{rec.get('battery_gate_fingerprint', '')}`",
        "",
        "## Feature Summary",
        f"- Custom Blocks: {store_spec['custom_block_count']}",
        f"- Entities: {store_spec['entity_count']}",
        f"- Items: {store_spec['item_count']}",
        f"- Custom Recipes: {store_spec['custom_recipe_count']}",
        f"- Min Engine Version: {store_spec['min_engine_version']}",
        "",
        "## Git Log",
    ] + ([f"- {c}" for c in commits] if commits else ["- Initial stamped marketplace release"])
    notes_path = bundle_dir / "RELEASE_NOTES.md"
    notes_path.write_text("\n".join(notes_lines) + "\n", encoding="utf-8", newline="\n")

    sha_lines: List[str] = []
    for f in sorted(bundle_dir.rglob("*")):
        if f.is_file() and f.name != "SHA256SUMS.txt":
            rel = f.relative_to(bundle_dir).as_posix()
            digest = hashlib.sha256(f.read_bytes()).hexdigest()
            sha_lines.append(f"{digest}  {rel}")
    sha_path = bundle_dir / "SHA256SUMS.txt"
    sha_path.write_text("\n".join(sha_lines) + "\n", encoding="utf-8", newline="\n")

    return {
        "ok": True,
        "addon": addon_path.name,
        "slug": slug,
        "version": semver,
        "bundle_dir": str(bundle_dir),
        "mcaddon": str(mcaddon_out),
        "split_packs": split_packs,
        "store_listing_spec": store_spec,
        "media_checklist": media_chk,
    }


def build_all_stamped(
    *,
    manifest_path: Optional[Path] = None,
    out_root: Optional[Path] = None,
    render_showcase: bool = False,
) -> Dict[str, Any]:
    rg = _load_script("release_gate")
    mpath = Path(manifest_path) if manifest_path else rg.RELEASE_MANIFEST_PATH
    if not mpath.is_file():
        return {"ok": False, "error": f"release manifest not found: {mpath}", "bundles": []}
    doc = json.loads(mpath.read_text(encoding="utf-8"))
    bundles: List[Dict[str, Any]] = []
    for name, rec in (doc.get("releases") or {}).items():
        ap = Path(rec.get("addon_path") or "")
        if ap.is_dir():
            bundles.append(build_marketplace_bundle(ap, manifest_path=mpath, out_root=out_root, render_showcase=render_showcase))
        else:
            bundles.append({"ok": False, "addon": name, "error": f"addon_path missing: {ap}"})
    return {"ok": True, "bundles_count": len(bundles), "bundles": bundles}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build Marketplace Distribution Bundles for Stamped Add-Ons.")
    parser.add_argument("--addon-path", default="")
    parser.add_argument("--all-stamped", action="store_true")
    parser.add_argument("--render-showcase", action="store_true")
    parser.add_argument("--out-root", default="")
    parser.add_argument("--manifest", default="")
    args = parser.parse_args(argv)

    oroot = Path(args.out_root) if args.out_root else None
    mpath = Path(args.manifest) if args.manifest else None
    if args.all_stamped:
        res = build_all_stamped(manifest_path=mpath, out_root=oroot, render_showcase=args.render_showcase)
    elif args.addon_path:
        res = build_marketplace_bundle(Path(args.addon_path), manifest_path=mpath, out_root=oroot, render_showcase=args.render_showcase)
    else:
        parser.error("Provide --addon-path or --all-stamped")
        return 2
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
