import json
import sys
import tempfile
import unittest
from pathlib import Path

import duckdb
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import build_marine as m

FIXTURE = """<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6" generator="test">
 <node id="1" version="1" lat="50.7" lon="-1.3"><tag k="seamark:type" v="buoy_lateral"/></node>
 <node id="2" version="1" lat="50.8" lon="-1.2"/>
 <node id="3" version="1" lat="50.9" lon="-1.1"/>
 <way id="4" version="2"><nd ref="2"/><nd ref="3"/><tag k="seamark:type" v="cable_submarine"/></way>
 <relation id="5" version="1"><member type="way" ref="4" role="outer"/><tag k="seamark:type" v="restricted_area"/></relation>
</osm>"""

class MarineTests(unittest.TestCase):
    def setUp(self):
        self.db=duckdb.connect()
        self.db.execute(m.DDL)
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.source=self.root/"test.osm"
        self.source.write_text(FIXTURE)
        m.ingest(self.db,self.source,"a")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_ingest_and_relation(self):
        self.assertEqual(m.validate(self.db,"features","a"),3)
        self.assertEqual(self.db.execute("SELECT geometry_state FROM features WHERE osm_type='relation'").fetchone()[0],"relation_unresolved")
        self.assertEqual(self.db.execute("SELECT count(*) FROM features WHERE geometry_json IS NOT NULL").fetchone()[0],2)

    def test_round_trip(self):
        snap=self.root/"data"/"versions"/"test"
        snap.mkdir(parents=True)
        receipt=m.export(self.db,"features","a",snap,self.root,"a")
        self.assertEqual(receipt["rows"],3)
        self.assertEqual(len(json.loads((snap/"a.geojson").read_text())["features"]),2)
        self.assertEqual(receipt["parquet"]["sha256"],m.checksum(snap/"a.parquet"))

    def test_region_stitch(self):
        m.ingest(self.db,self.source,"b")
        self.assertEqual(m.stitch(self.db),3)

    def test_conflict(self):
        m.ingest(self.db,self.source,"b")
        self.db.execute("UPDATE features SET tags_json='{}' WHERE region='b' AND osm_id=1")
        with self.assertRaisesRegex(ValueError,"source conflict"):
            m.stitch(self.db)

    def test_newer_version(self):
        m.ingest(self.db,self.source,"b")
        self.db.execute("UPDATE features SET osm_version=2 WHERE region='b' AND osm_id=1")
        m.stitch(self.db)
        self.assertEqual(self.db.execute("SELECT osm_version FROM stitched WHERE osm_id=1").fetchone()[0],2)

    def test_prefer_resolved(self):
        m.ingest(self.db,self.source,"b")
        self.db.execute("UPDATE features SET geometry_json=NULL,geometry_state='missing_coordinates' WHERE region='a' AND osm_id=4")
        m.stitch(self.db)
        self.assertEqual(self.db.execute("SELECT region FROM stitched WHERE osm_id=4").fetchone()[0],"b")

    def test_duplicate_identity(self):
        with self.assertRaisesRegex(ValueError,"duplicate"):
            m.ingest(self.db,self.source,"a")

    def test_coordinate_guards(self):
        self.assertIsNone(m.point(float("nan"),0))
        self.assertIsNone(m.point(181,0))
        self.assertEqual(m.line_geometry([[179,0],[-179,0]])[1],"antimeridian_unresolved")
        self.assertEqual(m.line_geometry([[0,0],None])[1],"missing_coordinates")
        self.assertEqual(m.line_geometry([[0,0],[0,0]])[1],"degenerate_line")

if __name__=="__main__":
    unittest.main()
