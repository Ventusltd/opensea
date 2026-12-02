"""Candidate offshore producer. Never writes the live manifest. No seabed or raster downloads."""
import argparse
import hashlib
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SOURCES = {
    "uk_offshore_wind_lease": "https://services2.arcgis.com/PZklK9Q45mfMFuZs/arcgis/rest/services/WindSite_EngWalNI_TheCrownEstate/FeatureServer/0",
    "uk_offshore_wind_export_agreement": "https://services2.arcgis.com/PZklK9Q45mfMFuZs/arcgis/rest/services/WindCable_EngWalNI_TheCrownEstate/FeatureServer/0",
    "scot_offshore_wind_agreement": "https://services3.arcgis.com/nGV4jiurzcahJ9LV/arcgis/rest/services/Offshore_Wind_Crown_Estate_Scotland/FeatureServer/0",
}
STAC = "https://planetarycomputer.microsoft.com/api/stac/v1/search"
PILOT = {"dover_calais": [0.95,50.85,1.95,51.25], "harwich_felixstowe": [1.1,51.8,1.9,52.15],
         "hornsea_offshore": [0.8,53.7,2.1,54.35]}
MAX_RESPONSE = 32 * 1024 * 1024

def get_json(url, params):
    req = Request(url+"?"+urlencode(params), headers={"User-Agent":"OpenSea-offshore-candidate/1"})
    with urlopen(req, timeout=60) as r:
        raw = r.read(MAX_RESPONSE+1)
    if len(raw)>MAX_RESPONSE:
        raise ValueError("source response exceeds budget")
    obj = json.loads(raw)
    if not isinstance(obj,dict) or obj.get("error"):
        raise ValueError("provider returned an error")
    return obj

def polygon_ok(g):
    if not isinstance(g,dict) or g.get("type") not in ("Polygon","MultiPolygon"):
        return False
    polys = [g.get("coordinates")] if g["type"]=="Polygon" else g.get("coordinates")
    if not isinstance(polys,list) or not polys:
        return False
    for poly in polys:
        if not isinstance(poly,list) or not poly:
            return False
        for ring in poly:
            if not isinstance(ring,list) or len(ring)<4 or ring[0]!=ring[-1]:
                return False
            for p in ring:
                if (not isinstance(p,list) or len(p)<2 or
                    not all(type(v) in (int,float) and math.isfinite(v) for v in p[:2]) or
                    not (-180<=p[0]<=180 and -90<=p[1]<=90)):
                    return False
    return True

def require_ids(values):
    if not isinstance(values,list) or not values or any(type(x) is not int for x in values) or len(set(values))!=len(values):
        raise ValueError("missing, invalid or duplicate object IDs")
    return sorted(values)

def extract_layer(key, url, fetch=get_json):
    meta=fetch(url, {"f":"json"})
    oid=meta.get("objectIdField")
    if not isinstance(oid,str) or meta.get("geometryType")!="esriGeometryPolygon":
        raise ValueError("unexpected layer schema")
    def ids():
        return require_ids(fetch(url+"/query",{"f":"json","where":"1=1","returnIdsOnly":"true"}).get("objectIds"))
    before=ids()
    count=fetch(url+"/query",{"f":"json","where":"1=1","returnCountOnly":"true"}).get("count")
    if count!=len(before):
        raise ValueError("count mismatch")
    rows={}
    for start in range(0,len(before),50):
        batch=before[start:start+50]
        obj=fetch(url+"/query",{"f":"geojson","objectIds":",".join(map(str,batch)),
                  "outFields":"*","outSR":4326,"returnGeometry":"true"})
        if obj.get("type")!="FeatureCollection" or obj.get("exceededTransferLimit"):
            raise ValueError("incomplete GeoJSON")
        got=set()
        for f in obj.get("features",[]):
            props=f.get("properties") or {}
            i=props.get(oid)
            if type(i) is not int or i not in batch or i in rows or not polygon_ok(f.get("geometry")):
                raise ValueError("unexpected feature identity or invalid polygon")
            # A provider OBJECTID is snapshot-local; it is NOT a REPD identifier.
            fid=key+":"+str(i)
            rows[i]={"type":"Feature","id":fid,"geometry":f["geometry"],"properties":props}
            got.add(i)
        if got!=set(batch):
            raise ValueError("batch identity closure failed")
    if ids()!=before:
        raise ValueError("provider changed during extraction")
    return {"type":"FeatureCollection","features":[rows[i] for i in before]}, {
        "provider":url,"count":count,"source_object_id_field":oid,
        "source_edit_date":(meta.get("editingInfo") or {}).get("lastEditDate"),
        "copyright_text":meta.get("copyrightText"),
        "licence_review":"required before public redistribution",
        "identity_scope":"provider snapshot only; no automatic REPD join",
        "geometry_check":"structural CRS84 ring checks only; topology review pending"}

