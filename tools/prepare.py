"""Rebuild both deployable archives from the reviewed Stage 4 package without changing user-facing content."""
import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import shutil
import tarfile
import tempfile
import zipfile

SOURCE = "332af552890b7795bfcd7b88a6998f238c8330ab"
TREE = "8ce76fb78e5a34206923d1940710638afe831386"
TAG = "4a520d73185ae4289ab4fe33eadd6222adcd39b4"
RECEIPT = "22a59268253c6dbca96193324f4aab8c5a21aaf07e3c0eede082d8dbca3f7581"
PINS = {
    "main": ("LeanInfoTheory", "website-stage.json", "c54d410eb66fb21606e40d79b3e83940ff9124b854fd603c64d7c2227933ab5d"),
    "api": ("LeanInfoTheory-API-v0.4.0", "v0.4.0/leaninfotheory-stage.json", "b9790d4e775acd309d5df9676899c541a21cdf6abc5f0166de4f7b613d24c7be"),
}
OFF = "NOT_FOR_PUBLICATION.txt"


def need(ok, message):
    if not ok:
        raise ValueError(message)


def encode(obj):
    return (json.dumps(obj, sort_keys=True, indent=2) + "\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def hashfile(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def row(data):
    return {"sha256": sha(data), "bytes": len(data)}


def safe(name):
    return name and not name.startswith("/") and "\\" not in name and not any(
        part in (".", "..", "") for part in name.split("/"))


def archive(inputs, out, role, receipt):
    host, provenance, expected = PINS[role]
    src = inputs / role / "artifact.tar"
    need(hashfile(src) == expected, "unexpected rehearsal tar")
    old = json.loads((inputs / (role + "-files.json")).read_bytes())
    need((old["purpose"], old["source"], old["site"], old["tar_sha256"]) ==
         ("rehearsal", SOURCE, host, expected), "wrong file manifest")
    before = old["files"]
    ident = receipt["content_identity"][host]
    need(set(ident["excluded"]) == {OFF, provenance}, "unexpected exclusions")
    public = {n: item for n, item in before.items() if n not in {OFF, provenance}}
    need(len(public) == ident["files"] and sha(encode(public)) == ident["inventory_sha256"], "input public identity")
    need(all(safe(n) for n in before), "unsafe archive member")
    dirs = {str(p) for n in before for p in PurePosixPath(n).parents}
    target, files, seen = out / (role + ".tar"), {}, set()
    with tarfile.open(target, "x:", format=tarfile.GNU_FORMAT) as dst, tarfile.open(src, "r:") as lib:
        for n in sorted(dirs):
            entry = tarfile.TarInfo("." if n == "." else "./" + n)
            entry.type, entry.mode = tarfile.DIRTYPE, 0o755
            dst.addfile(entry)
        for item in lib:
            n = item.name.removeprefix("./")
            need(n in before and n not in seen and item.isfile() and item.size == before[n]["bytes"], "input member")
            seen.add(n)
            raw = lib.extractfile(item).read()
            need(row(raw) == before[n], "changed input file: " + n)
            if n == OFF:
                need(raw.startswith(b"NOT_FOR_PUBLICATION."), "unexpected sentinel")
                continue
            if n == provenance:
                data = json.loads(raw)
                need(data["publishable"] is False and data["purpose"] == "rehearsal" and
                     data["source"] == SOURCE and data["source_tree"] == TREE, "wrong provenance")
                data.update(publishable=True, purpose="release", annotated_tag=TAG, rehearsal_receipt_sha256=RECEIPT)
                raw = encode(data)
            entry = tarfile.TarInfo("./" + n)
            entry.size, entry.mode = len(raw), 0o644
            dst.addfile(entry, io.BytesIO(raw))
            files[n] = row(raw)
    need(seen == set(before), "incomplete source archive")
    need({k:v for k,v in files.items() if k != provenance} == public, "public bytes differ")
    need(set(files) == set(before) - {OFF} and OFF not in files, "unexpected deployable members")
    need(sum(v["bytes"] for v in files.values()) < 1000000000 and max(v["bytes"] for v in files.values()) <= 100*1024**2, "Pages limits")
    actual, actual_dirs = {}, set()
    with tarfile.open(target, "r:") as check:
        for item in check:
            n = item.name.removeprefix("./")
            if item.isdir():
                need(n in dirs and n not in actual_dirs, "unexpected directory")
                actual_dirs.add(n)
            else:
                need(item.isfile() and n in files and n not in actual, "unexpected output member")
                actual[n] = row(check.extractfile(item).read())
    need(actual == files and actual_dirs == dirs, "round-trip bytes or directories differ")
    zipped = out / (role + ".zip")
    zi = zipfile.ZipInfo("artifact.tar", (1980,1,1,0,0,0))
    zi.compress_type = zipfile.ZIP_DEFLATED
    with zipfile.ZipFile(zipped, "x") as z, z.open(zi,"w",force_zip64=True) as dst, target.open("rb") as f:
        shutil.copyfileobj(f,dst,1024**2)
    tarhash = hashfile(target)
    with zipfile.ZipFile(zipped) as z, z.open("artifact.tar") as f:
        need(z.namelist() == ["artifact.tar"] and hashlib.file_digest(f,"sha256").hexdigest() == tarhash, "zip verification failed")
    (out / (role + "-files.json")).write_bytes(encode(files))
    target.unlink()
    return {"site":host,"artifact_tar_sha256":tarhash,"zip_sha256":hashfile(zipped),
            "content_identity":ident,"files":len(files),"provenance_path":provenance,
            "provenance_sha256":files[provenance]["sha256"],"inventory_sha256":sha(encode(files))}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("rehearsal_archives", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    raw = (args.rehearsal_archives / "receipt.json").read_bytes()
    receipt = json.loads(raw)
    need(sha(raw) == RECEIPT and receipt["source"] == SOURCE and receipt["source_tree"] == TREE and
         receipt["publishable"] is False and receipt["purpose"] == "rehearsal", "not the qualified rehearsal")
    need(not args.output.exists(), "fresh output required")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        out = Path(tmp) / "bundles"
        out.mkdir()
        results = {k:archive(args.rehearsal_archives, out, k, receipt) for k in PINS}
        result = dict(schema="lean-info-theory.v04-promotion.v1",source=SOURCE,source_tree=TREE,annotated_tag=TAG,
                      rehearsal_sha256=RECEIPT,historical=receipt["historical"],sites=results)
        (out/"promotion.json").write_bytes(encode(result))
        (out/"rehearsal-receipt.json").write_bytes(raw)
        out.rename(args.output)
    print(json.dumps(results,indent=2))


if __name__ == "__main__":
    main()
