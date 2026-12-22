#!/usr/bin/env python3
"""Build a guarded MTR France 2.0.1 Forge hotfix from the verified Sillon artifact."""
import argparse
import hashlib
import json
import pathlib
import shutil
import sys
import subprocess
import tempfile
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

# Class and mixin inputs reviewed from GitHub Actions run 51037693015.
# The port is deliberately pinned to these exact binaries, not an arbitrary release.
REVIEWED = {
    "old": "1f605cf796a67199ddaa212ed53ea10fd7aa66c18ef312e7d432abeebea72050",
    "new": "34ea314f5f0522322643bf8529403aed0f3677877f8a4a665d25a85ab33a170f",
    "optimized": "ac18a89f685bef03dd47fc94b798109a067377240e30f668e50b21661378cf77",
}
METADATA = {CONFIG, REFMAP, "META-INF/MANIFEST.MF", "META-INF/mods.toml"}
JAVA_PORT = r"""import java.nio.file.*;
import java.util.*;
import jdk.internal.org.objectweb.asm.*;
import jdk.internal.org.objectweb.asm.tree.*;
import jdk.internal.org.objectweb.asm.tree.analysis.*;
import jdk.internal.org.objectweb.asm.util.CheckClassAdapter;

public class SillonBytecodePort {
    static final String P = "fr/mtrfra/mod/";
    static final String OUTER = P+"block/copycat/CopycatBlockBase";
    static final String RENDERER = OUTER+"$Renderer";
    static final String REGISTRY = P+"registry/MTRFRARegistryClient";
    static final String RATP = P+"render/RATPSignRenderer";
    static final String[] COPIES = {
        P+"block/platform/InvisiblePlatform$Renderer",
        P+"block/platform/InvisibleSlabPlatform$Renderer",
        P+"render/LogoEntityRenderer",
        P+"render/TicketMachineEntityRenderer",
        P+"render/VendingMachineEntityRenderer",
        RENDERER+"$1", RENDERER+"$CachedQuads", RATP+"$1", RATP+"$2"
    };
    static ClassNode read(Path root, String side, String name) throws Exception {
        ClassNode node = new ClassNode();
        new ClassReader(Files.readAllBytes(root.resolve(side).resolve(name+".class"))).accept(node, ClassReader.EXPAND_FRAMES);
        if (!node.name.equals(name) || node.version != Opcodes.V17)
            throw new IllegalStateException("Unexpected class identity or Java target: "+name);
        return node;
    }
    static void verify(ClassNode node) throws Exception {
        for(MethodNode m : node.methods) {
            if ((m.access & (Opcodes.ACC_ABSTRACT|Opcodes.ACC_NATIVE)) == 0)
                new Analyzer<BasicValue>(new BasicVerifier()).analyze(node.name,m);
        }
    }
    static void save(Path root, ClassNode node) throws Exception {
        verify(node);
        ClassWriter writer = new ClassWriter(0);
        node.accept(new CheckClassAdapter(writer, false));
        byte[] bytes = writer.toByteArray();
        ClassNode check = new ClassNode();
        new ClassReader(bytes).accept(check, ClassReader.EXPAND_FRAMES);
        verify(check);
        Path output = root.resolve("merged").resolve(node.name+".class");
        Files.createDirectories(output.getParent());
        Files.write(output, bytes);
    }
    static MethodNode method(ClassNode n, String name, String desc) {
        return n.methods.stream().filter(m->m.name.equals(name)&&m.desc.equals(desc)).findFirst().orElseThrow();
    }
    static void keepOfficialMethod(ClassNode optimized, ClassNode official, String name, String desc) {
        MethodNode base=method(optimized,name,desc);
        MethodNode replacement=method(official,name,desc);
        optimized.methods.set(optimized.methods.indexOf(base),replacement);
    }
    static void addInner(ClassNode target, ClassNode from, String name) {
        if(target.innerClasses.stream().anyMatch(x->x.name.equals(name))) return;
        InnerClassNode entry=from.innerClasses.stream().filter(x->x.name.equals(name)).findFirst().orElseThrow();
        target.innerClasses.add(entry);
    }
    static void addNest(ClassNode target, ClassNode from, String name) {
        if(!from.nestMembers.contains(name)) throw new IllegalStateException("Optimized nest missing "+name);
        if(!target.nestMembers.contains(name)) target.nestMembers.add(name);
        addInner(target,from,name);
    }
    public static void main(String[] args) throws Exception {
        Path root=Path.of(args[0]);
        for(String name:COPIES) {
            ClassNode n=read(root,"optimized",name);
            verify(n);
            Path output=root.resolve("merged").resolve(name+".class");
            Files.createDirectories(output.getParent());
            Files.copy(root.resolve("optimized").resolve(name+".class"),output,StandardCopyOption.REPLACE_EXISTING);
        }
        // Keep the new outer class, with just the extra nest metadata required by the cached renderer.
        ClassNode outer=read(root,"new",OUTER);
        ClassNode oldOptimizedOuter=read(root,"optimized",OUTER);
        addNest(outer,oldOptimizedOuter,RENDERER+"$1");
        addNest(outer,oldOptimizedOuter,RENDERER+"$CachedQuads");
        save(root,outer);

        // These render methods have only compiler-layout differences upstream; the
        // optimized methods are retained. The official unchanged helper is kept.
        ClassNode renderer=read(root,"optimized",RENDERER);
        keepOfficialMethod(renderer,read(root,"new",RENDERER),"shadeFor","(Lnet/minecraft/core/Direction;)F");
        save(root,renderer);

        // Keep 2.0.1's render entrypoint; apply the cached title widths in its
        // helper methods and the paired generated nested classes.
        ClassNode sign=read(root,"optimized",RATP);
        keepOfficialMethod(sign,read(root,"new",RATP),"render","(Lfr/mtrfra/mod/block/sign/RATPSignBase$BlockEntityBase;FLorg/mtr/mapping/mapper/GraphicsHolder;II)V");
        save(root,sign);

        // 2.0.1 removed the old item-preview registrations. Start with its registry,
        // never the old one; transplant only the verified four-instruction reload callback.
        ClassNode registry=read(root,"new",REGISTRY);
        ClassNode regOpt=read(root,"optimized",REGISTRY);
        MethodNode target=method(registry,"register","()V"), source=method(regOpt,"register","()V");
        AbstractInsnNode anchor=null, srcAnchor=null;
        for(AbstractInsnNode insn:target.instructions) if(insn instanceof MethodInsnNode m &&
            m.owner.equals(P+"registry/ModEvents") && m.name.equals("registerClient") && m.desc.equals("()V")) {
            if(anchor!=null) throw new IllegalStateException("Duplicate registry anchor");
            anchor=insn;
        }
        for(AbstractInsnNode insn:source.instructions) if(insn instanceof MethodInsnNode m &&
            m.owner.equals(P+"registry/ModEvents") && m.name.equals("registerClient") && m.desc.equals("()V")) {
            if(srcAnchor!=null) throw new IllegalStateException("Duplicate optimized registry anchor");
            srcAnchor=insn;
        }
        if(anchor==null||srcAnchor==null) throw new IllegalStateException("Registry anchor missing");
        List<AbstractInsnNode> callback=new ArrayList<>();
        for(AbstractInsnNode i=srcAnchor.getNext();i!=null&&callback.size()<4;i=i.getNext()) if(i.getOpcode()>=0) callback.add(i);
        if(callback.size()!=4 || !(callback.get(0) instanceof FieldInsnNode f0) || f0.getOpcode()!=Opcodes.GETSTATIC ||
           !f0.owner.equals(REGISTRY)||!f0.name.equals("REGISTRY_CLIENT") ||
           !(callback.get(1) instanceof FieldInsnNode f1)||f1.getOpcode()!=Opcodes.GETFIELD||!f1.name.equals("eventRegistryClient")||
           !(callback.get(2) instanceof InvokeDynamicInsnNode dyn)||!dyn.name.equals("run")||
           Arrays.stream(dyn.bsmArgs).noneMatch(x->x instanceof Handle h&&h.getOwner().equals(RENDERER)&&h.getName().equals("clearModelCache")&&h.getDesc().equals("()V"))||
           !(callback.get(3) instanceof MethodInsnNode m3)||!m3.owner.equals("org/mtr/mapping/registry/EventRegistryClient")||
           !m3.name.equals("registerResourceReloadEvent")||!m3.desc.equals("(Ljava/lang/Runnable;)V"))
            throw new IllegalStateException("Unexpected reload callback");
        InsnList snippet=new InsnList();
        for(AbstractInsnNode i:callback) snippet.add(i.clone(new HashMap<>()));
        target.instructions.insert(anchor,snippet);
        target.maxStack=Math.max(target.maxStack,2);
        addInner(registry,regOpt,RENDERER);
        save(root,registry);
        System.out.println("Verified method-level Sillon port; official registry preserved.");
    }
}
"""

