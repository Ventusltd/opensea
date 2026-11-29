"""Bounded OSM seamark PBF ingestion and versioned GridAtlas data export."""
import argparse
import hashlib
import json
import math
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import osmium

ROOT = Path(__file__).resolve().parents[1]
ATTR = "© OpenStreetMap contributors"
LICENSE = "https://opendatacommons.org/licenses/odbl/1-0/"
SAFETY = "Community reference data only; not for marine navigation."
COLS = "osm_type, osm_id, osm_version, seamark_type, name, tags_json, geometry_json, geometry_state, member_json, region"
DDL = """CREATE TABLE features (
 osm_type VARCHAR NOT NULL, osm_id BIGINT NOT NULL, osm_version INTEGER NOT NULL,
 seamark_type VARCHAR NOT NULL, name VARCHAR, tags_json VARCHAR NOT NULL,
 geometry_json VARCHAR, geometry_state VARCHAR NOT NULL, member_json VARCHAR,
 region VARCHAR NOT NULL)"""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def write_json(path, value):
    path.write_text(canonical(value) + "\n", encoding="utf-8")


def checksum(path, algorithm="sha256"):
    with path.open("rb") as f:
        return hashlib.file_digest(f, algorithm).hexdigest()


def point(lon, lat):
    if not (math.isfinite(lon) and math.isfinite(lat) and -180 <= lon <= 180 and -90 <= lat <= 90):
        return None
    return [lon, lat]


def location(loc):
    return point(loc.lon, loc.lat) if loc.valid() else None


def line_geometry(coords):
    if len(coords) < 2 or any(p is None for p in coords):
        return None, "missing_coordinates"
    if any(abs(a[0]-b[0]) > 180 for a,b in zip(coords, coords[1:])):
        return None, "antimeridian_unresolved"
    if len({tuple(p) for p in coords}) < 2:
        return None, "degenerate_line"
    return {"type":"LineString","coordinates":coords}, "resolved"


class Reader(osmium.SimpleHandler):
    def __init__(self, db, region):
        super().__init__()
        self.db, self.region, self.rows = db, region, []

    def flush(self):
        if self.rows:
            self.db.executemany("INSERT INTO features VALUES (?,?,?,?,?,?,?,?,?,?)", self.rows)
            self.rows.clear()

    def emit(self, obj, kind, geom, state, members=None):
        tags = dict(obj.tags)
        seamark = tags.get("seamark:type")
        if not seamark:
            return
        if obj.id <= 0 or obj.version < 1:
            raise ValueError("invalid source identity/version")
        self.rows.append((kind, obj.id, obj.version, seamark, tags.get("name"), canonical(tags),
                          canonical(geom) if geom else None, state,
                          canonical(members) if members is not None else None, self.region))
        if len(self.rows) >= 2000:
            self.flush()

    def node(self, obj):
        if "seamark:type" not in obj.tags:
            return
        p = location(obj.location)
        self.emit(obj, "node", {"type":"Point","coordinates":p} if p else None,
                  "resolved" if p else "missing_coordinates")

    def way(self, obj):
        if "seamark:type" not in obj.tags:
            return
        geom, state = line_geometry([location(n.location) for n in obj.nodes])
        self.emit(obj, "way", geom, state)

    def relation(self, obj):
        if "seamark:type" not in obj.tags:
            return
        members = [{"type":m.type,"ref":m.ref,"role":m.role} for m in obj.members]
        self.emit(obj, "relation", None, "relation_unresolved", members)


def ingest(db, path, region):
    reader = Reader(db, region)
    reader.apply_file(str(path), locations=True, idx="flex_mem")
    reader.flush()
    validate(db, "features", region=region)


def validate(db, table, region=None):
    # table names are internal constants, never source strings.
    if table not in ("features","stitched"):
        raise ValueError("invalid table")
    where = " WHERE region=?" if region is not None else ""
    args = [region] if region is not None else []
    n, unique = db.execute(f"SELECT count(*),count(DISTINCT (osm_type,osm_id)) FROM {table}"+where,args).fetchone()
    if n == 0 or n != unique:
        raise ValueError(f"empty or duplicate source identities: {table} {region}")
    invalid = db.execute(f"SELECT count(*) FROM {table}"+where+
        (" AND " if where else " WHERE ")+"((geometry_json IS NULL) <> (geometry_state <> 'resolved'))",args).fetchone()[0]
    if invalid:
        raise ValueError("geometry state mismatch")
    return n


def stitch(db):
    db.execute("""CREATE TEMP VIEW newest AS SELECT * FROM features
     QUALIFY osm_version=max(osm_version) OVER(PARTITION BY osm_type,osm_id)""")
    conflicts = db.execute("""SELECT osm_type,osm_id FROM newest
     GROUP BY osm_type,osm_id HAVING count(DISTINCT tags_json)>1
       OR count(DISTINCT member_json)>1 OR count(DISTINCT geometry_json)>1 LIMIT 1""").fetchone()
    if conflicts:
        raise ValueError(f"same-version source conflict: {conflicts}")
    db.execute("""CREATE TABLE stitched AS SELECT * FROM newest
     QUALIFY row_number() OVER(PARTITION BY osm_type,osm_id
     ORDER BY (geometry_json IS NOT NULL) DESC, region, geometry_state)=1""")
    return validate(db,"stitched")


def fetch(url, dest):
    # Bounded public extract downloads; never use public map tile or Overpass scraping.
    subprocess.run(["curl","--fail","--location","--retry","2","--max-time","600",
                    "--max-filesize","500000000","--silent","--show-error","-o",str(dest),url],check=True)


