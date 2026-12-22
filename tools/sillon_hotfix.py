#!/usr/bin/env python3
"""Build a guarded MTR France 2.0.1 Forge hotfix from the verified Sillon artifact."""
import argparse
import hashlib
import json
import pathlib
import shutil
import sys
import subprocess
import urllib.parse
import urllib.error
import urllib.request
import zipfile

PROJECT = "YJct9p8I"
OLD_ID = "eeQ1UZox"
NEW_ID = "3r3eEopb"
OLD_SHA1 = "b481a56b3817ee8eeaf28768920e9356eb9a1b86"
PREFIX = "fr/mtrfra/"
CONFIG = "mtrfranceaddon.mixins.json"
REFMAP = "mtrfranceaddon.refmap.json"
FAMILIES = (
    "block/copycat/CopycatBlockBase",
    "block/platform/InvisiblePlatform",
    "block/platform/InvisibleSlabPlatform",
    "registry/MTRFRARegistryClient",
    "render/LogoEntityRenderer",
    "render/RATPSignRenderer",
    "render/TicketMachineEntityRenderer",
    "render/VendingMachineEntityRenderer",
)
HEAD = "b0b327dd8880e09a7e92fece753d123cc819803d"

def require(condition, message):
    if not condition:
        raise RuntimeError(message)

def request(url):
    return urllib.request.urlopen(urllib.request.Request(
        url, headers={"User-Agent": "1GNTV/Sillon-MTR-France-hotfix/1.0 (GitHub CI)"}), timeout=120)

class OldReleaseUnavailable(RuntimeError):
    pass

def download_version(folder, version):
    version_id = OLD_ID if version == "2.0.0" else NEW_ID
    filename = f"mtrfranceaddon-forge-{version}+1.20.1.jar"
    dest = folder / filename
    url = f"https://api.modrinth.com/v2/version/{version_id}"
    try:
        with request(url) as response:
            v = json.load(response)
    except urllib.error.HTTPError as error:
        if version != "2.0.0" or error.code not in (404, 410):
            raise
        # Older releases can disappear from API listings. Only the original
        # Modrinth CDN, pinned version and archived file hash are accepted.
        entry = {"url": f"https://cdn.modrinth.com/data/{PROJECT}/versions/{version_id}/{urllib.parse.quote(filename)}",
                 "hashes": {"sha1": OLD_SHA1}}
    else:
        require(v["id"] == version_id and v["project_id"] == PROJECT
                and "forge" in v["loaders"] and "1.20.1" in v["game_versions"],
                f"Wrong Modrinth release: {version_id}")
        candidates = [f for f in v["files"] if f["filename"].lower() == filename.lower()]
        require(len(candidates) == 1, f"Expected exactly one {filename}, found {len(candidates)}")
        entry = candidates[0]
    require(urllib.parse.urlparse(entry["url"]).hostname == "cdn.modrinth.com", "Unexpected download host")
    try:
        with request(entry["url"]) as response, dest.open("wb") as file:
            require(urllib.parse.urlparse(response.geturl()).hostname == "cdn.modrinth.com",
                    "Unexpected CDN redirect")
            shutil.copyfileobj(response, file)
    except urllib.error.HTTPError as error:
        dest.unlink(missing_ok=True)
        if version == "2.0.0" and error.code in (403, 404, 410):
            raise OldReleaseUnavailable("Original 2.0.0 JAR unavailable on Modrinth CDN") from error
        raise
    algorithm = "sha512" if "sha512" in entry["hashes"] else "sha1"
    with dest.open("rb") as file:
        digest = hashlib.file_digest(file, algorithm).hexdigest()
    require(digest == entry["hashes"][algorithm], f"Checksum mismatch: {filename}")
    if version == "2.0.0":
        with dest.open("rb") as file:
            require(hashlib.file_digest(file, "sha1").hexdigest() == OLD_SHA1, "Archived 2.0.0 checksum mismatch")
    print(f"Verified official {version}: {version_id} {algorithm} {digest}", flush=True)
    return dest