def reviewed_inputs(z, names):
    return {n for n in names if (n.startswith(PREFIX) and n.endswith(".class")) or n in METADATA}

def fingerprint(z, names):
    digest = hashlib.sha256()
    for name in sorted(reviewed_inputs(z, names)):
        digest.update(name.encode() + b"\0" + hashlib.sha256(z.read(name)).digest())
    return digest.hexdigest()

def subset(a, b):
    return all(k in b and (subset(v, b[k]) if isinstance(v, dict) and isinstance(b[k], dict)
                           else v == b[k]) for k, v in a.items())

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
        inputs = (("old", old, on), ("new", new, nn), ("optimized", patch, pn))
        report["input_fingerprints"] = {label: fingerprint(z, names) for label, z, names in inputs}
        report_path.write_text(json.dumps(report, indent=2))
        require(report["input_fingerprints"] == REVIEWED, "Inputs differ from reviewed binaries; refusing unreviewed port")

        # Keep ALL official mixin classes, metadata, mappings and resources.
        # 2.0.1 declares a new CopycatItemRendererMixin and retains the old mappings.
        old_config, new_config = validate_refmap(patch), validate_refmap(new)
        require(old_config["package"] == new_config["package"], "Mixin package changed")
        for group in ("mixins", "client", "server"):
            require(set(old_config.get(group, [])) <= set(new_config.get(group, [])),
                    "Previously working mixin declarations missing")
        require("CopycatItemRendererMixin" in new_config["client"], "New official preview mixin missing")
        require(subset(json.loads(patch.read(REFMAP)), json.loads(new.read(REFMAP))),
                "Previously working Forge remapping entries changed")

        # Produce a targeted port of only the classes deliberately optimized in Sillon.
        # New registry and outer class are modified in place; official mixins are untouched.
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            for label, z, names in inputs:
                for name in reviewed_inputs(z, names):
                    path = root / label / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(z.read(name))
            source = root / "SillonBytecodePort.java"
            source.write_text(JAVA_PORT)
            packages = ("asm", "asm.tree", "asm.tree.analysis", "asm.util")
            flags = [f"--add-exports=java.base/jdk.internal.org.objectweb.{p}=ALL-UNNAMED" for p in packages]
            subprocess.run(["java", *flags, str(source), str(root)], check=True)
            merged = root / "merged"
            replacements = {p.relative_to(merged).as_posix(): p.read_bytes() for p in merged.rglob("*.class")}
        expected = {
            PREFIX+"mod/block/copycat/CopycatBlockBase.class",
            PREFIX+"mod/block/copycat/CopycatBlockBase$Renderer.class",
            PREFIX+"mod/block/copycat/CopycatBlockBase$Renderer$1.class",
            PREFIX+"mod/block/copycat/CopycatBlockBase$Renderer$CachedQuads.class",
            PREFIX+"mod/block/platform/InvisiblePlatform$Renderer.class",
            PREFIX+"mod/block/platform/InvisibleSlabPlatform$Renderer.class",
            PREFIX+"mod/registry/MTRFRARegistryClient.class",
            PREFIX+"mod/render/LogoEntityRenderer.class",
            PREFIX+"mod/render/RATPSignRenderer.class",
            PREFIX+"mod/render/RATPSignRenderer$1.class",
            PREFIX+"mod/render/RATPSignRenderer$2.class",
            PREFIX+"mod/render/TicketMachineEntityRenderer.class",
            PREFIX+"mod/render/VendingMachineEntityRenderer.class",
        }
        require(set(replacements) == expected, "Unexpected port output class list")
        require(not (set(replacements) - nc - pc), "Unexpected newly generated class")
        require(all(name not in METADATA and "/mixin/" not in name for name in replacements),
                "Port must not overwrite official mixin classes or metadata")
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as result:
            for n in sorted(nn-set(replacements)):
                result.writestr(new.getinfo(n), new.read(n))
            for n, data in sorted(replacements.items()):
                result.writestr(n, data)

    with zipfile.ZipFile(out) as result, zipfile.ZipFile(new_path) as new:
        rn, nn = files(result), files(new)
        require(result.testzip() is None, "Corrupt output ZIP")
        require(rn == nn | set(replacements), "Unexpected output archive contents")
        require(not changed(result, new, nn-set(replacements)), "Official files outside reviewed port altered")
        require(all(result.read(n) == data for n, data in replacements.items()), "Port class verification failed")
        validate_refmap(result)
    with out.open("rb") as file:
        report["output_sha256"] = hashlib.file_digest(file, "sha256").hexdigest()
    report["transplanted_entries"] = sorted(replacements)
    report["validation"] = ("reviewed exact binary inputs; targeted 13-class port; ASM method verification; "
                            "official mixin and resource byte parity; no game launch")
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
