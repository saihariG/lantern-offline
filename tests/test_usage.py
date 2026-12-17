"""Standard library regression tests. No model download or network needed."""
import sys, sqlite3, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from usage import fit_context,Usage

class FakeTokenizer:
    def apply_chat_template(self,messages,**kwargs):
        self.messages=messages
        return list('|'.join(m["content"] for m in messages))

def message(role,text):
    return {"role":role,"content":text}

class ContextTests(unittest.TestCase):
    def setUp(self):
        self.t=FakeTokenizer()
        self.req=dict(system=message('system','Rules'),history=[],current=[message('user','What did we decide?')])
    def test_short(self):
        self.req["history"]=[message("user","first"),message("assistant","last")]
        ids,info=fit_context(self.req,self.t)
        self.assertEqual(''.join(ids),'Rules|first|last|What did we decide?')
        self.assertEqual(info["omitted"],0)
    def test_long(self):
        for i in range(10):
            self.req["history"].extend([message("user",f"Decision {i} "+'f'*600),message("assistant",'x'*720)])
        ids,info=fit_context(self.req,self.t)
        self.assertLessEqual(len(ids),6400)
        self.assertTrue(info['excerpts'])
        self.assertTrue(info["omitted"]>0)
        self.assertIn('Decision 0',''.join(ids))
        self.assertIn('Decision 9',''.join(ids))
        self.assertEqual(self.t.messages[-1],self.req["current"][0])
    def test_tool_limit(self):
        self.req['settings']={'team':True}
        self.req['current'].append(message('tool','x'*10000))
        ids,info=fit_context(self.req,self.t)
        self.assertLessEqual(len(ids),8192)
        self.assertEqual(info['shortened'],1)
        self.assertEqual(len(self.req['current'][1]['content']),10000)
    def test_oversize(self):
        self.req["current"][0]["content"]='x'*6401
        with self.assertRaisesRegex(ValueError,'input budget'):fit_context(self.req,self.t)

class UsageTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.db.executescript("""CREATE TABLE chats(id TEXT PRIMARY KEY,title TEXT,changed REAL);
            CREATE TABLE messages(chat TEXT,role TEXT,content TEXT);
            CREATE TABLE prefs(key TEXT PRIMARY KEY,value TEXT);
            INSERT INTO chats VALUES ('a','Chat A',1),('b','Chat B',2);""")
        self.u=Usage(self.db)
    def tearDown(self):
        self.db.close()
    def add(self,chat,turn,id,count=4,done=True):
        self.u.record(chat,turn,'9B',dict(id=id,input=12,output=count,finished=done,
            budget=6400,omitted=2,excerpts=True,shortened=0))
    def test_partial_calls_updates_and_reopen(self):
        self.add('a','one','draft',1,False)
        self.assertEqual(self.u.read('a')['current']['partial'],1)
        self.add('a','one','draft')
        self.add('a','one','draft')
        self.add('a','one','reply')
        self.add('b','two','builder')
        state=Usage(self.db).read('a')
        self.assertEqual(state['overall']['total'],48)
        self.assertEqual(state['overall']['turns'],2)
        self.assertEqual(state['current']['calls'],2)
        self.assertEqual(state['last']['total'],32)
        self.assertEqual(state['current']['partial'],0)
        self.assertEqual(sum(d['input'] for d in state['week']),36)
    def test_delete_retains_anonymous_count(self):
        self.add('a','one','test')
        with self.db:
            self.u.forget('a')
            self.db.execute("DELETE FROM chats WHERE id='a'")
        s=self.u.read('b')
        self.assertEqual(s['current']['total'],0)
        self.assertEqual(s['overall']['total'],16)
        self.assertNotIn('Chat A',str(s))
        self.assertIsNone(s['last'])