def scene_index(bbox, fetch=get_json, now=None):
    now=now or datetime.now(timezone.utc)
    start=now-timedelta(days=30)
    q={"collections":"sentinel-2-l2a","bbox":",".join(map(str,bbox)),
       "datetime":start.strftime("%Y-%m-%dT%H:%M:%SZ")+"/"+now.strftime("%Y-%m-%dT%H:%M:%SZ"),"limit":20}
    obj=fetch(STAC,q)
    if obj.get("type")!="FeatureCollection" or not isinstance(obj.get("features"),list):
        raise ValueError("unexpected STAC response")
    rows={}
    for f in obj["features"]:
        p=f.get("properties") or {}
        ident=f.get("id")
        if f.get("collection")!="sentinel-2-l2a" or not isinstance(ident,str) or not polygon_ok(f.get("geometry")):
            raise ValueError("invalid scene")
        acquired=datetime.fromisoformat(p["datetime"].replace("Z","+00:00"))
        if not start<=acquired<=now:
            raise ValueError("scene outside requested time window")
        rows[ident]={"id":ident,"collection":f["collection"],"datetime":p["datetime"],
                     "cloud_cover":p.get("eo:cloud_cover"),"geometry":f["geometry"]}
    return {"bbox":bbox,"scene_count":len(rows),"limit":20,"coverage":"candidate only; not verified pixels",
            "truncated":any(x.get("rel")=="next" for x in obj.get("links",[])),
            "scenes":sorted(rows.values(),key=lambda r:(r["datetime"],r["id"]),reverse=True)}

def write_json(path,obj):
    path.write_text(json.dumps(obj,sort_keys=True,separators=(",",":"),allow_nan=False),encoding="utf-8")
    return {"file":path.name,"bytes":path.stat().st_size,"sha256":hashlib.sha256(path.read_bytes()).hexdigest()}

def build(out):
    import duckdb
    out.mkdir(parents=True,exist_ok=False)
    manifest={"schema":"opensea.offshore.candidate.v1","created_utc":datetime.now(timezone.utc).isoformat(),
              "status":"UNPUBLISHED_CANDIDATE","layers":{},"imagery":{}}
    for key,url in SOURCES.items():
        fc,receipt=extract_layer(key,url)
        geo=write_json(out/(key+".geojson"),fc)
        db=duckdb.connect()
        try:
            db.execute("CREATE TABLE features(feature_id VARCHAR, geometry_json VARCHAR, properties_json VARCHAR)")
            db.executemany("INSERT INTO features VALUES (?,?,?)",[(f["id"],json.dumps(f["geometry"]),json.dumps(f["properties"])) for f in fc["features"]])
            file=out/(key+".parquet")
            db.execute("COPY features TO '"+str(file).replace("'","''")+"' (FORMAT PARQUET, COMPRESSION ZSTD)")
            n,unique=db.execute("SELECT count(*),count(DISTINCT feature_id) FROM read_parquet(?)",[str(file)]).fetchone()
            if n!=receipt["count"] or unique!=n:
                raise ValueError("Parquet closure failure")
        finally:
            db.close()
        manifest["layers"][key]={**receipt,"geojson":geo,"parquet":{"file":file.name,"bytes":file.stat().st_size,
            "sha256":hashlib.sha256(file.read_bytes()).hexdigest()}}
    for name,bbox in PILOT.items():
        index=scene_index(bbox)
        manifest["imagery"][name]={"asset":write_json(out/(name+".scenes.json"),index),"scene_count":index["scene_count"]}
    write_json(out/"candidate-manifest.json",manifest)

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args()
    build(args.out)
