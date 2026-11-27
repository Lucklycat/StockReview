import tempfile
import unittest
from pathlib import Path
from stockreview import storage


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.db=Path(self.temp.name)/'test.db'
        storage.initialize(self.db)
    def tearDown(self): self.temp.cleanup()
    def test_versions_and_conflicts(self):
        a=storage.put_record('rules','one',{'title':'初始规则'},self.db,0)
        b=storage.put_record('rules','one',{'title':'修订规则'},self.db,1)
        with self.assertRaises(storage.ConflictError): storage.put_record('rules','one',{'title':'过期编辑'},self.db,1)
        self.assertEqual(storage.get_record('rules','one',self.db)['title'],'修订规则')
        self.assertEqual(len(storage.revisions('rules','one',self.db)),2)
    def test_events_append_without_rewriting(self):
        storage.add_event('analysis','one',{'a':1},self.db)
        storage.add_event('analysis','one',{'a':2},self.db)
        self.assertEqual(len(storage.events(entity_id='one',db_path=self.db)),2)


if __name__=='__main__': unittest.main()