def acquire(region, url, work):
    src = work / (region+".osm.pbf")
    md5 = work / (region+".md5")
    fetch(url+".md5",md5)
    fetch(url,src)
    expected = md5.read_text(encoding="ascii").split()[0].lower()
    if not re.fullmatch(r"[0-9a-f]{32}",expected) or checksum(src,"md5") != expected:
        raise ValueError("provider checksum mismatch; retry on next build")
    timestamp = subprocess.check_output(["osmium","fileinfo","-g","header.option.osmosis_replication_timestamp",str(src)],text=True).strip()
    filtered = work / (region+"-filtered.osm.pbf")
    subprocess.run(["osmium","tags-filter",str(src),"nwr/seamark:type","-o",str(filtered)],check=True)
    return filtered, {"region":region,"url":url,"provider_md5":expected,
                      "source_sha256":checksum(src),"source_bytes":src.stat().st_size,
                      "replication_timestamp":timestamp or None}


def asset(path, root):
    size = path.stat().st_size
    if size > 10_000_000:
        raise ValueError("pilot asset exceeds 10 MB; partition before publication")
    return {"path":path.relative_to(root).as_posix(),"bytes":size,"sha256":checksum(path)}


def export(db, table, name, snapshot, root, region=None):
    where = " WHERE region=?" if region else ""
    params = [region] if region else []
    expected = validate(db,table,region)
    query = f"SELECT {COLS} FROM {table}"+where+" ORDER BY osm_type, osm_id"
    pq = snapshot / (name+".parquet")
    gj = snapshot / (name+".geojson")
    # SQL COPY uses a locally generated, validated path, escaped as a literal.
    dest = str(pq).replace("'","''")
    if region:
        if not re.fullmatch(r"[a-z0-9-]+",region):
            raise ValueError("invalid region")
        copyquery = query.replace("region=?","region='"+region+"'")
    else:
        copyquery = query
    db.execute(f"COPY ({copyquery}) TO '{dest}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    n,u = db.execute("SELECT count(*),count(DISTINCT (osm_type,osm_id)) FROM read_parquet(?)",[str(pq)]).fetchone()
    if n != expected or u != expected:
        raise ValueError("Parquet read-back count/identity mismatch")
    # Compare the full typed rows in both directions, not just count.
    for left,right in [(copyquery,"SELECT "+COLS+" FROM read_parquet(?)"),
                       ("SELECT "+COLS+" FROM read_parquet(?)",copyquery)]:
        if db.execute(f"SELECT count(*) FROM (({left}) EXCEPT ALL ({right}))",[str(pq)]).fetchone()[0]:
            raise ValueError("Parquet read-back data mismatch")
    features = []
    counts = {}
    resolved_ids = set()
    for kind,oid,version,stype,title,tags,geometry,state,members,source_region in db.execute(query,params).fetchall():
        counts[state] = counts.get(state,0)+1
        if geometry is None:
            continue
        fid = f"{kind}/{oid}"
        resolved_ids.add(fid)
        features.append({"type":"Feature","id":fid,"geometry":json.loads(geometry),
            "properties":{"osm_type":kind,"osm_id":oid,"osm_version":version,
                          "seamark_type":stype,"name":title,"region":source_region}})
    write_json(gj,{"type":"FeatureCollection","attribution":ATTR,"license":LICENSE,
                   "warning":SAFETY,"features":features})
    readback = json.loads(gj.read_text(encoding="utf-8"))
    ids = [f["id"] for f in readback["features"]]
    if set(ids)!=resolved_ids or len(ids)!=len(resolved_ids) or len(ids)!=counts.get("resolved",0):
        raise ValueError("GeoJSON read-back mismatch")
    return {"rows":expected,"geometry_states":counts,"parquet":asset(pq,root),"geojson":asset(gj,root)}


def build(regions, snapshot_id, root, registry):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,79}",snapshot_id):
        raise ValueError("invalid snapshot ID")
    if len(set(regions)) != len(regions) or not regions or len(regions)>4:
        raise ValueError("choose one to four distinct pilot regions")
    if any(r not in registry or not re.fullmatch(r"[a-z0-9-]+",r) for r in regions):
        raise ValueError("unknown region")
    snapshot = root / "data" / "versions" / snapshot_id
    snapshot.mkdir(parents=True,exist_ok=False)
    manifest = {"schema":"opensea.manifest.v1","snapshot":snapshot_id,
                "created_utc":datetime.now(timezone.utc).isoformat(),
                "scope":"regional OSM seamark:type features only; not worldwide coverage",
                "crs":"OGC:CRS84","attribution":ATTR,"licence":LICENSE,
                "copyright":"https://www.openstreetmap.org/copyright","warning":SAFETY,
                "regions":[]}
    with tempfile.TemporaryDirectory() as tmp, duckdb.connect() as db:
        db.execute(DDL)
        for region in regions:
            path, source = acquire(region,registry[region]["url"],Path(tmp))
            ingest(db,path,region)
            manifest["regions"].append({**source,**export(db,"features",region,snapshot,root,region)})
        stitch(db)
        manifest["union"] = export(db,"stitched","union",snapshot,root)
    write_json(snapshot/"manifest.json",manifest)
    pointer = root/"data"/"current.json"
    staging = pointer.with_suffix(".tmp")
    write_json(staging,manifest)
    staging.replace(pointer)
    print(json.dumps(manifest,indent=2,ensure_ascii=False))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--region",action="append",required=True)
    p.add_argument("--snapshot",required=True)
    p.add_argument("--out",type=Path,required=True)
    a = p.parse_args()
    registry = json.loads((ROOT/"config/regions.json").read_text())["regions"]
    build(a.region,a.snapshot,a.out.resolve(),registry)


if __name__=="__main__":
    main()
