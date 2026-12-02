import unittest
from datetime import datetime, timezone
from scripts.build_offshore import polygon_ok, require_ids, extract_layer, scene_index

G={"type":"Polygon","coordinates":[[[1,51],[2,51],[2,52],[1,51]]]}
class OffshoreTests(unittest.TestCase):
    def test_polygon(self):
        self.assertTrue(polygon_ok(G))
        self.assertFalse(polygon_ok({"type":"Point","coordinates":[1,51]}))
        self.assertFalse(polygon_ok({"type":"Polygon","coordinates":[[[1,51],[2,51],[2,52],[3,51]]]}))
        self.assertFalse(polygon_ok({"type":"Polygon","coordinates":[[[1,91],[2,51],[2,52],[1,91]]]}))
    def test_ids(self):
        self.assertEqual(require_ids([2,1]),[1,2])
        for v in [[],[1,1],[True],None]:
            with self.assertRaises(ValueError): require_ids(v)
    def fake(self, missing=False, mismatch=False):
        def fetch(url,p):
            if not url.endswith("/query"):
                return {"objectIdField":"OID","geometryType":"esriGeometryPolygon"}
            if p.get("returnIdsOnly"): return {"objectIds":[1,2]}
            if p.get("returnCountOnly"): return {"count":3 if mismatch else 2}
            return {"type":"FeatureCollection","features":[{"geometry":G,"properties":{"OID":i}} for i in ([1] if missing else [1,2])]}
        return fetch
    def test_extract(self):
        fc,r=extract_layer("test","https://example.org/layer",self.fake())
        self.assertEqual(r["count"],2)
        self.assertEqual([f["id"] for f in fc["features"]],["test:1","test:2"])
    def test_missing_batch(self):
        with self.assertRaises(ValueError): extract_layer("test","https://example.org/layer",self.fake(missing=True))
    def test_count_mismatch(self):
        with self.assertRaises(ValueError): extract_layer("test","https://example.org/layer",self.fake(mismatch=True))
    def test_stac_no_tokens(self):
        def fetch(url,p):
            return {"type":"FeatureCollection","features":[{"id":"scene","collection":"sentinel-2-l2a","geometry":G,
                "properties":{"datetime":"2026-12-01T00:00:00Z","eo:cloud_cover":10},
                "assets":{"tilejson":{"href":"https://example.org/?secret=abc"}}}],"links":[]}
        r=scene_index([1,51,2,52],fetch,datetime(2026,12,2,tzinfo=timezone.utc))
        self.assertEqual(r["scene_count"],1)
        self.assertNotIn("secret",str(r))
    def test_empty_scene_is_honest(self):
        r=scene_index([1,51,2,52],lambda u,p:{"type":"FeatureCollection","features":[]},datetime(2026,12,2,tzinfo=timezone.utc))
        self.assertEqual(r["scene_count"],0)
        self.assertIn("not verified",r["coverage"])

if __name__=="__main__": unittest.main()
