"""Run the controller on a throwaway project and database, without MLX."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

class ControllerTest(unittest.TestCase):
    def test_pressure_fallback_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine=Path(tmp)/"Engine"
            engine.mkdir()
            for f in (Path(__file__).resolve().parents[1]/"src").glob("*.py"):
                shutil.copyfile(f,engine/f.name)
            (engine/"permissions.json").write_text("{}")
            for d,files in [("Model",["model.safetensors"]),
                            ("Model9B",["model-00001-of-00002.safetensors","model-00002-of-00002.safetensors"])]:
                folder=engine/d
                folder.mkdir()
                for name in files+["config.json","tokenizer.json","model.safetensors.index.json"]:
                    (folder/name).touch()
            subprocess.run([sys.executable,"-IB","-c",TEST,str(engine)],check=True,timeout=12)

TEST="""
import sys
sys.path.insert(0,sys.argv[1])
import lantern
events=[]
lantern.emit=lambda kind,**data:events.append((kind,data))
d=lantern.Desk()
assert d.settings['model']=='4B'
d.event(dict(type='settings',**(d.settings|{'model':'9B'})))
assert d.settings['model']=='9B'
lantern.elevated=lambda:True
d.event(dict(type='send',text='Hello'))
assert d.settings['model']=='4B'
assert 'Switched to 4B' in d.messages[-1]['content']
assert not lantern.worker.loaded()
assert d.usage.read(d.id)['overall']['calls']==0
d.fresh()
for i in range(50):
    d.save('user',f'Question {i}')
    d.save('assistant',f'Answer {i}')
d.save('user','Current question')
d.event(dict(type='select',id=d.id))
s={}
recent=d.context(s)
assert len(recent)==24
assert s['_count']==76
assert s['_older'][0]['content']=='Question 0'
assert recent[-1]['content']=='Answer 49'
assert d.db.execute('SELECT count(*) FROM messages WHERE chat=?',(d.id,)).fetchone()==(101,)
d.db.close()
"""
