"""Produce lightweight typed WKB Parquet derivatives; preserve authoritative input."""
import argparse
import hashlib
import json
from pathlib import Path
import duckdb
from shapely.geometry import shape
from shapely.ops import transform
from shapely import to_wkb, from_wkb
from pyproj import Transformer

# Metric projection for UK offshore display derivatives. The tolerance is not
# a legal boundary accuracy statement. Reject unusable projected geometry.
FWD=Transformer.from_crs("EPSG:4326","EPSG:3035",always_xy=True).transform
BACK=Transformer.from_crs("EPSG:3035","EPSG:4326",always_xy=True).transform
TOLERANCE_M=20
MAX_MAP_BYTES=1024*1024
TOTAL_BUDGET=1024*1024

def simplify_polygon(geometry):
    original=shape(geometry)
    if original.geom_type not in ("Polygon","MultiPolygon") or not original.is_valid or original.is_empty:
        raise ValueError("invalid authoritative polygon; refuse silent repair")
    metric=transform(FWD,original)
    if not metric.is_valid or metric.is_empty:
        raise ValueError("invalid projected polygon")
    # Try progressively smaller tolerances, then exact source geometry.
    # Inverse projection and validity are checked for every candidate.
    for tolerance in (20,10,5,2.5,1,0):
        if tolerance==0:
            return original,0.0,0.0
        simple=metric.simplify(tolerance,preserve_topology=True)
        if simple.is_empty or not simple.is_valid or simple.geom_type!=metric.geom_type:
            continue
        result=transform(BACK,simple)
        if not result.is_valid or result.is_empty:
            continue
        roundtrip=transform(FWD,result)
        # Discrete GEOS Hausdorff; not a certified continuous maximum.
        displacement=metric.boundary.hausdorff_distance(roundtrip.boundary)
        loss=abs(roundtrip.area-metric.area)/metric.area
        if displacement<=TOLERANCE_M+0.001 and loss<=0.02:
            return result,displacement,loss
    raise AssertionError("unreachable")

def label(properties, fid):
    keys=("name","sitename","site_name","projectname","project_name","agreementname","agreement_name","windfarmname","wind_farm_name")
    normalized={str(k).lower().replace(" ","_"):v for k,v in properties.items()}
    for key in keys:
        v=normalized.get(key)
        if isinstance(v,str) and v.strip():
            return v.strip()
    return fid

def digest(path):
    return {"file":path.name,"bytes":path.stat().st_size,"sha256":hashlib.sha256(path.read_bytes()).hexdigest()}

def optimize(source, target):
    target.mkdir(parents=True,exist_ok=False)
    manifest=json.loads((source/"candidate-manifest.json").read_text())
    receipt={"schema":"opensea.offshore.map-ready.v2","status":"UNPUBLISHED_CANDIDATE",
             "crs":"OGC:CRS84","geometry_encoding":"WKB","tolerance_m":TOLERANCE_M,
             "displacement_metric":"GEOS discrete Hausdorff in EPSG:3035; not certified legal accuracy",
             "layers":{}}
    total=0
    for key,meta in manifest["layers"].items():
        original=source/meta["parquet"]["file"]
        if digest(original)["sha256"]!=meta["parquet"]["sha256"]:
            raise ValueError("authoritative source hash mismatch")
        db=duckdb.connect()
        try:
            original_rows=db.execute("SELECT feature_id, geometry_json, properties_json FROM read_parquet(?) ORDER BY feature_id",[str(original)]).fetchall()
            if len(original_rows)!=meta["count"] or len({r[0] for r in original_rows})!=len(original_rows):
                raise ValueError("source identity closure")
            rows=[]
            distances=[]
            area_losses=[]
            for fid,geo,props in original_rows:
                g,d,a=simplify_polygon(json.loads(geo))
                rows.append((fid,label(json.loads(props),fid),to_wkb(g,output_dimension=2,byte_order=1),*g.bounds))
                distances.append(d)
                area_losses.append(a)
            db.execute("CREATE TABLE map(feature_id VARCHAR,name VARCHAR,geometry_wkb BLOB,min_lon DOUBLE,min_lat DOUBLE,max_lon DOUBLE,max_lat DOUBLE)")
            db.executemany("INSERT INTO map VALUES (?,?,?,?,?,?,?)",rows)
            path=target/(key+".parquet")
            db.execute("COPY map TO '"+str(path).replace("'","''")+"' (FORMAT PARQUET, COMPRESSION ZSTD, COMPRESSION_LEVEL 9)")
            check=db.execute("SELECT feature_id,name,geometry_wkb,min_lon,min_lat,max_lon,max_lat FROM read_parquet(?) ORDER BY feature_id",[str(path)]).fetchall()
            if check!=rows or any(not from_wkb(r[2]).is_valid for r in check):
                raise ValueError("map-ready readback mismatch")
        finally:
            db.close()
        asset=digest(path)
        total+=asset["bytes"]
        receipt["layers"][key]={"count":len(rows),"original":meta["parquet"],"map_ready":asset,
             "max_sampled_displacement_m":max(distances,default=0),"max_relative_area_change":max(area_losses,default=0),
             "reduction_ratio":1-asset["bytes"]/meta["parquet"]["bytes"],
             "provider":meta["provider"],"licence_review":"required before public redistribution",
             "identity_scope":"provider snapshot; not REPD identity"}
        if asset["bytes"]>MAX_MAP_BYTES:
            raise ValueError("individual layer exceeds 1 MiB target")
    receipt["total_map_bytes"]=total
    (target/"map-ready-manifest.json").write_text(json.dumps(receipt,indent=2,allow_nan=False))
    print(json.dumps(receipt))
    if total>TOTAL_BUDGET:
        raise ValueError("combined map-ready layer budget exceeded")
    return receipt

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--source",required=True,type=Path)
    p.add_argument("--out",required=True,type=Path)
    a=p.parse_args()
    optimize(a.source,a.out)