def files(z):
    names = [i.filename for i in z.infolist() if not i.is_dir()]
    require(len(names) == len(set(names)), "Duplicate archive paths")
    require(not any(n.upper().startswith("META-INF/") and n.upper().endswith((".SF", ".RSA", ".DSA", ".EC")) for n in names),
            "Signed archive: cannot safely repack")
    return set(names)

def classes(names):
    return {n for n in names if n.endswith(".class")}

def changed(a, b, names):
    return sorted(n for n in names if a.read(n) != b.read(n))

def allowed_new_class(name):
    return any(name.startswith(PREFIX+"mod/"+family+"$") for family in FAMILIES)

def validate_refmap(z):
    config = json.loads(z.read(CONFIG))
    require(config.get("required") is True and config.get("injectors", {}).get("defaultRequire") == 1,
            "Mixin fail-fast protection missing")
    require(config.get("refmap") == REFMAP, "Refmap missing from mixin config")
    ref = json.loads(z.read(REFMAP))
    sections = [ref.get("mappings", {})] + list(ref.get("data", {}).values())
    target = "fr/mtrfra/mod/mixin/tab/CreativeModeTabMixin"
    require(any(any("buildContents" in key for key in s.get(target, {})) for s in sections),
            "CreativeModeTab.buildContents mapping missing")
    for group in ("mixins", "client", "server"):
        for mixin in config.get(group, []):
            require(config["package"].replace(".", "/")+"/"+mixin.replace(".", "/")+".class" in z.namelist(),
                    f"Declared mixin missing: {mixin}")
    return config

def normalized_config(z):
    config = json.loads(z.read(CONFIG))
    config.pop("refmap", None)
    return config

