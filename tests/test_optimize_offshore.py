import unittest
from shapely.geometry import Polygon, mapping
from scripts.optimize_offshore import simplify_polygon, label
class OptimizeTests(unittest.TestCase):
    def test_valid(self):
        p=Polygon([(1,51),(1.01,51),(1.02,51),(1.02,51.02),(1,51.02),(1,51)])
        q,d,a=simplify_polygon(mapping(p))
        self.assertTrue(q.is_valid)
        self.assertLessEqual(d,20.001)
        self.assertLessEqual(a,.02)
    def test_invalid(self):
        with self.assertRaises(ValueError):
            simplify_polygon(mapping(Polygon([(1,51),(2,52),(1,52),(2,51),(1,51)])))
    def test_label(self):
        self.assertEqual(label({"SiteName":"Hornsea"},"id"),"Hornsea")
        self.assertEqual(label({},"id"),"id")
if __name__=="__main__": unittest.main()