def build(old_path, new_path, patch_path, out, report_path):
    with zipfile.ZipFile(old_path) as old, zipfile.ZipFile(new_path) as new, zipfile.ZipFile(patch_path) as patch:
        on, nn, pn = map(files, (old, new, patch))
        oc, nc, pc = map(classes, (on, nn, pn))
        report = {"reference_commit": HEAD,
                  "official_removed_classes": sorted(oc-nc),
                  "official_added_classes": sorted(nc-oc),
                  "official_changed_classes": changed(old, new, oc&nc),
                  "official_removed_resources": sorted(on-nn-oc),
                  "official_added_resources": sorted(nn-on-nc),
                  "official_changed_resources": changed(old, new, (on&nn)-oc-nc),
                  "optimized_added_classes": sorted(pc-oc),
                  "optimized_removed_classes": sorted(oc-pc)}
        report_path.write_text(json.dumps(report, indent=2))
        # Save only code and mixin metadata for a targeted port if the
        # official release is not a resource-only update.
        if any(report[k] for k in ("official_removed_classes", "official_added_classes", "official_changed_classes")):
            with zipfile.ZipFile(report_path.parent / "port-inputs.zip", "w", zipfile.ZIP_DEFLATED) as diagnostic:
                for label, archive, names in (("old", old, on), ("new", new, nn), ("optimized", patch, pn)):
                    for name in sorted(names):
                        if (name.startswith(PREFIX) and name.endswith(".class")) or name in (CONFIG, REFMAP, "META-INF/MANIFEST.MF", "META-INF/mods.toml"):
                            diagnostic.writestr(label + "/" + name, archive.read(name))
                    javap = shutil.which("javap")
                    if javap:
                        class_names = [n[:-6].replace("/", ".") for n in sorted(classes(names))
                                       if n.startswith(PREFIX)]
                        proc = subprocess.run([javap, "-p", "-c", "-s", "-classpath", str(archive.filename), *class_names],
                                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
                        diagnostic.writestr(label + "/javap.txt", proc.stdout)

        require(not any(report[k] for k in ("official_removed_classes", "official_added_classes", "official_changed_classes")),
                "Official Java bytecode changed; manual source-level port required. See comparison.json.")
        require(normalized_config(old) == normalized_config(new) == normalized_config(patch),
                "Mixin declarations changed; manual validation required")
        validate_refmap(patch)
        # Keep the new official packaging, resources, version and dependencies.
        # Only transfer the known working MTR France classes plus paired mixin config/refmap.
        op, np, pp = [{n for n in s if n.startswith(PREFIX)} for s in (oc, nc, pc)]
        require(op and op == np, "Unexpected package layout")
        require(not (op-pp), "Optimized artifact lacks official classes")
        require(all(allowed_new_class(n) for n in pp-op), "Unexpected new classes in optimized artifact")
        require((oc-op) == (pc-pp), "Bundled non-MTR-France class layout differs")
        require(not changed(old, patch, oc-op), "Bundled non-MTR-France classes differ")
        require(not any(n.endswith(".jar") for n in (on ^ nn) | (on ^ pn)), "Nested dependency layout differs")
        nested = {n for n in on&nn&pn if n.endswith(".jar")}
        require(not changed(old, new, nested) and not changed(old, patch, nested), "Nested dependencies differ")
        for family in FAMILIES:
            name = PREFIX+"mod/"+family+".class"
            require(name in pp and name in op, f"Optimized class missing: {name}")
        require(any(old.read(PREFIX+"mod/"+f+".class") != patch.read(PREFIX+"mod/"+f+".class")
                    for f in FAMILIES), "No optimized class changes detected")
        replacements = pp | {CONFIG, REFMAP}
        # Preserve any existing 2.0.1 refmap entries (no silent removal).
        if REFMAP in nn:
            official_map = json.loads(new.read(REFMAP))
            patched_map = json.loads(patch.read(REFMAP))
            def subset(a, b):
                return all(k in b and (subset(v, b[k]) if isinstance(v, dict) and isinstance(b[k], dict)
                                         else v == b[k]) for k, v in a.items())
            require(subset(official_map, patched_map), "Official refmap contains incompatible entries")
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as result:
            for n in sorted(nn-replacements):
                result.writestr(new.getinfo(n), new.read(n))
            for n in sorted(replacements):
                result.writestr(n, patch.read(n))
    with zipfile.ZipFile(out) as result, zipfile.ZipFile(new_path) as new, zipfile.ZipFile(patch_path) as patch:
        rn, nn = files(result), files(new)
        require(result.testzip() is None, "Corrupt output ZIP")
        require(rn == nn | replacements, "Unexpected output archive contents")
        require(not changed(result, new, nn-replacements), "Official resources/metadata altered")
        require(not changed(result, patch, replacements), "Optimized classes or mixins altered")
        validate_refmap(result)
    report["output_sha256"] = hashlib.file_digest(out.open("rb"), "sha256").hexdigest()
    report["transplanted_entries"] = sorted(replacements)
    report["validation"] = "archive, official code parity, resource parity, strict mixin/refmap checks; no game launch"
    report_path.write_text(json.dumps(report, indent=2))
    print("Hotfix verified:", out, report["output_sha256"], flush=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--optimized-dir", type=pathlib.Path)
    parser.add_argument("--prepare-old", action="store_true")
    parser.add_argument("--out-dir", type=pathlib.Path, default=pathlib.Path("hotfix-output"))
    parser.add_argument("--old", type=pathlib.Path)
    parser.add_argument("--new", type=pathlib.Path)
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    downloads = args.out_dir.parent / "official-downloads"
    downloads.mkdir(exist_ok=True)
    if args.prepare_old:
        try:
            download_version(downloads, "2.0.0")
        except OldReleaseUnavailable as error:
            print(error, file=sys.stderr)
            sys.exit(42)
        return
    require(args.optimized_dir is not None, "--optimized-dir is required")
    old = args.old or download_version(downloads, "2.0.0")
    new = args.new or download_version(downloads, "2.0.1")
    jars = []
    for p in args.optimized_dir.rglob("*.jar"):
        if any(s in p.name for s in ("-sources", "-javadoc", "-dev")):
            continue
        with zipfile.ZipFile(p) as z:
            if CONFIG in z.namelist() and REFMAP in z.namelist():
                jars.append(p)
    require(len(jars) == 1, f"Expected one optimized Forge artifact, found {jars}")
    out = args.out_dir / "mtrfranceaddon-forge-2.0.1+1.20.1-sillon.jar"
    try:
        build(old, new, jars[0], out, args.out_dir/"comparison.json")
    except Exception:
        out.unlink(missing_ok=True)
        raise

if __name__ == "__main__":
    main()
